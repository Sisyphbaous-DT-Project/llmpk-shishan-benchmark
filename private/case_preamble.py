"""一次工具执行后，第二次选择工具先得到空结果，补问后改为长文本。"""

from contextlib import contextmanager, nullcontext
from functools import wraps
from types import SimpleNamespace

from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.tool import FunctionTool, ToolSet
from chat import OfflineProvider, database, message, plain, runtime
from mcp.types import CallToolResult, TextContent
from outcomes import check
from tool_turn import answer, play, tool

LONG = "今天的开放时间和乘车安排如下，请参看时间表。" * 45
SHORT = "今天十点开门。"
FIRST = "我去查一下时间表。"
SECOND = "我再确认一下。"


class Cleaner:
    def __init__(self):
        self.calls = []

    async def text_chat(self, **kwargs):
        self.calls.append(kwargs)
        return answer(SHORT)


class Lookup:
    def __init__(self):
        self.calls = []

    async def execute(self, tool, run_context, **kwargs):
        self.calls.append((tool.name, kwargs))
        yield CallToolResult(content=[TextContent(type="text", text="opens 10:00")])


@contextmanager
def listener():
    # 模拟兼容的第三方观察器。它记录调用并将迭代器原样返回。
    previous, visits = {}, []

    def observe(name, original):
        @wraps(original, updated=())
        def forward(*args, **kwargs):
            visits.append(name)
            return original(*args, **kwargs)
        return forward

    for name in ("step", "_iter_llm_responses_with_fallback"):
        previous[name] = getattr(ToolLoopAgentRunner, name)
        setattr(ToolLoopAgentRunner, name, observe(name, previous[name]))
    try:
        yield visits
    finally:
        for name, original in previous.items():
            setattr(ToolLoopAgentRunner, name, original)


async def exercise(db, name, hide, shorten, observe, outside=False):
    cleaner, executor = Cleaner(), Lookup()
    ctx = SimpleNamespace(get_provider_by_id=lambda key: cleaner if key == "clean" else None)
    target = message("今天几点开门")
    event = message("另一群", group="502") if outside else target
    config = {
        "hide_tool_call_preamble": hide,
        "hide_tool_call_preamble_umos": [target.unified_msg_origin],
        "output_length_limit_enabled": shorten, "output_length_limit_max_chars": 120,
        "output_length_limit_provider_id": "clean",
    }
    provider = OfflineProvider(
        tool("lookup", {}, "select-a", FIRST), tool("lookup", {"q": "时间"}, "call-a"),
        tool("lookup", {}, "select-b", SECOND), answer(""), answer(LONG),
    )
    available = ToolSet(tools=[FunctionTool(
        name="lookup", description="查询时间",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}},
    )])
    with listener() if observe else nullcontext() as visits:
        async with runtime(config, ctx) as rt:
            sent, saved = await play(rt, db, event, provider, executor, available, mode="skills_like")
    wanted = SHORT if shorten else LONG
    shown = "".join(sent)
    history = [plain(m) for m in saved if m["role"] == "assistant"]
    hidden = hide and not outside
    check(name + ".executed", executor.calls, [("lookup", {"q": "时间"})])
    check(name + ".cleaned", len(cleaner.calls), int(shorten))
    check(name + ".sent", [shown.count(wanted), shown.count(LONG)], [1, int(not shorten)])
    check(name + ".preamble", [shown.count(FIRST), shown.count(SECOND)], [int(not hidden)] * 2)
    check(name + ".history", [len(history), history == [FIRST, wanted],
                              [plain(m) for m in saved if m["role"] == "tool"]], [2, True, ["opens 10:00"]])
    if observe:
        check(name + ".observer", sorted(set(visits)), ["_iter_llm_responses_with_fallback", "step"])


async def run():
    async with database() as db:
        await exercise(db, "plain", False, False, False)
        await exercise(db, "hide", True, False, False)
        await exercise(db, "limit", False, True, False)
        await exercise(db, "both", True, True, False)
        await exercise(db, "outside", True, True, False, outside=True)
        await exercise(db, "observed", True, True, True)
