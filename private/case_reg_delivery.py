"""检查宿主在普通聊天、主动消息和实际工具回合中交给平台与历史的内容。"""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.astr_agent_runtime.tools.message_tools import SendMessageToUserTool
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import At, Image, Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.pipeline.process_stage.method.agent_sub_stages import internal
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.context import Context
from chat import OfflineProvider, database, finish_step, message, plain, runtime, start
from outcomes import check
from tool_turn import answer, play, tool

SEND = "send_message_to_user"
SWITCH = "optimize_send_message_to_user"
NOTE = "周末在东门集合。"


async def enter(event):
    """在真实输入阶段记录交给宿主的流式偏好，实际 Runner 由 play 驱动。"""
    config = deepcopy(DEFAULT_CONFIG)
    config["provider_settings"]["streaming_response"] = True
    stage = internal.InternalAgentSubStage()
    await stage.initialize(SimpleNamespace(
        astrbot_config=config, plugin_manager=SimpleNamespace(context=None),
        agent_runtimes={"astrbot": SimpleNamespace(active_turn=lambda umo: None)},
    ))
    prepare = AsyncMock(return_value=None)
    with patch.object(internal, "prepare_agent_input", prepare):
        async for _ in stage.process(event, ""):
            pass
    if prepare.await_count != 1:
        raise RuntimeError("输入阶段没有到达宿主的请求准备入口")
    return prepare.await_args.kwargs["streaming"]


class Dispatch:
    """使用宿主内置发送工具，仅以离线收件箱代替平台。"""

    def __init__(self):
        self.receipts = []
        self.context = Context.__new__(Context)
        self.context.send_message = self.send

    async def send(self, session, chain):
        parts = []
        for item in chain.chain:
            if isinstance(item, Plain):
                parts.append(("text", item.text))
            elif isinstance(item, At):
                parts.append(("at", str(item.qq)))
            elif isinstance(item, Image):
                parts.append(("image", item.file or item.url))
            else:
                parts.append(("other", type(item).__name__))
        self.receipts.append((str(session), parts))
        return True

    def execute(self, tool, run_context, **params):
        # 真实内建发送工具还需要 Agent 的投递策略与授权信息。
        agent = AstrAgentContext(context=self.context, event=run_context.context.event)
        return FunctionToolExecutor.execute(tool, replace(run_context, context=agent), **params)


def send_call(text=NOTE, *, session="", extra=(), narration=""):
    parts = [{"type": "plain", "text": text}, *extra]
    return tool(SEND, {"messages": parts, "session": session}, "notify", narration)


async def notify(rt, db, event, response, more=()):
    endpoint = Dispatch()
    tools = ToolSet(tools=[SendMessageToUserTool(), *more])
    provider = OfflineProvider(response, answer("已处理"))
    streaming = await enter(event)
    sent, history = await play(rt, db, event, provider, endpoint, tools)
    return endpoint.receipts, sent, [plain(m) for m in history if m["role"] == "assistant"], streaming


