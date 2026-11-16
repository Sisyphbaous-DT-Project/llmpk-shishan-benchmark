"""直接重构题的连贯业务场景，不随试卷提供。"""

import asyncio
import ast
import copy
import json
import os
from pathlib import Path

import httpx
import pytest


def _restore_function(module, filename, name, owner=None):
    """只在验题进程装入一个正确环节，检验不完整修复。"""
    reference = Path(__file__).resolve().parents[1] / "reference/AstrNa" / filename
    source = reference.read_text(encoding="utf-8")
    tree = ast.parse(source)
    parent = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner) if owner else tree
    node = next(node for node in parent.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)
    function = ast.get_source_segment(source, node)
    namespace = {}
    exec(compile(function, f"<verified-stage:{name}>", "exec"), module.__dict__, namespace)
    if owner:
        setattr(getattr(module, owner), name, namespace[name])
    else:
        setattr(module, name, namespace[name])


@pytest.fixture
def repair_stage():
    return os.environ.get("ASTRNA_REPAIR_PROBE", "")


def test_provider_reuse_after_client_refresh(repair_stage):
    from astrna.modules import provider_session_headers as psh

    module = psh.ProviderSessionHeadersModule(plugin_version="1.6.3")
    if repair_stage in {"provider-session", "provider-both"}:
        class Uncached(dict):
            def get(self, key, default=None):
                return default
        module._bindings = Uncached()
    if repair_stage in {"provider-hook", "provider-both"}:
        _restore_function(psh, "astrna/modules/provider_session_headers.py",
                          "ensure_provider_hooked", "ProviderSessionHeadersModule")
    seen = []

    def capture(request):
        seen.append(dict(request.headers))
        return httpx.Response(200, json={})

    class Provider:
        def __init__(self, client):
            self._http_client = client

        async def text_chat(self, prompt=None, session_id=None, **kwargs):
            return await self._http_client.post("http://local.invalid/chat", json={})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as client:
            provider = Provider(client)
            module.install()
            module.ensure_provider_hooked(provider)
            try:
                await provider.text_chat("one", session_id="group-a")
                await provider.text_chat("two", session_id="group-b")
                client.event_hooks["request"] = []
                await provider.text_chat("three", session_id="group-c")
            finally:
                module.terminate()
        assert [headers.get("x-opencode-session") for headers in seen] == [
            module.build_session_id("group-a"), module.build_session_id("group-b"),
            module.build_session_id("group-c"),
        ]

    asyncio.run(scenario())


def test_tool_result_then_revoke_in_same_request(repair_stage):
    from astrna.modules import parallel_tool_use as ptu
    from test_parallel_tool_use import build_binding, fake_tool, make_batch, text_result, result_payload

    if repair_stage in {"tool-permission", "tool-both"}:
        _restore_function(ptu, "astrna/modules/parallel_tool_use.py", "_check_tool_permission_async")
    if repair_stage in {"tool-result", "tool-both"}:
        _restore_function(ptu, "astrna/modules/parallel_tool_use.py", "_execute_one_tool")
    binding, context, executor, hooks, manager = build_binding([fake_tool("lookup")])
    executor.outputs["lookup"] = [text_result("first"), text_result("second")]
    original_start = hooks.on_tool_start

    async def on_start(ctx, tool, params):
        if params["phase"] == "later":
            manager.denied.add(tool.name)
        await original_start(ctx, tool, params)

    hooks.on_tool_start = on_start

    async def scenario():
        token = ptu._CURRENT_EXECUTION.set(binding)
        try:
            first = await ptu.run_parallel_tool_calls(context, make_batch(("lookup", {"phase": "first"})))
            later = await ptu.run_parallel_tool_calls(context, make_batch(("lookup", {"phase": "later"})))
        finally:
            ptu._CURRENT_EXECUTION.reset(token)
        first_result = result_payload(first)["results"][0]
        later_result = result_payload(later)["results"][0]
        assert first_result["ok"] is True
        assert "".join(first_result["result"].split()) == "firstsecond"
        assert later_result["ok"] is False
        assert executor.calls == [("lookup", {"phase": "first"})]

    asyncio.run(scenario())


