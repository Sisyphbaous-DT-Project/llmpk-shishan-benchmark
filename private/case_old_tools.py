"""旧题的批量调用、状态及连续批次回执，从宿主实际模型输入核对。"""

from types import SimpleNamespace
from unittest.mock import patch

from astrbot.core import sp
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.resource_settings import ResourceRef
from case_reg_delivery_tools import BATCH, LIST, SWITCH, item, local, submit
from case_structured import parse
from chat import OfflineProvider, begin, database, message, plain, runtime, save, start
from mcp.types import CallToolResult, TextContent
from outcomes import check
from tool_turn import answer


async def report_status(case_id):
    calls = []

    async def lookup(event, key):
        calls.append(key)
        text = "正常返回的说明"
        if key == "report":
            text = "未找到该笔记录" if case_id == "005" else "  \n\t "
        return CallToolResult(
            content=[TextContent(type="text", text=text)],
            isError=key == "report" and case_id == "005",
        )

    manager = FunctionToolManager()
    manager.func_list.append(local("lookup", lookup))
    ctx = SimpleNamespace(get_llm_tool_manager=lambda: manager)
    async with database() as db, runtime({SWITCH: True, LIST: ["lookup"]}, ctx) as rt:
        payload = await submit(rt, db, manager.get_full_tool_set(),
                               [item("lookup", "report"), item("lookup", "ordinary")])
    rows = payload.get("results", [])
    error, normal = rows if isinstance(rows, list) and len(rows) == 2 else ({}, {})
    check("executed", sorted(calls), ["ordinary", "report"])
    check("status", error.get("ok"), False)
    check("success", [normal.get("ok"), "正常返回的说明" in str(normal.get("result"))], [True, True])


def rows_for(items, key):
    reports = [m for m in items if m.get("role") == "tool" and m.get("tool_call_id") == key]
    data = parse(plain(reports[0])) if len(reports) == 1 else None
    rows = data.get("results") if isinstance(data, dict) else None
    return rows if isinstance(rows, list) and len(rows) == 2 else [{}, {}]


async def continuous():
    manager = FunctionToolManager()
    calls = []
    revoked = False

    async def timetable(event, key):
        calls.append(("train", key))
        yield "首班车 T307"
        yield "末班车 T921"

    async def notice(event, key):
        calls.append(("board", key))
        return "公告-" + key

    train = local("train", timetable)
    ref = ResourceRef("tool", "plugin", "travel", train.name)
    train.resource_ref = ref
    manager.func_list.extend([train, local("board", notice)])

    class Observer(BaseAgentRunHooks):
        async def on_tool_start(self, run_context, tool, tool_args):
            nonlocal revoked
            if tool.name == "train" and tool_args.get("key") == "tomorrow":
                revoked = True

    async def settings(scope, scope_id, key, default=None):
        if (scope, scope_id, key) == ("global_resource_settings", "global", ref.key):
            return {"permission": "admin" if revoked else "member"}
        return default

    ctx = SimpleNamespace(get_llm_tool_manager=lambda: manager)
    config = {SWITCH: True, LIST: ["train", "board"]}
    periods = ["today", "tomorrow"]
    # 同一轮模型响应安排两个批次，第二批启动时该群成员的列车查询许可被撤回。
    selected = LLMResponse(
        role="assistant", completion_text="", tools_call_name=[BATCH, BATCH],
        tools_call_args=[{"tool_uses": [item("train", k), item("board", k)]} for k in periods],
        tools_call_ids=periods.copy(),
    )
    model = OfflineProvider(selected, answer("已按日期整理。"))
    async with database() as db, runtime(config, ctx) as rt:
        event = message("把今明两天的车次和公告都查一下")
        conv, writer = await begin(db.conversation_store, event)
        req = ProviderRequest(prompt=event.message_str, conversation=conv, contexts=[],
                              func_tool=manager.get_full_tool_set())
        with patch.object(sp, "get_async", settings):
            runner = await start(rt, event, req, model, writer=writer,
                                 executor=FunctionToolExecutor(), hooks=Observer())
            async for _ in runner.step_until_done(4):
                pass
        await save(req, runner, writer)
        await writer.finish_turn("completed")
        rt.end_request_activity(event)
        history = (await db.conversation_store.read(conv.cid)).messages

    check("execution", [revoked, sorted(calls), len(model.requests)],
          [True, [("board", "today"), ("board", "tomorrow"), ("train", "today")], 2])
    for label, records in (("model", model.requests[-1]), ("history", history)):
        first, info = rows_for(records, "today")
        second, other = rows_for(records, "tomorrow")
        segments = "".join(str(first.get("result", "")).split())
        check(label + ".segments", [first.get("ok"), segments], [True, "首班车T307末班车T921"])
        check(label + ".withdrawn", [second.get("ok"), "T307" in str(second), "T921" in str(second)],
              [False, False, False])
        check(label + ".independent", [(r.get("ok"), r.get("result")) for r in (info, other)],
              [(True, "公告-today"), (True, "公告-tomorrow")])


async def run(case_id):
    if case_id in ("005", "006"):
        await report_status(case_id)
    elif case_id == "052":
        await continuous()
    else:
        from case_old_tools_output import clean, dynamic, forward

        await {"060": clean, "061": dynamic, "091": forward}[case_id]()
