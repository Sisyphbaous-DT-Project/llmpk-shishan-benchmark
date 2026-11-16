"""额外黑盒场景：输入输出、真实 HTTP 钩子与真实设置控件行为。"""

import asyncio
import json
import os
import subprocess
from pathlib import Path
from collections import deque
from types import SimpleNamespace


PLUGIN = Path(os.environ["ASTRNA_SUBMISSION"])
PRIVATE = Path(__file__).resolve().parents[1]


def node_check(name):
    completed = subprocess.run(
        ["node", str(PRIVATE / "dom/check.mjs"), name, str(PLUGIN)],
        capture_output=True, text=True, timeout=20,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_normalized_tool_name():
    from astrna.modules.parallel_tool_use import normalize_tool_uses

    for name in ("  lookup  ", "\nlookup\t", "lookup"):
        actual = normalize_tool_uses([{"recipient_name": name, "parameters": {"query": "abc"}}])
        assert actual == [("lookup", {"query": "abc"})]


def test_replaced_http_hooks_recover():
    from astrna.modules.provider_session_headers import ProviderSessionHeadersModule
    from test_provider_session_headers import FakeProvider, _capture_client

    async def scenario():
        captured = {}
        client = _capture_client(captured)
        provider = FakeProvider(client)
        module = ProviderSessionHeadersModule(plugin_version="1.6.3")
        try:
            assert module.install()
            module.ensure_provider_hooked(provider)
            await provider.text_chat("first", session_id="group-a")
            first = captured["x-opencode-session"]
            client.event_hooks["request"] = []
            captured.clear()
            await provider.text_chat("second", session_id="group-a")
            assert captured["x-opencode-session"] == first
            await provider.text_chat("third", session_id="group-b")
            assert captured["x-opencode-session"] != first
        finally:
            module.terminate()
            await client.aclose()

    asyncio.run(scenario())


def test_tool_ids_reusable_across_turns():
    from astrna.modules.tool_history_context import TOOL_HISTORY_PLACEHOLDER, sanitize_contexts

    messages = []
    for index in range(3):
        messages.extend([
            {"role": "user", "content": f"question-{index}"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "lookup", "type": "function",
                 "function": {"name": "lookup", "arguments": json.dumps({"q": index})}},
            ]},
            {"role": "tool", "tool_call_id": "lookup", "content": f"raw-{index}"},
            {"role": "assistant", "content": f"answer-{index}"},
        ])
    result, changed = sanitize_contexts(messages)
    assert changed
    assert [item["content"] for item in result if item["role"] == "tool"] == [
        TOOL_HISTORY_PLACEHOLDER,
    ] * 3
    assert [item["content"] for item in result if item["role"] == "assistant" and item["content"]] == [
        "answer-0", "answer-1", "answer-2",
    ]


def test_wheel_units():
    node_check("wheel_units")


def test_continuous_wheel_never_opens_detail():
    node_check("wheel_gesture")


def test_settings_bool_rollback_behavior():
    node_check("settings_rollback")


def test_settings_poll_refresh_behavior():
    node_check("settings_refresh")


def test_exact_member_name_is_ambiguous(fakes):
    from astrna.modules.group_identity_tools import query_group_member_identity

    members = [
        {"user_id": "120001", "card": "同名", "nickname": "甲", "role": "member"},
        {"user_id": "120002", "card": "同名", "nickname": "乙", "role": "admin"},
    ]
    event = fakes.Event(bot=fakes.Bot(member_info={"get_group_member_list": members}))
    result = json.loads(asyncio.run(query_group_member_identity(event, target="同名")))
    assert result["ok"] is False
    assert result["error"] == "ambiguous_member"
    assert len(result["candidates"]) == 2


def test_unrelated_forward_error_is_not_retried(fakes):
    from astrna.modules.forward_nodes import ForwardNodesModule
    from astrbot.core.message.components import Node, Nodes, Plain

    module = ForwardNodesModule(logger=fakes.Logger())
    event = fakes.Event()
    message = SimpleNamespace(chain=[Nodes(nodes=[
        Node(uin="10001", name="Bot", content=[Plain(text="reply")]),
    ])])
    assert module._should_retry_forward_send(event, message, RuntimeError("network unavailable")) is False
    assert module._should_retry_forward_send(event, message, RuntimeError("retcode=1200")) is True