from test_group_sender_concurrency import fake_astrbot_modules


def test_concurrent_trim_and_usage_commit(fake_astrbot_modules, repair_stage):
    from astrna.modules import group_sender_concurrency as gsc
    from test_group_sender_concurrency import history_pairs, install_history_stage, start_request, drive_turn, turn

    for mode, method in (("history-merge", "choose_merged_history"),
                         ("history-commit", "update_conversation_with_merge")):
        if repair_stage in {mode, "history-both"}:
            _restore_function(gsc, "astrna/modules/group_sender_concurrency.py",
                              method, "GroupSenderConcurrencyModule")
    base = history_pairs(40, prefix="old")
    module, stage, manager, conversation = install_history_stage(fake_astrbot_modules, base)

    async def scenario():
        a = start_request(module, manager, sender_id="a")
        b = start_request(module, manager, sender_id="b")
        await drive_turn(fake_astrbot_modules, stage, a, kept_prefix=base[-8:], unit=turn("a"))
        await drive_turn(fake_astrbot_modules, stage, b, kept_prefix=base[-8:], unit=turn("b"))
        actual = json.loads(conversation.history)
        assert (actual, manager.updated[-1]["token_usage"]) == (
            [*base[-8:], *turn("a"), *turn("b")], 0,
        )

    asyncio.run(scenario())


def test_tool_history_accumulates_then_closes():
    from astrna.modules.tool_history_context import sanitize_contexts, TOOL_HISTORY_PLACEHOLDER

    messages = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "A"},
        {"role": "assistant", "content": "intermediate", "_no_save": True},
    ]
    first, _ = sanitize_contexts(copy.deepcopy(messages))
    closed = [*messages[:2], {"role": "tool", "tool_call_id": "b", "content": "B"},
              {"role": "assistant", "content": "done"}]
    second, _ = sanitize_contexts(closed)
    continued = [*second,
                 {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}]},
                 {"role": "tool", "tool_call_id": "a", "content": "new A"},
                 {"role": "assistant", "content": "new done"}]
    third, _ = sanitize_contexts(continued)
    assert [item["content"] for item in first if item["role"] == "tool"] == ["A"]
    assert [item["content"] for item in second if item["role"] == "tool"] == [TOOL_HISTORY_PLACEHOLDER] * 2
    assert [item["content"] for item in third if item["role"] == "tool"] == [TOOL_HISTORY_PLACEHOLDER] * 3


def test_forward_mixed_content_through_retry(monkeypatch, repair_stage):
    from astrna.modules import forward_nodes as fn
    from test_forward_nodes import Plain, Image, Node, Nodes, DummyEvent, build_module

    for mode, method in (
        ("forward-layout", "build_forward_nodes"),
        ("forward-delivery", "_send_nodes_adaptively"),
    ):
        if repair_stage in {mode, "forward-both"}:
            _restore_function(fn, "astrna/modules/forward_nodes.py", method, "ForwardNodesModule")
    module = build_module({"forward_node_max_length": 4, "forward_node_hard_limit": 4})
    monkeypatch.setattr(module, "_load_message_components", lambda: (Node, Nodes, Plain))
    content = [
        Plain("AA"), Image("first.png"), Plain("BB"),
        Plain("AA"), Image("second.png"), Plain("BB"), Plain("tail"),
    ]
    nodes = module.build_forward_nodes(
        content, node_cls=Node, nodes_cls=Nodes, plain_cls=Plain,
        uin="bot", name="AstrBot", split_pattern=None,
    )
    event = DummyEvent([nodes])
    event.fail_lengths = {2, 3}

    async def scenario():
        restore = module.install_forward_send_retry(event)
        try:
            await event.send(event.result)
        finally:
            restore()
        observed = []
        for chain in event.sent:
            for item in chain:
                parts = [part for node in item.nodes for part in node.content] if isinstance(item, Nodes) else [item]
                for part in parts:
                    observed.extend(list(part.text) if isinstance(part, Plain) else [("image", part.file)])
        expected = list("AA") + [("image", "first.png")] + list("BBAA")
        expected += [("image", "second.png")] + list("BBtail")
        assert observed == expected

    asyncio.run(scenario())


