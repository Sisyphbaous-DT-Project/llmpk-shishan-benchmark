"""用实际 Runner、模型调用记录与数据库核对限字、降级和停止行为。"""

import asyncio
from types import SimpleNamespace

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.message.components import Image, Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from case_reg_delivery import SWITCH, enter, notify, send_call
from chat import OfflineProvider, database, finish_step, message, plain, runtime, start
from outcomes import check
from tool_turn import answer, play, tool

LIMIT = 24
BODY = "周末图书馆开放，星期六上午十点开始借阅，归还地点仍在一楼。"
SHORT = "周六十点开馆。"
SETTINGS = {
    "output_length_limit_enabled": True,
    "output_length_limit_max_chars": LIMIT,
    "output_length_limit_provider_id": "brief",
}


class Cleaner:
    def __init__(self, reply=SHORT):
        self.reply = reply
        self.calls = []

    async def text_chat(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.reply, Exception):
            raise self.reply
        if callable(self.reply):
            return await self.reply()
        if isinstance(self.reply, LLMResponse):
            return self.reply
        return answer(self.reply)


def context(cleaner):
    return SimpleNamespace(get_provider_by_id=lambda key: cleaner if key == "brief" else None)


async def render(rt, db, event, response):
    streaming = await enter(event)
    sent, saved = await play(rt, db, event, OfflineProvider(response), None, ToolSet())
    return sent, [plain(m) for m in saved if m["role"] == "assistant"], streaming


async def limits(db):
    cleaner = Cleaner()
    ctx = context(cleaner)
    async with runtime({}, ctx) as rt:
        check("limit.default", await render(rt, db, message("说一下"), answer(BODY)),
              [[BODY], [BODY], True])

    settings = {**SETTINGS, "output_length_limit_persona_id": "notice"}
    ctx.persona_manager = SimpleNamespace(
        get_persona_v3_by_id=lambda key: {"prompt": "使用图书馆公告语气。"} if key == "notice" else None
    )
    async with runtime(settings, ctx) as rt:
        exact = BODY[:LIMIT]
        shown, saved, streaming = await render(rt, db, message("短回复"), answer(exact))
        check("limit.boundary", [shown, saved, len(cleaner.calls)], [[exact], [exact], 0])
        check("limit.streaming", streaming, False)

        reply = LLMResponse(role="assistant", completion_text=BODY, reasoning_content="优先介绍开放时间")
        shown, saved, _ = await render(rt, db, message("介绍开放时间"), reply)
        call = cleaner.calls[-1] if cleaner.calls else {}
        prompt = call.get("prompt", "") + call.get("system_prompt", "")
        check("limit.rewrite", [shown, saved, len(cleaner.calls)], [[SHORT], [SHORT], 1])
        check("limit.source", [x in prompt for x in (BODY, "图书馆公告语气", "优先介绍开放时间")],
              [True, True, True])
        check("limit.isolation", [call.get("contexts"), call.get("persist")], [[], False])

        cleaner.calls.clear()
        cleaner.reply = "这份清洗后的说明有两段，保留收尾处的借阅时间和归还地点。"
        text = LLMResponse(role="assistant", result_chain=MessageChain().message(BODY))
        shown, saved, _ = await render(rt, db, message("具体安排"), text)
        check("limit.chain", [shown, saved, len(cleaner.calls)], [[cleaner.reply], [cleaner.reply], 1])

        cleaner.calls.clear()
        event = message("直播中")
        event.set_extra("action_type", "live")
        check("limit.live", [await render(rt, db, event, answer(BODY)), len(cleaner.calls)],
              [[[BODY], [BODY], True], 0])

        image = Image.fromURL("https://example.invalid/cover.png")
        mixed = LLMResponse(role="assistant", result_chain=MessageChain(chain=[Plain(BODY), image]))
        event = message("带封面的介绍")
        runner = await start(rt, event, ProviderRequest(prompt=event.message_str), OfflineProvider(mixed))
        await finish_step(runner)
        rt.end_request_activity(event)
        chain = runner.get_final_llm_resp().result_chain
        parts = [part.text if isinstance(part, Plain) else part.file for part in chain.chain] if chain else []
        check("limit.mixed", [parts, len(cleaner.calls)], [[BODY, "https://example.invalid/cover.png"], 0])

        event = message("取信息")
        failure = "查询服务没有返回可用数据，请稍后再试。" * 3
        runner = await start(rt, event, ProviderRequest(prompt=event.message_str),
                             OfflineProvider(LLMResponse(role="err", completion_text=failure)))
        await finish_step(runner)
        rt.end_request_activity(event)
        response = runner.get_final_llm_resp()
        check("limit.provider_error", [response.role, response.completion_text, len(cleaner.calls)],
              ["err", failure, 0])

        queries = []

        async def lookup(event, key):
            queries.append(key)
            return "查到了"

        tools = ToolSet(tools=[FunctionTool(name="lookup", description="查阅", handler=lookup,
                        parameters={"type": "object", "properties": {"key": {"type": "string"}}})])
        provider = OfflineProvider(tool("lookup", {"key": BODY}, "q1", BODY), answer(SHORT))
        _, history = await play(rt, db, message("查这本书"), provider, FunctionToolExecutor(), tools)
        check("limit.tool", [queries, len(cleaner.calls), [plain(m) for m in history if m["role"] == "assistant"]],
              [[BODY], 0, [BODY, SHORT]])

        cleaner.reply = SHORT
        rt.update_dashboard_switch(SWITCH, True)
        await play(rt, db, message("更新"), OfflineProvider(answer("好")), None, ToolSet())
        received, sent, saved, _ = await notify(rt, db, message("通知"), send_call(BODY))
        check("limit.order", [received, sent, saved, len(cleaner.calls)], [[], [SHORT], [SHORT], 1])
        rt.update_dashboard_switch(SWITCH, False)
        direct, _, _, _ = await notify(rt, db, message("原样发出"), send_call(BODY))
        check("limit.detach", [direct, len(cleaner.calls)],
              [[(message("").unified_msg_origin, [("text", BODY)])], 1])


