"""一批并行工具有文本、纯结构化数据和真正的空结果。"""

import json
from collections import Counter
from types import SimpleNamespace

from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from chat import OfflineProvider, database, message, plain, runtime
from mcp.types import CallToolResult, TextContent, Tool
from outcomes import check
from tool_turn import answer, play, tool


class Manager(FunctionToolManager):
    async def _check_tool_permission(self, name, context, resource_key=None):
        return None


def parse(data):
    if isinstance(data, str):
        try:
            return json.loads(data)
        except ValueError:
            pass
    return data


async def run():
    manager = Manager()
    ctx = SimpleNamespace(get_llm_tool_manager=lambda: manager)
    calls = []
    schema = {"type": "object", "properties": {}}
    timetable = {"slot": "16:20", "available": False, "seats": 0}
    bus = {"bus": "B12", "arrive": "15:57"}

    async def schedule(event):
        calls.append("schedule")
        return CallToolResult(content=[], structuredContent=timetable.copy())

    class Transit:
        async def call_tool_with_reconnect(self, tool_name, arguments, read_timeout_seconds):
            calls.append(tool_name)
            return CallToolResult(content=[], structuredContent=bus.copy())

    async def day(event):
        calls.append("day")
        return CallToolResult(content=[TextContent(type="text", text="Saturday")],
                              structuredContent={"shadow": "not a second answer"})

    async def empty(event):
        calls.append("empty")
        return CallToolResult(content=[])

    async def failed(event):
        calls.append("failed")
        return CallToolResult(content=[], structuredContent={"error": "unavailable"}, isError=True)

    async def blank_map(event):
        calls.append("blank_map")
        return CallToolResult(content=[], structuredContent={})

    local = [FunctionTool(name=fn.__name__, handler=fn, description=fn.__name__, parameters=schema)
             for fn in (schedule, day, empty, failed, blank_map)]
    bus_tool = MCPTool(mcp_tool=Tool(name="get.bus", description="query transit", inputSchema=schema),
                       mcp_client=Transit(), mcp_server_name="demo")
    batch = [local[0], bus_tool, *local[1:]]
    manager.func_list.extend(batch)
    names = [entry.name for entry in batch]
    config = {"parallel_tool_use_enabled": True, "parallel_tool_use_allowlist": names}
    async with database() as db, runtime(config, ctx) as rt:
        request = {"tool_uses": [{"recipient_name": name, "parameters": {}} for name in names]}
        provider = OfflineProvider(tool("astrna_parallel_tool_use", request, "group-1"), answer("完成"))
        await play(rt, db, message("把时间和公交一起查一下"), provider,
                   FunctionToolExecutor(), manager.get_full_tool_set())
        check("executions", dict(Counter(calls)), dict.fromkeys(["get.bus", "schedule", "day", "empty", "failed", "blank_map"], 1))
        check("requests", len(provider.requests), 2)
        messages = [m for m in provider.requests[-1] if m.get("role") == "tool"]
        check("roundtrip", [m.get("tool_call_id") for m in messages], ["group-1"])
        payload = parse(plain(messages[0])) if messages else None
        rows = payload.get("results", []) if isinstance(payload, dict) else []
        check("order", [row.get("recipient_name") for row in rows], names)
        data = {row.get("recipient_name"): row for row in rows}
        for name, expected in zip(names, (timetable, bus, "Saturday", None, None, {}), strict=True):
            row = data.get(name, {})
            label = "bus" if name == bus_tool.name else name
            if expected is None:
                check(label, row.get("ok"), False)
            else:
                check(label, [row.get("ok"), parse(row.get("result"))], [True, expected])
