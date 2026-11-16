"""压轴题：同一运行流程中多个独立环节的部分修复矩阵。"""

import asyncio
import copy
from contextvars import ContextVar
from types import SimpleNamespace

from test_direct_flows import _restore_function, repair_stage
from test_long_reply_context import astrbot_modules


def test_forward_delivery_and_history_agree(monkeypatch, repair_stage, astrbot_modules):
    from astrna.modules import forward_nodes as forward
    from astrna.modules import long_reply_context as history
    from test_long_reply_context import (
        Plain, Image, Node, Nodes, DummyResult, DummyEvent, DummyLogger,
        DummyConversation, DummyPipelineContext, DummyReq, DummyLLMResponse, Message,
    )
    selected = repair_stage.removeprefix("boss-send-")
    if selected == "both":
        selected = "abc"
    if "a" in selected:
        _restore_function(forward, "astrna/modules/forward_nodes.py", "build_forward_nodes", "ForwardNodesModule")
    if "b" in selected:
        _restore_function(forward, "astrna/modules/forward_nodes.py", "_send_nodes_adaptively", "ForwardNodesModule")
    if "c" in selected:
        _restore_function(history, "astrna/modules/long_reply_context.py", "record_send_result", "LongReplyContextModule")
    forwarding = forward.ForwardNodesModule(logger=DummyLogger(), target_length=4, hard_limit=4)
    monkeypatch.setattr(forwarding, "_load_message_components", lambda: (Node, Nodes, Plain))
    images = [Image(), Image()]
    images[0].file, images[1].file = "first.png", "second.png"
    chain = [Plain("AA"), images[0], Plain("BBAA"), images[1], Plain("BBtail")]
    bundle = forwarding.build_forward_nodes(
        chain, node_cls=Node, nodes_cls=Nodes, plain_cls=Plain,
        uin="bot", name="AstrBot", split_pattern=None,
    )
    context = DummyPipelineContext(DummyConversation())

    class Event(DummyEvent):
        def get_platform_name(self):
            return "aiocqhttp"

        async def send(self, chain):
            chain = getattr(chain, "chain", chain)
            if any(isinstance(part, Nodes) and len(part.nodes) > 1 for part in chain):
                raise RuntimeError("ActionFailed retcode=1200 action='send_group_forward_msg' 发送转发消息失败")
            self.sent.append(list(chain))

    event = Event(result=DummyResult([bundle]), context=context)
    preserving = history.LongReplyContextModule(logger=DummyLogger())

    async def scenario():
        preserving.record_set_result(event, event.result)
        await preserving.optimize_before_respond(event, pipeline_context=context)
        tracker = history.SendTracker()
        untrack = history.install_send_tracker(event, tracker)
        unpatch = forwarding.install_forward_send_retry(event)
        try:
            await event.send(event.result)
        finally:
            unpatch()
            untrack()
        preserving.record_send_result(event, tracker)
        await astrbot_modules.internal_cls()._save_to_history(
            event, DummyReq(context.conversation_manager.conversation),
            DummyLLMResponse("AABBAABBtail"), [Message("assistant", "AABBAABBtail")], None,
        )
        saved = astrbot_modules.internal_cls.saved_calls
        delivered = []
        for sent in event.sent:
            for part in sent:
                parts = [child for node in part.nodes for child in node.content] if isinstance(part, Nodes) else [part]
                for child in parts:
                    delivered.extend(list(child.text) if isinstance(child, Plain) else [("image", child.file)])
        expected = list("AA") + [("image", "first.png")] + list("BBAA") + [("image", "second.png")] + list("BBtail")
        records = list(context.group_chat_context.raw_records[event.unified_msg_origin])
        assert delivered == expected
        assert len(saved) == 1
        assert saved[-1]["all_messages"][-1].content == "AABBAABBtail"
        assert len(records) == 1 and "AABBAABBtail" in records[0]

    try:
        preserving.install()
        asyncio.run(scenario())
    finally:
        preserving.terminate()