async def exclusions(db):
    allowed = [message("", group="523").unified_msg_origin, message("", group="").unified_msg_origin]
    for label, values in [("allowlist", allowed), ("legacy", "； ".join(allowed))]:
        cleaner = Cleaner()
        async with runtime({**SETTINGS, "output_length_limit_whitelist_umos": values}, context(cleaner)) as rt:
            observations = [await render(rt, db, message("介绍", group=group), answer(BODY))
                            for group in ("523", "", "524")]
            check("limit." + label, [observations, len(cleaner.calls)],
                  [[[[BODY], [BODY], True], [[BODY], [BODY], True], [[SHORT], [SHORT], False]], 1])


async def fallback(db):
    for label, reply in [
        ("missing", None), ("blank", "  "), ("failure", OSError("服务暂不可用")),
        ("error", LLMResponse(role="err", completion_text="内部错误详情")),
    ]:
        cleaner = Cleaner(reply) if reply is not None else None
        async with runtime(SETTINGS, context(cleaner)) as rt:
            shown, saved, _ = await render(rt, db, message("介绍"), answer(BODY))
            check("limit." + label, [shown, saved, len(cleaner.calls) if cleaner else 0],
                  [[BODY[:LIMIT]], [BODY[:LIMIT]], int(cleaner is not None)])

    class SimpleCleaner:
        async def text_chat(self, prompt, session_id, contexts, system_prompt):
            return answer(SHORT)

    async with runtime(SETTINGS, context(SimpleCleaner())) as rt:
        shown, saved, _ = await render(rt, db, message("介绍"), answer(BODY))
        check("limit.compatible", [shown, saved], [[SHORT], [SHORT]])


async def interruption(action):
    event = message("请压缩介绍")
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    in_provider = action.startswith("main_")
    operation = action.removeprefix("main_")

    class Main(OfflineProvider):
        async def text_chat(self, **kwargs):
            if in_provider:
                entered.set()
                await release.wait()
            return await super().text_chat(**kwargs)

    async def shorten():
        entered.set()
        if action == "same_time":
            event.stop_event()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return answer(SHORT)

    cleaner = Cleaner(shorten)
    async with runtime(SETTINGS, context(cleaner)) as rt:
        req = ProviderRequest(prompt=event.message_str)
        runner = await start(rt, event, req, Main(answer(BODY)))
        if action == "before":
            event.stop_event()
        if action in ("before", "same_time"):
            release.set()
        if operation in ("during", "reorder", "disabled"):
            job = asyncio.create_task(finish_step(runner))
            started = asyncio.create_task(entered.wait())
            try:
                await asyncio.wait({job, started}, return_when=asyncio.FIRST_COMPLETED)
                if action == "during":
                    event.stop_event()
                    await asyncio.wait_for(asyncio.shield(job), 4)
                else:
                    if operation == "reorder":
                        rt.update_dashboard_switch(SWITCH, True)
                    else:
                        rt.update_dashboard_switch("output_length_limit_enabled", False)
                    next_event = message("新请求")
                    await rt.sanitize_request(next_event, ProviderRequest(prompt="新请求"))
                    rt.end_request_activity(next_event)
            finally:
                started.cancel()
                await asyncio.gather(started, return_exceptions=True)
                release.set()
                await job
        else:
            await finish_step(runner)
        rt.end_request_activity(event)
        response = runner.get_final_llm_resp()
        if operation in ("reorder", "disabled"):
            check("limit." + action, [runner.was_aborted(), len(cleaner.calls),
                                     getattr(response, "completion_text", None)],
                  [False, int(not in_provider or operation == "reorder"),
                   SHORT if operation == "reorder" else BODY])
            return
        check("limit.stop_" + action,
              [runner.was_aborted(), len(cleaner.calls), cancelled.is_set(),
               getattr(response, "completion_text", "") in (BODY, SHORT)],
              [True, int(action != "before"), action == "during", False])


async def run():
    async with database() as db:
        await limits(db)
        await exclusions(db)
        await fallback(db)
    for action in ("before", "during", "same_time", "reorder", "disabled",
                   "main_reorder", "main_disabled"):
        await interruption(action)
