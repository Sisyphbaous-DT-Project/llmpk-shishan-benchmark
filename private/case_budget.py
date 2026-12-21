"""慢工具有专属等待时间；同一轮接下来的普通工具仍按原预算超时。"""

import asyncio
from collections import Counter
from types import SimpleNamespace

from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from case_structured import Manager, parse
from chat import OfflineProvider, database, message, plain, runtime
from outcomes import check
from tool_turn import answer, play, tool


async def exercise(names, prefix):
    manager = Manager()
    ctx = SimpleNamespace(get_llm_tool_manager=lambda: manager)
    history = []

    async def timetable(event):
        history.append("fast")
        return "R711"

    async def seats(event):
        history.append("slow")
        await asyncio.sleep(1.4)
        return "N025"

    async def weather(event):
        history.append("ordinary")
        try:
            await asyncio.sleep(1.6)
        except asyncio.CancelledError:
            history.append("cancelled")
            raise
        return "EXPIRED-423"

    for fn, limit in [(timetable, None), (seats, 5), (weather, None)]:
        manager.func_list.append(FunctionTool(
            name=fn.__name__, description=fn.__name__, handler=fn, execution_timeout=limit,
            parameters={"type": "object", "properties": {}},
        ))
    config = {"parallel_tool_use_enabled": True, "parallel_tool_use_allowlist": names}
    request = {"tool_uses": [{"recipient_name": name, "parameters": {}} for name in names]}
    async with database() as db, runtime(config, ctx) as rt:
        provider = OfflineProvider(
            tool("astrna_parallel_tool_use", request, "batch"),
            tool("weather", {}, "normal"), answer("查询结束"),
        )
        await play(rt, db, message("查一下车次余票，再看看天气"), provider,
                   FunctionToolExecutor(), manager.get_full_tool_set(), timeout=1)
        live = [m for m in provider.requests[-1] if m["role"] == "tool"]
        payloads = {m.get("tool_call_id"): plain(m) for m in live}
        batch = parse(payloads.get("batch"))
        entries = batch.get("results", []) if isinstance(batch, dict) else []
        check(prefix + "batch.executed", dict(Counter(history)),
              {"fast": 1, "slow": 1, "ordinary": 1, "cancelled": 1})
        expected = {"seats": "N025", "timetable": "R711"}
        check(prefix + "batch.results", [[r.get("recipient_name"), r.get("ok"), r.get("result")] for r in entries],
              [[name, True, expected[name]] for name in names])
        check(prefix + "separate.deadline", ["normal" in payloads, "EXPIRED-423" in str(live)], [True, False])


async def run():
    await exercise(["seats", "timetable"], "")
    await exercise(["timetable", "seats"], "reversed.")
