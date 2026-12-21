"""筛选期间同文、同人多次补充，以及工具执行中的后续消息。"""

import re
from types import SimpleNamespace

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.provider.entities import ProviderRequest
from chat import OfflineProvider, begin, database, message, plain, runtime, save, start
from group_flow import pipeline
from mcp.types import CallToolResult, TextContent
from outcomes import check
from tool_turn import answer, tool

SUMMARY = "相关原文摘录：\n群里计划出行。\n简短摘要：\n准备订票。\n说明：\n这里只是上下文筛选，不是回复建议。"


async def exercise(db, invalidate):
    label = "reset" if invalidate else "normal"
    prompts, actions = [], []

    async def summarize(prompt, **kwargs):
        prompts.append(prompt)
        # 模拟筛选需要等待。两个人在同群各发了一次相同补充，隔壁群也在聊。
        await scheduler.execute(message("EARLY-71", sender="711"))
        await scheduler.execute(message("AMENDED-73", sender="711"))
        await scheduler.execute(message("FOREIGN-85", group="502"))
        await scheduler.execute(message("EARLY-71", sender="712"))
        return answer(SUMMARY)

    class Executor:
        async def execute(self, tool, run_context, **params):
            actions.append(tool.name)
            await scheduler.execute(message("LATE-64"))
            if invalidate:
                native.clear_session(trigger.unified_msg_origin)
            yield CallToolResult(content=[TextContent(type="text", text="查到车次 T2")])

    ctx, native, scheduler = pipeline(db, SimpleNamespace(text_chat=summarize))
    trigger = message("查一下早班车")
    trigger.is_at_or_wake_command = True
    config = {"optimize_group_chat_context": True, "group_chat_context_compress_provider_id": "brief"}
    main = OfflineProvider(tool("train", {}, "find"), answer("发车了"))
    store = db.conversation_store
    async with runtime(config, ctx) as rt:
        conv, writer = await begin(store, trigger)
        available = ToolSet(tools=[FunctionTool(
            name="train", description="查车次", parameters={"type": "object", "properties": {}},
        )])

        async def dispatch(event):
            if event is not trigger:
                await native.handle_message(event)
                return
            req = ProviderRequest(prompt=event.message_str, session_id=event.unified_msg_origin,
                                  contexts=[], conversation=conv, func_tool=available)
            await native.on_req_llm(event, req)
            runner = await start(rt, event, req, main, executor=Executor(), writer=writer)
            async for _ in runner.step_until_done(6):
                pass
            await save(req, runner, writer)
            await writer.finish_turn("completed")
            rt.end_request_activity(event)

        scheduler.stages = [SimpleNamespace(process=dispatch)]
        await scheduler.execute(message("OLD-30"))
        await scheduler.execute(trigger)
        brief = "".join(prompts)
        check(label + ".initial", [len(prompts), "OLD-30" in brief, "EARLY-71" in brief], [1, True, False])
        payloads = ["\n".join(plain(m) for m in msgs) for msgs in main.requests]
        check(label + ".window", [t.count("EARLY-71") for t in payloads], [2, 0 if invalidate else 2])
        def additions(text):
            return re.findall("EARLY-71|AMENDED-73", text)
        expected = ["EARLY-71", "AMENDED-73", "EARLY-71"]
        check(label + ".same", [additions(t) for t in payloads], [expected, [] if invalidate else expected])
        check(label + ".exclude", ["LATE-64" in str(payloads), "FOREIGN-85" in str(payloads)], [False, False])
        check(label + ".tool", [actions, "查到车次 T2" in str(payloads)], [["train"], True])
        text = "".join(plain(m) for m in (await store.read(conv.cid)).messages)
        check(label + ".stored", [additions(text), "OLD-30" in text, text.count("发车了")], [[], False, 1])


async def run():
    async with database() as db:
        await exercise(db, False)
        await exercise(db, True)