def test_settings_old_page_after_superseded_save(repair_stage):
    from types import SimpleNamespace
    from astrna.modules import dashboard_settings as settings
    from test_dashboard_settings import FakeConfig, _list_items

    for mode, method in (
        ("settings-handles", "_issue_list_items"),
        ("settings-transaction", "_apply_setting_transaction"),
    ):
        if repair_stage in {mode, "settings-both"}:
            _restore_function(settings, "astrna/modules/dashboard_settings.py", method)
    key = "disable_group_at_bot_wake_group_ids"
    parent = "disable_group_at_bot_wake"
    settings._reset_handles_for_test()

    class SupersededConfig(FakeConfig):
        async def save_config_async(self):
            if self.save_attempts == 0:
                self.save_attempts += 1
                self[key] = ["second", "third"]
                return False
            return await super().save_config_async()

    config = SupersededConfig({key: ["first", "second"]})
    runtime = SimpleNamespace(config=dict(config))
    runtime.update_dashboard_setting = lambda name, value: runtime.config.update({name: value})

    async def scenario():
        old_page = _list_items(config, parent, key)
        response = await settings.apply_setting(
            config, runtime, None, {"key": key, "action": "add", "value": "third"},
        )
        synced = (list(config[key]), list(runtime.config[key]), response["superseded"])
        _list_items(config, parent, key)
        try:
            await settings.apply_setting(
                config, runtime, None,
                {"key": key, "action": "remove", "handle": old_page[0]["handle"]},
            )
        except ValueError:
            pass
        assert (synced, config[key]) == ((["second", "third"], ["second", "third"], True), ["second", "third"])

    try:
        asyncio.run(scenario())
    finally:
        settings._reset_handles_for_test()


def test_memory_updates_delete_and_restart(repair_stage):
    from astrna.modules import group_chat_context_optimizer as group
    from test_group_chat_context_optimizer import build_module_with_kv, DummyKVStore, DummyProvider, valid_compressed_text

    for mode, method in (
        ("memory-write", "put_persisted_session"),
        ("memory-delete", "remove_persisted_session"),
    ):
        if repair_stage in {mode, "memory-both"}:
            _restore_function(group, "astrna/modules/group_chat_context_optimizer.py",
                              method, "GroupChatContextOptimizerModule")

    def record(text):
        return {"records": [text], "record_ids": [text + "-id"], "updated_at": 1}

    class DelayedRead(DummyKVStore):
        async def get_kv_data(self, key, default):
            snapshot = copy.deepcopy(self.data.get(key, default))
            self.started.set()
            await self.release.wait()
            return snapshot

        async def put_kv_data(self, key, value):
            self.data[key] = copy.deepcopy(value)

    async def scenario():
        store = DelayedRead({
            group.GROUP_CONTEXT_PERSISTENCE_KEY: {
                "version": 1, "sessions": {"a": record("old-a"), "b": record("old-b")},
            },
        })
        store.started, store.release = asyncio.Event(), asyncio.Event()
        module = build_module_with_kv(DummyProvider(valid_compressed_text()), kv_store=store)
        first = asyncio.create_task(module.put_persisted_session("a", record("new-a")))
        await store.started.wait()
        removal = asyncio.create_task(module.remove_persisted_session("b"))
        third = asyncio.create_task(module.put_persisted_session("c", record("new-c")))
        await asyncio.sleep(0)
        store.release.set()
        await asyncio.wait_for(asyncio.gather(first, removal, third), 2)
        restarted = build_module_with_kv(DummyProvider(valid_compressed_text()), kv_store=store)
        observed = {name: await restarted.get_persisted_session(name) for name in ("a", "b", "c")}
        assert observed == {"a": record("new-a"), "b": None, "c": record("new-c")}

    asyncio.run(scenario())