def test_memory_delete_stop_and_restart(monkeypatch, repair_stage):
    from astrna.modules import group_chat_context_optimizer as memory
    from test_group_chat_context_optimizer import build_module_with_kv, DummyProvider, DummyKVStore, valid_compressed_text
    selected = repair_stage.removeprefix("boss-memory-")
    if selected == "both":
        selected = "abc"
    if "a" in selected:
        async def serialized_write(self, umo, session, *, event=None, lifecycle_token=None):
            if not self._persistence_operation_current(event=event, lifecycle_token=lifecycle_token):
                return
            async with self._persisted_state_lock:
                state = await self._ensure_persisted_state_loaded_locked()
                sessions = dict(state.get("sessions", {}))
                sessions[umo] = session
                await self._save_persisted_state_locked({
                    **state, "sessions": memory.trim_persisted_sessions(sessions),
                })
        monkeypatch.setattr(memory.GroupChatContextOptimizerModule, "put_persisted_session", serialized_write)
    if "b" in selected:
        _restore_function(memory, "astrna/modules/group_chat_context_optimizer.py",
                          "remove_persisted_session", "GroupChatContextOptimizerModule")
    if "c" in selected:
        current = ContextVar("authoring_memory_write", default=(None, None))
        put = memory.GroupChatContextOptimizerModule.put_persisted_session
        save = memory.GroupChatContextOptimizerModule._save_persisted_state_locked

        async def bound(self, umo, session, *, event=None, lifecycle_token=None):
            token = current.set((event, lifecycle_token))
            try:
                return await put(self, umo, session, event=event, lifecycle_token=lifecycle_token)
            finally:
                current.reset(token)

        async def guarded(self, state, **kwargs):
            event, lifecycle_token = current.get()
            if not self._persistence_operation_current(event=event, lifecycle_token=lifecycle_token):
                return
            return await save(self, state, **kwargs)

        monkeypatch.setattr(memory.GroupChatContextOptimizerModule, "put_persisted_session", bound)
        monkeypatch.setattr(memory.GroupChatContextOptimizerModule, "_save_persisted_state_locked", guarded)

    def record(text):
        return {"records": [text], "record_ids": [text], "updated_at": 1}

    class DelayedStore(DummyKVStore):
        async def get_kv_data(self, key, default):
            value = copy.deepcopy(self.data.get(key, default))
            self.started.set()
            await self.release.wait()
            return value

        async def put_kv_data(self, key, value):
            self.data[key] = copy.deepcopy(value)

    async def scenario():
        store = DelayedStore({memory.GROUP_CONTEXT_PERSISTENCE_KEY: {
            "version": 1, "sessions": {"a": record("old"), "b": record("delete")},
        }})
        store.started, store.release = asyncio.Event(), asyncio.Event()
        module = build_module_with_kv(DummyProvider(valid_compressed_text()), kv_store=store)
        first = asyncio.create_task(module.put_persisted_session("a", record("new")))
        await store.started.wait()
        deletion = asyncio.create_task(module.remove_persisted_session("b"))
        other = asyncio.create_task(module.put_persisted_session("c", record("other")))
        stopped = SimpleNamespace(agent_stop_requested=False)
        cancelled = asyncio.create_task(module.put_persisted_session("d", record("cancelled"), event=stopped))
        await asyncio.sleep(0)
        stopped.agent_stop_requested = True
        store.release.set()
        await asyncio.wait_for(asyncio.gather(first, deletion, other, cancelled), 2)
        restarted = build_module_with_kv(DummyProvider(valid_compressed_text()), kv_store=store)
        observed = {key: await restarted.get_persisted_session(key) for key in ("a", "b", "c", "d")}
        assert observed == {"a": record("new"), "b": None, "c": record("other"), "d": None}

    asyncio.run(scenario())


def test_settings_superseded_failed_save_then_old_button(monkeypatch, repair_stage):
    from astrna.modules import dashboard_settings as settings
    from test_dashboard_settings import FakeConfig, _list_items
    selected = repair_stage.removeprefix("boss-settings-")
    if selected == "both":
        selected = "abc"
    key = "disable_group_at_bot_wake_group_ids"
    parent = "disable_group_at_bot_wake"
    other = "output_length_limit_max_chars"
    if "a" in selected:
        _restore_function(settings, "astrna/modules/dashboard_settings.py", "_issue_list_items")
    if "b" in selected:
        original = settings._apply_setting_transaction

        async def authoritative(shared_config, runtime, context, setting, payload):
            result = await original(shared_config, runtime, context, setting, payload)
            if result.get("superseded"):
                runtime.update_dashboard_setting(setting["key"], shared_config[setting["key"]])
            return result
        monkeypatch.setattr(settings, "_apply_setting_transaction", authoritative)

    class Config(FakeConfig):
        stage = 0

        def update(self, values=None, **kwargs):
            values = dict(values or {}, **kwargs)
            if "c" in selected and self.stage == 2:
                values = {name: value for name, value in values.items() if name == key}
            super().update(values)

        async def save_config_async(self):
            if self.stage == 0:
                self.stage = 1
                self[key] = ["second", "third"]
                return False
            if self.stage == 1:
                self.stage = 2
                self[other] = 88
                raise OSError("temporary persistence failure")
            return await super().save_config_async()

    config = Config({key: ["first", "second"], other: 50})
    runtime = SimpleNamespace(config=dict(config))
    runtime.update_dashboard_setting = lambda name, value: runtime.config.update({name: value})
    settings._reset_handles_for_test()

    async def scenario():
        old = _list_items(config, parent, key)
        await settings.apply_setting(config, runtime, None, {"key": key, "action": "add", "value": "third"})
        synchronized = list(runtime.config[key])
        try:
            await settings.apply_setting(config, runtime, None, {"key": key, "action": "add", "value": "fourth"})
        except OSError:
            pass
        _list_items(config, parent, key)
        try:
            await settings.apply_setting(config, runtime, None,
                                         {"key": key, "action": "remove", "handle": old[0]["handle"]})
        except ValueError:
            pass
        assert (synchronized, config[key], config[other], config.saved_snapshots[-1][other]) == (
            ["second", "third"], ["second", "third"], 88, 88,
        )

    try:
        asyncio.run(scenario())
    finally:
        settings._reset_handles_for_test()