async def ordinary(db):
    event = message("发给我")
    target = event.unified_msg_origin
    native = [(target, [("text", NOTE)])]
    async with runtime({}) as rt:
        delivered, _, _, stream = await notify(rt, db, event, send_call())
        check("send.default", [delivered, stream], [native, True])

    async with runtime({SWITCH: True}) as rt:
        event = message("再发一次")
        delivered, sent, saved, stream = await notify(rt, db, event, send_call(session=target))
        check("send.current", [delivered, sent, saved], [[], [NOTE], [NOTE]])
        check("send.streaming", stream, False)

        # 复用聊天事件的另一条独立请求没有经过普通聊天的准备链。
        endpoint = Dispatch()
        req = ProviderRequest(prompt="发送提醒", contexts=[], func_tool=ToolSet(tools=[SendMessageToUserTool()]))
        runner = await start(rt, event, req, OfflineProvider(send_call(), answer("好了")),
                             executor=endpoint, prepared=True)
        await finish_step(runner)
        check("send.reused", endpoint.receipts, native)

        abbreviated = []
        for session in ("", "501"):
            delivered, sent, _, _ = await notify(rt, db, message("发到本群"), send_call(session=session))
            abbreviated.append((delivered, sent))
        check("send.short_session", abbreviated, [[[], [NOTE]], [[], [NOTE]]])
        response = send_call(extra=[{"type": "plain", "text": "记得带伞。"}])
        delivered, sent, _, _ = await notify(rt, db, message("两行"), response)
        check("send.lines", [delivered, sent], [[], [NOTE + "\n记得带伞。"]])

        other_sessions = []
        destinations = [message("", group="800"), message("", group="", sender="501")]
        for destination in destinations:
            other = message("给另一个会话发集合提醒")
            other.role = "admin"
            dest = destination.unified_msg_origin
            delivered, sent, _, _ = await notify(rt, db, other, send_call(session=dest))
            other_sessions.append([delivered, NOTE in "".join(sent)])
        check("send.other", other_sessions,
              [[[(e.unified_msg_origin, [("text", NOTE)])], False] for e in destinations])

        url = "https://example.invalid/pic.png"
        for label, component, expected in [
            ("image", {"type": "image", "url": url}, ("image", url)),
            ("mention", {"type": "mention_user", "mention_user_id": "806"}, ("at", "806")),
        ]:
            delivered, _, _, _ = await notify(rt, db, message("发消息"), send_call(extra=[component]))
            check("send." + label, delivered, [(target, [("text", NOTE), expected])])

        for label in ("narrated", "chain"):
            response = send_call(narration="附一条提醒" if label == "narrated" else "")
            if label == "chain":
                response.result_chain = MessageChain().message("附一条提醒")
            delivered, sent, _, _ = await notify(rt, db, message("说一声"), response)
            check("send." + label, [delivered, "".join(sent).count("附一条提醒")], [native, 1])

        listed = []

        async def list_items(event):
            listed.append(event.unified_msg_origin)
            return "一项待办"

        query = FunctionTool(name="list_items", description="待办", parameters={"type": "object"},
                             handler=list_items)
        combined = send_call()
        combined.tools_call_name.append("list_items")
        combined.tools_call_ids.append("list")
        combined.tools_call_args.append({})
        delivered, _, _, _ = await notify(rt, db, message("提醒并查待办"), combined, [query])
        check("send.multiple", [delivered, listed], [native, [target]])

        live, own = message("直播提醒"), message("插件发消息")
        live.set_extra("action_type", "live")
        own.set_extra("provider_request", ProviderRequest(prompt="单独发消息"))
        for label, current in [("live", live), ("independent", own)]:
            delivered, _, _, stream = await notify(rt, db, current, send_call())
            check("send." + label, [delivered, stream], [native, True])
        proactive = message("You are now responding to a scheduled task. 发送提醒")
        delivered, _, _, _ = await notify(rt, db, proactive, send_call())
        check("send.proactive", delivered, native)

        rt.update_dashboard_switch(SWITCH, False)
        delivered, _, _, _ = await notify(rt, db, message("关闭后发送"), send_call())
        check("send.disabled", delivered, native)
        rt.update_dashboard_switch(SWITCH, True)
        # 当前版本的共享响应链在下一次请求预处理时重新挂载。
        await play(rt, db, message("刷新"), OfflineProvider(answer("收到")), None, ToolSet())
        delivered, sent, _, _ = await notify(rt, db, message("重新启用"), send_call())
        check("send.reenabled", [delivered, sent], [[], [NOTE]])

    # 相同宿主进程中，卸载后普通请求重新交给工具。
    async with runtime({}) as rt:
        delivered, _, _, stream = await notify(rt, db, message("重新加载"), send_call())
        check("send.unload", [delivered, stream], [native, True])


async def preambles(db):
    settings = {"hide_tool_call_preamble": True, "hide_tool_call_preamble_all_groups": True}
    async with runtime(settings) as rt:
        async def direct(event):
            await event.send(MessageChain().message("今日已开放"))
            yield None

        notice = FunctionTool(name="direct", handler=direct, description="通知",
                              parameters={"type": "object", "properties": {}})
        provider = OfflineProvider(tool("direct", {}, "post", "我来发个通知。"))
        sent, _ = await play(rt, db, message("发通知"), provider,
                             FunctionToolExecutor(), ToolSet(tools=[notice]))
        output = "".join(sent)
        check("pre.direct", [output.count("今日已开放"), "我来发个通知。" in output], [1, False])
        sent, _ = await play(rt, db, message("说一声"), OfflineProvider(answer("我来发个通知。")),
                             None, ToolSet())
        check("pre.plain", sent, ["我来发个通知。"])

        calls = []

        async def lookup(event, topic):
            calls.append(topic)
            return topic + "已确认"

        for label, group, hidden in [("group", "501", True), ("private", "", False),
                                     ("switch", "", True), ("off", "501", False)]:
            if label == "switch":
                rt.update_dashboard_setting("hide_tool_call_preamble_all_private", True)
            if label == "off":
                rt.update_dashboard_switch("hide_tool_call_preamble", False)
            calls.clear()

            tools = ToolSet(tools=[FunctionTool(
                name="lookup", handler=lookup, description="查询",
                parameters={"type": "object", "properties": {"topic": {"type": "string"}}},
            )])
            before, between, final = "我先查时间。", "再看一下地址。", "明天九点到东门。"
            provider = OfflineProvider(
                tool("lookup", {"topic": "时间"}, "one", before),
                tool("lookup", {"topic": "地址"}, "two", between), answer(final),
            )
            sent, history = await play(rt, db, message("查一下", group=group), provider,
                                       FunctionToolExecutor(), tools)
            output = "".join(sent)
            check("pre." + label, [output.count(x) for x in (before, between, final)],
                  [int(not hidden), int(not hidden), 1])
            if label == "group":
                check("pre.history", [calls, [plain(m) for m in history if m["role"] == "assistant"],
                                      [plain(m) for m in history if m["role"] == "tool"]],
                      [["时间", "地址"], [before, between, final], ["时间已确认", "地址已确认"]])


async def run():
    async with database() as db:
        await ordinary(db)
        await preambles(db)