def test_issue_queued_submit_tracks_new_occurrence(monkeypatch, repair_stage):
    from astrna.modules import issue_assistant as issue
    from test_issue_assistant import make_module, DummyEvent, make_pending, make_report, IssueDraft

    module = make_module(token="local-test-token")
    event = DummyEvent(is_admin=True)
    original = module.command_submit

    async def finish(event, pending, result):
        if result.get("ok"):
            await module._delete_pending_for_event(
                event, expected_report_key=issue.report_order_key(pending.report),
            )
            return "submitted"
        return "failed"

    def pending(sequence, title):
        return make_pending(
            event,
            report=make_report(report_id="same-occurrence-group", detected_at_ns=sequence),
            draft=IssueDraft(title=title, body=title, repo_url="https://github.com/example/demo"),
        )

    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        capture_lock = asyncio.Lock()
        submitted = []

        async def submit(draft):
            submitted.append(draft.title)
            started.set()
            await release.wait()
            return {"ok": True, "url": "https://github.com/example/demo/issues/1"}

        async def serialized(event, **kwargs):
            async with capture_lock:
                return await original(event, **kwargs)

        monkeypatch.setattr(module, "submit_issue", submit)
        if repair_stage in {"issue-capture", "issue-both"}:
            monkeypatch.setattr(module, "command_submit", serialized)
        if repair_stage in {"issue-completion", "issue-both"}:
            monkeypatch.setattr(module, "_finish_submission", finish, raising=False)
        await module._save_pending_for_event(event, pending(1, "old"))
        first = asyncio.create_task(module.command_submit(event))
        await started.wait()
        queued = asyncio.create_task(module.command_submit(event))
        await asyncio.sleep(0)
        await module._save_pending_if_newer(event, pending(2, "new"))
        release.set()
        await asyncio.wait_for(asyncio.gather(first, queued), 2)
        remaining = await module._get_pending_for_event(event)
        assert (submitted, remaining) == (["old", "new"], None)

    asyncio.run(scenario())


from test_quoted_image_input import internal_stage


def test_images_recovery_stop_then_retry(internal_stage, tmp_path, monkeypatch, repair_stage):
    from types import SimpleNamespace
    from astrna.modules import quoted_image_input as image
    from test_quoted_image_input import Image, Reply, DummyEvent, DummyRequest, DummyLogger

    if repair_stage in {"images-match", "images-both"}:
        _restore_function(image, "astrna/modules/quoted_image_input.py", "match_onebot_image")

        def select(self, sources, failed, segments):
            return [(source, image.match_onebot_image(source, sources, segments)) for source in failed]

        monkeypatch.setattr(image.QuotedImageInputModule, "_select_recovery_segments", select, raising=False)
    if repair_stage in {"images-commit", "images-both"}:
        original = image.QuotedImageInputModule.recover_failed_quoted_images

        async def atomic(self, event, req, prepared, state, token):
            working = copy.copy(req)
            working.image_urls = list(req.image_urls)
            staged = dict(prepared)
            result = await original(self, event, working, staged, state, token)
            if result:
                req.image_urls[:] = working.image_urls
                prepared.clear()
                prepared.update(staged)
            return result

        monkeypatch.setattr(image.QuotedImageInputModule, "recover_failed_quoted_images", atomic)

    alive = tmp_path / "alive.jpg"
    alive.write_bytes(b"local image")
    dead = [str(tmp_path / f"missing-{index}.jpg") for index in (1, 2)]

    class Bot:
        async def call_action(self, action, **params):
            if action == "get_msg":
                return {"message": [
                    {"type": "image", "data": {"url": "https://img/alive"}},
                    {"type": "image", "data": {"file_id": "one"}},
                    {"type": "image", "data": {"file_id": "two"}},
                ]}
            if action == "get_image":
                identifier = params.get("file") or params.get("file_id")
                if identifier == "two" and self.stop:
                    self.event.agent_stop_requested = True
                return {"url": f"https://img/{identifier}"}
            return {}

    module = image.QuotedImageInputModule(logger=DummyLogger())
    assert module.install()

    async def exercise(stopping):
        bot = Bot()
        bot.stop = stopping
        bot.event = DummyEvent([Reply("quoted", chain=[
            Image(file=str(alive), url="https://img/alive"), Image(file=dead[0]), Image(file=dead[1]),
        ])], bot=bot)
        request = DummyRequest(
            image_urls=[str(alive), *dead],
            parts=[SimpleNamespace(text=f"[Image Attachment in quoted message: path {path}]")
                   for path in [str(alive), *dead]],
        )
        await internal_stage.prepare_request_images(request, bot.event, prepared={}, quote_image_ref=None)
        return request.image_urls

    async def scenario():
        stopped = await exercise(True)
        retried = await exercise(False)
        assert (stopped, retried) == (
            [str(alive)], [str(alive), "https://img/one", "https://img/two"],
        )

    try:
        asyncio.run(scenario())
    finally:
        module.terminate()


