"""以真实工具集、执行器和后续模型请求核对批量工具的正常边界。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

from astrbot.core import sp
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.resource_settings import ResourceRef
from chat import OfflineProvider, database, finish_step, message, plain, runtime, start
from outcomes import check
from tool_turn import answer, play, tool

BATCH = "astrna_parallel_tool_use"
SWITCH = "parallel_tool_use_enabled"
LIST = "parallel_tool_use_allowlist"


def local(name, handler):
    return FunctionTool(name=name, handler=handler, description=name, parameters={
        "type": "object", "properties": {"key": {"type": "string"}},
    })


def item(name, key):
    return {"recipient_name": name, "parameters": {"key": key}}


def request(items):
    return tool(BATCH, {"tool_uses": items}, "order")


async def submit(rt, db, tools, items, *, admin=False):
    event = message("把这几项一起查一下")
    if admin:
        event.role = "admin"
    provider = OfflineProvider(request(items), answer("查询完成"))
    await play(rt, db, event, provider, FunctionToolExecutor(), tools)
    messages = [m for m in provider.requests[-1] if m.get("role") == "tool"]
    if len(messages) != 1 or messages[0].get("tool_call_id") != "order":
        return {}
    try:
        result = json.loads(plain(messages[0]))
    except ValueError:
        return {}
    return result if isinstance(result, dict) else {}


async def registration(db):
    manager = FunctionToolManager()
    context = SimpleNamespace(get_llm_tool_manager=lambda: manager)

    def available():
        return sum(t.name == BATCH and t.active for t in manager.get_registered_tools())

    async with runtime({SWITCH: True}, context) as rt:
        check("batch.empty", available(), 0)
        rt.update_dashboard_setting(LIST, ["lookup"])
        rt.update_dashboard_setting(LIST, ["lookup"])
        check("batch.register", available(), 1)
        rt.update_dashboard_switch(SWITCH, False)
        closed = available()
        rt.update_dashboard_switch(SWITCH, True)
        opened = available()
        rt.update_dashboard_setting(LIST, [])
        check("batch.toggle", [closed, opened, available()], [0, 1, 0])
        rt.update_dashboard_setting(LIST, ["lookup"])
    check("batch.unload", available(), 0)

    # 同名第三方工具在 AstrNa 装卸前后都由原提供者接收。
    receipts = []

    async def guest(event, key):
        receipts.append(key)
        return "original-" + key

    manager.func_list.append(local(BATCH, guest))
    async with runtime({SWITCH: True, LIST: ["lookup"]}, context) as rt:
        provider = OfflineProvider(tool(BATCH, {"key": "guest"}, "existing"), answer("收到"))
        _, history = await play(rt, db, message("原工具"), provider,
                                FunctionToolExecutor(), manager.get_full_tool_set())
    check("batch.foreign", [available(), receipts, [plain(m) for m in history if m["role"] == "tool"]],
          [1, ["guest"], ["original-guest"]])


async def lookups(db):
    manager = FunctionToolManager()
    calls = []
    together = asyncio.Event()

    async def lookup(event, key):
        calls.append(key)
        if key in ("east", "west"):
            if {"east", "west"} <= set(calls):
                together.set()
            await asyncio.wait_for(together.wait(), 3)
        if key == "bad":
            raise ValueError("private-fixture-detail")
        return "open-" + key

    registered = local("lookup", lookup)
    manager.func_list.append(registered)
    ctx = SimpleNamespace(get_llm_tool_manager=lambda: manager)
    async with runtime({SWITCH: True, LIST: ["lookup"]}, ctx) as rt:
        tools = manager.get_full_tool_set()
        items = [item("lookup", key) for key in ("east", "west")]
        payload = await submit(rt, db, tools, items)
        rows = payload.get("results", [])
        check("batch.overlap", [sorted(calls), sorted(r.get("result", "") for r in rows if r.get("ok"))],
              [["east", "west"], ["open-east", "open-west"]])

        calls.clear()
        payload = await submit(rt, db, tools, [item("lookup", "bad"), item("lookup", "good")])
        rows = payload.get("results", [])
        check("batch.failure", [sorted(calls), [r.get("ok") for r in rows],
                                [r.get("result") for r in rows if r.get("ok")],
                                "private-fixture-detail" in str(payload)],
              [["bad", "good"], [False, True], ["open-good"], False])

        for label, keys in [("repeat", ["one", "two", "one"]), ("oversize", list("123456789"))]:
            calls.clear()
            payload = await submit(rt, db, tools, [item("lookup", key) for key in keys])
            check("batch." + label, [list(calls), bool(payload.get("error")), payload.get("results")],
                  [[], True, []])
        calls.clear()
        keys = list("12345678")
        payload = await submit(rt, db, tools, [item("lookup", key) for key in keys])
        check("batch.capacity", [sorted(calls), len([r for r in payload.get("results", []) if r.get("ok")])],
              [keys, 8])


async def eligibility(db):
    manager = FunctionToolManager()
    calls = []

    async def record(event, key):
        calls.append(key)
        return "read-" + key

    restricted = local("archive", record)
    ref = ResourceRef("tool", "plugin", "demo", restricted.name)
    restricted.resource_ref = ref
    paused = local("paused", record)
    paused.active = False
    manager.func_list.extend([restricted, paused, local("read", record), local("other", record),
                              local("removed", record), local("clash", record), local("clash", record),
                              local("send_message_to_user", record)])
    ctx = SimpleNamespace(get_llm_tool_manager=lambda: manager)
    config = {SWITCH: True, LIST: ["archive", "read", "removed", "paused", "clash", "send_message_to_user"]}

    async def setting(scope, scope_id, key, default=None):
        if (scope, scope_id, key) == ("global_resource_settings", "global", ref.key):
            return {"permission": "admin"}
        return default

    with patch.object(sp, "get_async", setting):
        async with runtime(config, ctx) as rt:
            tools = manager.get_full_tool_set()
            tools.remove_tool("removed")
            for name in ("other", "removed", "paused", "clash", "send_message_to_user", "archive"):
                calls.clear()
                batch = [item(name, "restricted"), item("read", "allowed")]
                payload = await submit(rt, db, tools, batch)
                status = [r.get("ok") for r in payload.get("results", [])]
                if name == "archive":
                    # 用同批成功项确认确实走过执行链，不因整批没跑而误判为权限生效。
                    check("batch.archive", [calls.count("restricted"), calls.count("allowed"), len(status)],
                          [0, 1, 2])
                else:
                    check("batch." + name, [list(calls), status], [["allowed"], [False, True]])
            calls.clear()
            payload = await submit(rt, db, tools, [item("archive", "allowed")], admin=True)
            check("batch.admin", [list(calls), [(r.get("ok"), r.get("result")) for r in payload.get("results", [])]],
                  [["allowed"], [(True, "read-allowed")]])


async def stop_batch():
    manager = FunctionToolManager()
    entered, released = asyncio.Event(), asyncio.Event()
    running, cancelled, completed = [], [], []

    async def wait_for_input(event, key):
        running.append(key)
        if len(running) == 2:
            entered.set()
        try:
            await released.wait()
        except asyncio.CancelledError:
            cancelled.append(key)
            raise
        completed.append(key)
        return key

    manager.func_list.append(local("lookup", wait_for_input))
    ctx = SimpleNamespace(get_llm_tool_manager=lambda: manager)
    async with runtime({SWITCH: True, LIST: ["lookup"]}, ctx) as rt:
        event = message("查询")
        req = ProviderRequest(prompt=event.message_str, contexts=[], func_tool=manager.get_full_tool_set())
        provider = OfflineProvider(request([item("lookup", "A"), item("lookup", "B")]))
        runner = await start(rt, event, req, provider, executor=FunctionToolExecutor())
        step = asyncio.create_task(finish_step(runner))
        ready = asyncio.create_task(entered.wait())
        try:
            await asyncio.wait({step, ready}, timeout=4, return_when=asyncio.FIRST_COMPLETED)
            runner.request_stop()
            await asyncio.wait_for(asyncio.shield(step), 5)
            check("batch.stop", [runner.was_aborted(), sorted(running), sorted(cancelled), list(completed)],
                  [True, ["A", "B"], ["A", "B"], []])
        finally:
            released.set()
            ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)
            await step
            rt.end_request_activity(event)


async def run():
    async with database() as db:
        await registration(db)
        await lookups(db)
        await eligibility(db)
    await stop_batch()
