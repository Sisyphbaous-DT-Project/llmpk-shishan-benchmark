"""用真实宿主对照工具历史、临时会话和消息归属。"""

from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.message import load_messages
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.provider.entities import ProviderRequest
from case_reg_memory import NEW, OLD, model_input, refs, tool_texts
from chat import OfflineProvider, begin, database, finish_step, message, plain, runtime, save, start
from outcomes import check
from tool_turn import answer


TOOL = {"optimize_tool_history_context": True}


def call(*ids):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": key, "type": "function", "function": {"name": "search", "arguments": "{}"}}
        for key in ids
    ]}


def result(key, text):
    return {"role": "tool", "tool_call_id": key, "content": text}


def reply(text):
    return {"role": "assistant", "content": [{"type": "text", "text": text}]}


def compacted(items, expected_ids):
    entries = [m for m in items if m["role"] == "tool"]
    ids = [m.get("tool_call_id") for m in entries]
    return ids == expected_ids and all(plain(m).strip() and "票据-" not in plain(m) for m in entries)


async def batches():
    first, second = result("a", "票据-A"), result("b", "票据-B")
    question = {"role": "user", "content": "帮我看两趟车"}
    async with runtime(TOOL) as rt:
        # 接口恢复时可能先返回一份中间答案，第二个结果还没写进历史。
        partial = [question, call("a", "b"), first, reply("还在等第二个结果")]
        check("partial", tool_texts(await model_input(rt, partial)), ["票据-A"])
        complete = [question, call("a", "b"), second, first, reply("两张都有了")]
        sent = await model_input(rt, complete)
        check("complete", compacted(sent, ["b", "a"]), True)
        # 同一供应商下一轮又从 a 开始编号。
        follow = complete + [{"role": "user", "content": "查下一天"},
                             call("a"), result("a", "票据-C"), reply("明天还有票")]
        sent = await model_input(rt, follow)
        check("reused", compacted(sent, ["b", "a", "a"]), True)
        check("answers", [plain(m) for m in sent if m["role"] == "assistant" and not m.get("tool_calls")],
              ["两张都有了", "明天还有票"])


async def temporary_history():
    class Persona(BaseAgentRunHooks):
        async def on_agent_begin(self, run_context):
            # 模拟另一个插件在请求准备后插入当前人格的临时示例。
            run_context.messages[:0] = load_messages([
                {"role": "user", "_no_save": True, "content": [
                    {"type": "text", "text": "本轮示例"},
                    {"type": "image_url", "image_url": {"url": NEW}},
                ]},
                {"role": "assistant", "_no_save": True, "content": "示例答复"},
            ])

    config = {"optimize_image_history_context": True, "unlock_group_sender_concurrency": True}
    async with database() as db, runtime(config) as rt:
        store = db.conversation_store
        event = message("今天的呢")
        conv, writer = await begin(store, event)
        initial = [{"role": "user", "content": [
            {"type": "text", "text": "旧图"},
            {"type": "image_url", "image_url": {"url": OLD}},
        ]}, reply("昨天的")]
        await writer.save_history(initial)
        req = ProviderRequest(contexts=(await store.read(conv.cid)).messages, conversation=conv,
                              prompt=event.message_str)
        model = OfflineProvider(answer("今天的"))
        runner = await start(rt, event, req, model, writer=writer, hooks=Persona())
        await finish_step(runner)
        await save(req, runner, writer)
        await writer.finish_turn("completed")
        rt.end_request_activity(event)
        sent = model.requests[0]
        sample = [m for m in sent if "本轮示例" in plain(m)]
        check("sample", [len(sample), refs(sample)], [1, [NEW]])
        check("history", [OLD in refs(sent), any("旧图" in plain(m) for m in sent)], [False, True])
        saved = (await store.read(conv.cid)).messages
        check("archive", [refs(saved), [plain(m) for m in saved]],
              [[OLD], ["旧图", "昨天的", "今天的呢", "今天的"]])
        next_turn = await model_input(rt, saved)
        check("later", ["本轮示例" in str(next_turn), "示例答复" in str(next_turn), refs(next_turn)],
              [False, False, []])


async def intermission():
    async with runtime({**TOOL, "optimize_image_history_context": True}) as rt:
        # 从宿主实际模型输入取得旧图片占位，避免固化插件的措辞。
        image = {"role": "assistant", "content": [{"type": "image_url", "image_url": {"url": OLD}}]}
        old = await model_input(rt, [{"role": "user", "content": "看图"}, image])
        marker = next((plain(m) for m in old if m["role"] == "assistant"), "")
        prefix = [{"role": "user", "content": "多久能到"}, call("time"), result("time", "票据-时刻")]
        stopped = reply(ToolLoopAgentRunner.USER_INTERRUPTION_MESSAGE)
        check("stop", tool_texts(await model_input(rt, prefix + [stopped])), ["票据-时刻"])
        marked = await model_input(rt, prefix + [reply(marker)])
        check("placeholder", [bool(marker), tool_texts(marked)], [True, ["票据-时刻"]])
        stopped["content"].append({"type": "text", "text": "已经校正完毕"})
        check("resolved", compacted(await model_input(rt, prefix + [stopped]), ["time"]), True)


async def unavailable_history():
    class ArchivedCall(dict):
        def get(self, name, default=None):
            if name == "id":
                raise OSError("历史工具索引暂不可读")
            return super().get(name, default)

    class RestoreArchive(BaseAgentRunHooks):
        async def on_agent_begin(self, run_context):
            # 扩展插件提供的历史仍能交给宿主序列化，按字段读取时存储层发生异常。
            for m in run_context.messages:
                if m.tool_calls and m.tool_calls[0].id == "late":
                    m.tool_calls = [ArchivedCall(m.tool_calls[0].model_dump())]

    history = [{"role": "user", "content": "周六有票吗"},
               call("early"), result("early", "票据-旧"), reply("查到了"),
               {"role": "user", "content": "周日呢"},
               call("late"), result("late", "票据-新"), reply("查好了")]
    async with runtime(TOOL) as rt:
        event = message("再核对一下")
        req = ProviderRequest(prompt=event.message_str, contexts=history)
        model = OfflineProvider(answer("好的"))
        runner = await start(rt, event, req, model, hooks=RestoreArchive())
        await finish_step(runner)
        rt.end_request_activity(event)
        observed = model.requests[0]
        # 兼容能直接序列化整批数据的实现。不能只省略一半或丢失原有配对。
        intact = [(m.get("tool_call_id"), plain(m)) for m in observed if m["role"] == "tool"] == [
            ("early", "票据-旧"), ("late", "票据-新"),
        ]
        check("atomic", intact or compacted(observed, ["early", "late"]), True)
        check("answers", [plain(m) for m in observed if m["role"] == "assistant" and not m.get("tool_calls")],
              ["查到了", "查好了"])
        check("recovered", compacted(await model_input(rt, history), ["early", "late"]), True)


async def run(case_id):
    if case_id == "062":
        from case_migration_reply import run as repeated_reply
        await repeated_reply()
    elif case_id in {"058", "066"}:
        from case_old_history_media import run as media
        await media(case_id)
    elif case_id in {"053", "092"}:
        from case_old_history_store import run as persistence
        await persistence(case_id)
    else:
        await {"023": batches, "026": temporary_history, "027": intermission,
               "028": unavailable_history}[case_id]()