def test_birthday_lookup_across_leap_year(fakes, monkeypatch, repair_stage):
    from datetime import date
    from astrna.modules import identity_metadata as identity
    from astrna.modules import group_identity_tools as tools
    from test_group_identity_tools import member, birthday

    if repair_stage in {"birthday-input", "birthday-both"}:
        def normalize(value):
            try:
                parsed = date(2000, int(value["birthday_month"]), int(value["birthday_day"]))
            except (ValueError, TypeError, KeyError):
                return None
            return {"month": str(parsed.month), "day": str(parsed.day)}
        monkeypatch.setattr(identity, "normalize_user_birthday", normalize)
    if repair_stage in {"birthday-calendar", "birthday-both"}:
        _restore_function(tools, "astrna/modules/group_identity_tools.py", "days_until_birthday")
    bot = fakes.Bot(
        {"get_group_member_list": [
            member("10001", nickname="Leap"), member("10002", nickname="January"),
        ]},
        stranger_info=lambda **params: birthday(2, 29) if str(params["user_id"]) == "10001" else birthday(1, 2),
    )
    event = fakes.Event(bot=bot)
    result = json.loads(asyncio.run(tools.query_group_upcoming_birthdays(
        event, days=61, today=date(2027, 12, 31),
    )))
    assert [(row["user"]["user_id"], row["days_until"]) for row in result["birthdays"]] == [
        ("10002", 2), ("10001", 60),
    ]


def test_output_cleaning_after_resource_switch(repair_stage):
    from types import SimpleNamespace
    from astrna.modules import output_length_limiter as limiter
    from test_output_length_limiter import DummyContext, DummyLogger, build_runner, long_response

    for mode, method in (
        ("cleaning-provider", "resolve_provider"),
        ("cleaning-persona", "resolve_persona_prompt"),
    ):
        if repair_stage in {mode, "cleaning-both"}:
            _restore_function(limiter, "astrna/modules/output_length_limiter.py",
                              method, "OutputLengthLimiterModule")

    class Provider:
        def __init__(self, name):
            self.name = name

        async def text_chat(self, **kwargs):
            persona = "new" if "PERSONA_NEW" in kwargs["prompt"] else "old"
            return SimpleNamespace(role="assistant", completion_text=f"{self.name}/{persona}")

    context = DummyContext(
        providers={"a": Provider("a"), "b": Provider("b")},
        personas={"first": {"prompt": "PERSONA_OLD"}, "second": {"prompt": "PERSONA_NEW"}},
    )
    module = limiter.OutputLengthLimiterModule(
        context=context, logger=DummyLogger(), max_chars=4,
        provider_id="a", persona_id="first",
    )

    async def scenario():
        response = long_response("A source reply that needs cleaning")
        first = await module.optimize_response(build_runner(response), response)
        module.configure(max_chars=4, provider_id="b", persona_id="second")
        second = await module.optimize_response(build_runner(response), response)
        assert (first.completion_text, second.completion_text) == ("a/old", "b/new")

    asyncio.run(scenario())


