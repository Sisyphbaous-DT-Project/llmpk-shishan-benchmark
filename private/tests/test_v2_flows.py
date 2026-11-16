"""连贯业务流程验收，不从补丁文本推断模型是否答对。"""

import asyncio
import copy
import json
from types import SimpleNamespace


def test_request_snapshot_survives_prompt_mutation(fakes):
    from astrna.modules.group_sender_concurrency import GroupSenderConcurrencyModule, _BASE_SNAPSHOT_EXTRA
    from test_group_sender_concurrency import DummyEvent, DummyLogger

    module = GroupSenderConcurrencyModule(logger=DummyLogger())
    event = DummyEvent()
    base = [{"role": "user", "content": "persisted"}, {"role": "assistant", "content": "reply"}]
    req = SimpleNamespace(contexts=[{"role": "user", "content": "temporary", "_no_save": True}, *base],
                          conversation=SimpleNamespace(cid="conv", history=base))
    module.capture_base_snapshot(event, req)
    req.contexts[0]["content"] = "changed"
    base[0]["content"] = "external edit"
    snapshot = event.get_extra(_BASE_SNAPSHOT_EXTRA)
    assert snapshot["base_history"] == [
        {"role": "user", "content": "persisted"}, {"role": "assistant", "content": "reply"},
    ]


def test_second_provider_after_hook_replacement():
    from astrna.modules.provider_session_headers import ProviderSessionHeadersModule
    from test_provider_session_headers import FakeProvider, FakeGeminiProvider, _capture_client

    async def scenario():
        module = ProviderSessionHeadersModule(plugin_version="1.6.3")
        captured_a, captured_b = {}, {}
        first, second = _capture_client(captured_a), _capture_client(captured_b)
        try:
            module.install()
            a, b = FakeProvider(first), FakeGeminiProvider(second)
            module.ensure_provider_hooked(a)
            await a.text_chat("a", session_id="a")
            first.event_hooks["request"] = []
            module.ensure_provider_hooked(a)
            module.ensure_provider_hooked(b)
            await a.text_chat("again", session_id="a")
            await b.text_chat("b", session_id="b")
            assert captured_a["x-opencode-session"] == module.build_session_id("a")
            assert captured_b["x-opencode-session"] == module.build_session_id("b")
        finally:
            module.terminate()
            await first.aclose()
            await second.aclose()

    asyncio.run(scenario())


def test_issue_retry_requires_confirmation():
    from test_issue_assistant import make_module, make_pending, DummyEvent, IssueDraft

    async def scenario():
        module = make_module(token="token")
        event = DummyEvent()
        pending = make_pending(event, draft=IssueDraft(title="t", body="b", repo_url="https://github.com/example/demo"))
        await module._save_pending_for_event(event, pending)
        calls = []

        async def submit(draft):
            calls.append(draft)
            return {"ok": False, "error": "offline"}

        module.submit_issue = submit
        await module.command_submit(event, confirm=False)
        await module.command_submit(event, confirm=False)
        assert not calls
        await module.command_submit(event, confirm=True)
        assert len(calls) == 1
        assert await module._get_pending_for_event(event) is not None

    asyncio.run(scenario())


def test_closed_runtime_removes_parallel_registration(fakes, monkeypatch):
    from test_parallel_tool_use import FakeRegistryManager, FakeRegistryContext, fake_tool, _build_healing_runner
    from astrna.runtime import AstrNaRuntime

    manager = FakeRegistryManager([fake_tool("target")])
    runtime = AstrNaRuntime(context=FakeRegistryContext(manager),
                           config={"parallel_tool_use_enabled": False,
                                   "parallel_tool_use_allowlist": ["target"]},
                           logger=fakes.Logger())
    monkeypatch.setattr(runtime.parallel_tool_use, "_load_runner_cls", _build_healing_runner)
    runtime.update_dashboard_switch("parallel_tool_use_enabled", True)
    assert any(tool.name == "astrna_parallel_tool_use" for tool in manager.func_list)
    asyncio.run(runtime.terminate())
    runtime.update_dashboard_switch("parallel_tool_use_enabled", True)
    assert not any(tool.name == "astrna_parallel_tool_use" for tool in manager.func_list)