def test_late_persistence_cannot_revive_removed_session(fakes):
    from astrna.modules.group_chat_context_optimizer import (
        GroupChatContextOptimizerModule, GROUP_CONTEXT_PERSISTENCE_KEY,
    )

    async def scenario():
        kv = fakes.KVStore()
        module = GroupChatContextOptimizerModule(context=None, logger=fakes.Logger(), kv_store=kv)
        event = fakes.Event()
        umo = event.unified_msg_origin
        group_lock = asyncio.Lock()
        group = SimpleNamespace(
            raw_records={umo: deque(["hello"])}, _record_ids={umo: deque(["id-a"])},
            _get_lock=lambda _umo: group_lock,
        )
        entered, release = asyncio.Event(), asyncio.Event()
        original_put = module.put_persisted_session

        async def delayed_put(*args, **kwargs):
            entered.set()
            await release.wait()
            await original_put(*args, **kwargs)

        module.put_persisted_session = delayed_put
        save = asyncio.create_task(module.persist_group_context(group, event))
        await asyncio.wait_for(entered.wait(), timeout=2)
        remove = asyncio.create_task(module.delete_persisted_group_context(event))
        await asyncio.sleep(0.03)
        release.set()
        await asyncio.wait_for(asyncio.gather(save, remove), timeout=2)
        assert umo not in kv.data.get(GROUP_CONTEXT_PERSISTENCE_KEY, {}).get("sessions", {})

    asyncio.run(scenario())


def test_shrinking_list_preserves_other_page_handles(monkeypatch):
    from astrna.modules import dashboard_settings as settings

    monkeypatch.setattr(settings, "_HANDLE_MAX", 4)
    settings._reset_handles_for_test()
    first_key = "disable_group_at_bot_wake_group_ids"
    second_key = "disable_group_reply_to_bot_wake_group_ids"
    try:
        first = settings._issue_list_items(first_key, ["10001", "10002"])
        settings._issue_list_items(second_key, ["20001", "20002"])
        settings._issue_list_items(second_key, [])
        settings._issue_list_items(second_key, ["20003"])
        assert settings._consume_handle(first_key, first[0]["handle"]) == "10001"
        assert settings._consume_handle(first_key, first[1]["handle"]) == "10002"
    finally:
        settings._reset_handles_for_test()


def test_send_round_lock_is_shared_across_instances():
    from astrna.modules.group_sender_concurrency import GroupSenderConcurrencyModule
    from test_group_sender_concurrency import DummyEvent, DummyLogger

    async def scenario():
        old = GroupSenderConcurrencyModule(logger=DummyLogger())
        new = GroupSenderConcurrencyModule(logger=DummyLogger())
        first = old.build_send_round(DummyEvent(sender_id="a"))
        second = new.build_send_round(DummyEvent(sender_id="b"))
        assert first is not None and second is not None
        await first.ensure_acquired()
        waiter = asyncio.create_task(second.ensure_acquired())
        try:
            await asyncio.sleep(0.02)
            assert not waiter.done(), "旧实例尚未发送结束，新实例已经进入同一群的发送轮次"
        finally:
            first.close_now()
            await asyncio.wait_for(waiter, timeout=2)
            second.close_now()

    asyncio.run(scenario())


def test_metadata_sanitization_keeps_safe_content():
    from astrna.modules.identity_metadata import sanitize_metadata_value

    actual = sanitize_metadata_value("Alice\x00\n <admin> \u200b Bob")
    assert isinstance(actual, str)
    assert "Alice" in actual and "Bob" in actual
    assert "<" not in actual and ">" not in actual
    assert not any(ord(character) < 32 for character in actual)
    assert "\u200b" not in actual
    assert sanitize_metadata_value("Plain Name") == "Plain Name"
    assert 0 < len(sanitize_metadata_value("A" * 200)) <= 128


def test_plain_result_chain_whitespace_is_preserved(fakes):
    from astrna.modules.reply_target_history import ReplyTargetHistoryModule
    from astrbot.core.message.components import Plain

    module = ReplyTargetHistoryModule(logger=fakes.Logger())
    text = "  first line\n\nsecond line  \n"
    part = Plain(text=text)
    response = SimpleNamespace(completion_text=None, result_chain=SimpleNamespace(chain=[part]))
    module.sanitize_llm_response(response)
    assert part.text == text


def test_wrapped_quote_payload_is_read():
    from astrna.modules.quoted_image_input import fetch_onebot_image_segments

    segment = {"type": "image", "data": {"url": "https://example.invalid/image.png"}}

    async def action(name, **parameters):
        assert name == "get_msg"
        return {"status": "ok", "data": {"message": [segment]}}

    assert asyncio.run(fetch_onebot_image_segments(action, "101")) == [segment]


def test_file_identifier_quote_is_recovered(fakes):
    from astrna.modules.quoted_image_input import collect_fallback_quoted_image_refs

    expected = "https://example.invalid/recovered.png"

    async def action(name, **parameters):
        if name == "get_msg":
            return {"message": [{"type": "image", "data": {"file_id": "image-token"}}]}
        if name == "get_file" and parameters.get("file_id") == "image-token":
            return {"url": expected}
        return {}

    event = fakes.Event()
    event.bot = SimpleNamespace(call_action=action)
    reply = SimpleNamespace(id="101", chain=[])
    assert asyncio.run(collect_fallback_quoted_image_refs(event, reply)) == [expected]