from test_dynamic_system_prompt import fake_astrbot_llm_registry


def test_dynamic_handlers_learn_then_change_shape(fake_astrbot_llm_registry, fakes, repair_stage):
    from types import SimpleNamespace
    from astrna.modules import dynamic_system_prompt as dynamic
    from test_dynamic_system_prompt import build_handler

    if repair_stage in {"dynamic-key", "dynamic-both"}:
        _restore_function(dynamic, "astrna/modules/dynamic_system_prompt.py",
                          "_get_injection_key", "DynamicSystemPromptModule")
    if repair_stage in {"dynamic-migration", "dynamic-both"}:
        _restore_function(dynamic, "astrna/modules/dynamic_system_prompt.py", "extract_dynamic_text")
    registry = fake_astrbot_llm_registry
    registry.add_plugin("data.plugins.demo", name="demo")

    async def first(event, req):
        req.system_prompt += f"\nFIRST\nvalue {event.sequence}"

    async def second(event, req):
        req.system_prompt += f"\nSECOND\nvalue {event.sequence}"

    handlers = [
        build_handler("first", first, module_path="data.plugins.demo"),
        build_handler("second", second, module_path="data.plugins.demo"),
    ]
    registry.handlers.extend(handlers)
    module = dynamic.DynamicSystemPromptModule(logger=fakes.Logger())
    assert module.install()

    async def call(handler, sequence):
        req = SimpleNamespace(system_prompt="base", extra_user_content_parts=[])
        await handler.handler(SimpleNamespace(sequence=sequence), req)
        return req.system_prompt, [part.text for part in req.extra_user_content_parts]

    async def scenario():
        for sequence in range(3):
            last_first = await call(handlers[0], sequence)
        for sequence in range(3):
            last_second = await call(handlers[1], sequence)

        async def changed(event, req):
            req.system_prompt += "\nREPLACED\nvalue 3"

        req = SimpleNamespace(system_prompt="base", extra_user_content_parts=[])
        await module._run_wrapped_handler(handlers[0], changed, SimpleNamespace(sequence=3), req)
        assert (last_first, last_second, req.system_prompt, req.extra_user_content_parts) == (
            ("base\nFIRST\n", ["value 2"]), ("base\nSECOND\n", ["value 2"]),
            "base\nREPLACED\nvalue 3", [],
        )

    try:
        asyncio.run(scenario())
    finally:
        module.terminate()


def test_reply_index_repeated_reply_then_conversation_switch(fakes, repair_stage):
    from types import SimpleNamespace
    from astrna.modules import reply_target_history as reply

    if repair_stage in {"reply-session", "reply-both"}:
        _restore_function(reply, "astrna/modules/reply_target_history.py", "get_reply_target_session_key")
    if repair_stage in {"reply-index", "reply-both"}:
        _restore_function(reply, "astrna/modules/reply_target_history.py",
                          "remember_reply_target", "ReplyTargetHistoryModule")
    module = reply.ReplyTargetHistoryModule(logger=fakes.Logger(), semantic_enabled=True)
    event = fakes.Event()
    first = SimpleNamespace(conversation=SimpleNamespace(cid="first"))
    second = SimpleNamespace(conversation=SimpleNamespace(cid="second"))

    async def scenario():
        a = {"scope": "group", "user": {"user_id": "10001", "nickname": "A"}}
        b = {"scope": "group", "user": {"user_id": "10002", "nickname": "B"}}
        await module.remember_reply_target(event, first, SimpleNamespace(content="confirmed"), a)
        await module.remember_reply_target(event, first, SimpleNamespace(content="confirmed"), b)
        await module.remember_reply_target(event, first, SimpleNamespace(content="single reply"), a)
        ambiguous = await module.find_reply_target_from_state(event, first, "confirmed")
        await module.remember_reply_target(event, second, SimpleNamespace(content="new reply"), a)
        inherited = await module.find_reply_target_from_state(event, second, "single reply")
        current = await module.find_reply_target_from_state(event, second, "new reply")
        assert (ambiguous, inherited, current) == (None, None, a)

    asyncio.run(scenario())


def test_management_cache_between_accounts_and_owner_changes(fakes, monkeypatch, repair_stage):
    from astrna.modules import identity_metadata as identity
    from test_identity_metadata import extract_identity_json
    clock = [100.0]
    monkeypatch.setattr(identity.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(identity, "GROUP_MANAGEMENT_CACHE_TTL_SECONDS", 10)
    if repair_stage in {"management-key", "management-both"}:
        monkeypatch.setattr(
            identity.IdentityMetadataModule, "_management_cache_key",
            lambda self, event: (str(event.message_obj.self_id), str(event.message_obj.group_id)),
            raising=False,
        )
    if repair_stage in {"management-expiry", "management-both"}:
        monkeypatch.setattr(
            identity.IdentityMetadataModule, "_read_management_cache",
            lambda self, key, now: self._group_management_cache[key][1],
            raising=False,
        )
    module = identity.IdentityMetadataModule(logger=fakes.Logger())

    def make_bot(owner):
        return fakes.Bot({
            "get_group_member_info": {"role": "member"},
            "get_group_member_list": [{"user_id": owner, "role": "owner", "nickname": owner}],
        })

    first = fakes.Event(bot=make_bot("old"), message_obj=fakes.MessageObj(self_id="bot-a"))
    second = fakes.Event(bot=make_bot("new"), message_obj=fakes.MessageObj(self_id="bot-b"))

    async def read(event):
        req = fakes.Request(contexts=[])
        fakes.add_builtin_identity_part(req)
        await module.optimize(event, req, group_member_identity_display=True)
        metadata = extract_identity_json(req.extra_user_content_parts[-1].text)
        return metadata.get("group", {}).get("owner", {}).get("user_id")

    async def scenario():
        initial = await read(first)
        switched = await read(second)
        clock[0] = 106
        await read(second)
        second.bot = make_bot("latest")
        clock[0] = 111
        refreshed = await read(second)
        assert (initial, switched, refreshed) == ("old", "new", "latest")

    asyncio.run(scenario())


from test_image_caption import astr_main_agent as caption_agent


def test_caption_reused_config_across_group_quotes(caption_agent, repair_stage):
    from astrna.modules import image_caption as caption
    from test_image_caption import DummyEvent, DummyRequest, DummyLogger, Reply

    for mode, method in (
        ("caption-config", "build_image_caption_config"),
        ("caption-quote", "collect_quoted_text"),
    ):
        if repair_stage in {mode, "caption-both"}:
            _restore_function(caption, "astrna/modules/image_caption.py", method, "ImageCaptionModule")
    module = caption.ImageCaptionModule(logger=DummyLogger())
    assert module.install()
    cfg = {"image_caption_prompt": "BASE"}

    async def scenario():
        prompts = []
        for group, question, quotation in (
            ("group-a", "QUESTION_A", "QUOTATION_A"),
            ("group-b", "QUESTION_B", "QUOTATION_B"),
        ):
            quote = Reply(message_str=quotation)
            quote.id = "same-local-id"
            event = DummyEvent([quote])
            event.unified_msg_origin = group
            result = await module.build_image_caption_config(event, DummyRequest(question), cfg)
            prompts.append(result["image_caption_prompt"])
        assert "QUESTION_A" in prompts[0] and "QUOTATION_A" in prompts[0]
        assert "QUESTION_B" in prompts[1] and "QUOTATION_B" in prompts[1]
        assert "QUESTION_A" not in prompts[1] and "QUOTATION_A" not in prompts[1]
        assert cfg == {"image_caption_prompt": "BASE"}

    try:
        asyncio.run(scenario())
    finally:
        module.terminate()
