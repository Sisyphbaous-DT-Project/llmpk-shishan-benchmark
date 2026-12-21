"""普通群聊记录、模型筛选和发送者并发，经固定宿主的公开调用入口回放。"""

import asyncio
import re
from copy import deepcopy
from types import SimpleNamespace

from astrbot.builtin_stars.astrbot.group_chat_context import GroupChatContext
from astrbot.core.agent.runtime import AgentInput, AgentPermissions
from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.db.conversation import ConversationConflictError
from astrbot.core.provider.entities import ProviderRequest
from case_reg_memory import OLD
from chat import (
    OfflineProvider,
    begin,
    database,
    finish_step,
    message,
    plain,
    runtime,
    save,
    start,
)
from outcomes import check
from tool_turn import answer

RECORDS = [f"TICKET{i:03}" for i in range(23)]
SUMMARY = "相关原文摘录：\n有人在问到站时间。\n简短摘要：\n请关注车次 GX833。\n说明：\n这里只是上下文筛选，不是回复建议。"


async def group_history(db, mode):
    prompts = []

    async def summarize(prompt, **kwargs):
        prompts.append(prompt)
        if mode == "error":
            raise OSError("模拟筛选模型离线")
        return answer("INVALID-442" if mode == "bad" else SUMMARY)

    settings = deepcopy(DEFAULT_CONFIG)
    settings["provider_ltm_settings"]["group_message_max_cnt"] = 50
    context = SimpleNamespace(
        get_config=lambda umo=None: settings,
        get_provider_by_id=lambda name: SimpleNamespace(text_chat=summarize) if name == "filter" else None,
        conversation_manager=ConversationManager(db),
    )
    cfg = {"optimize_group_chat_context": mode != "off", "group_chat_context_compress_provider_id": "filter",
           "optimize_image_history_context": True}
    async with runtime(cfg, context) as rt:
        group = GroupChatContext(None, context)
        for token in RECORDS:
            await group.handle_message(message(token, sender="810"))
        await group.handle_message(message("FOREIGN-329", group="502", sender="810"))
        event = message("哪趟车先到", group="" if mode == "private" else "501")
        await group.handle_message(event)
        conv, writer = await begin(db.conversation_store, event)
        history = [
            {"role": "user", "content": [{"type": "text", "text": "站台 NA713"},
                                           {"type": "image_url", "image_url": {"url": OLD}}]},
            {"role": "assistant", "content": "收到站台图"},
        ]
        await writer.save_history(deepcopy(history))
        req = ProviderRequest(prompt=event.message_str, contexts=history, conversation=conv)
        await group.on_req_llm(event, req)
        provider = OfflineProvider(answer("明天下午"))
        runner = await start(rt, event, req, provider, writer=writer)
        await finish_step(runner)
        await save(req, runner, writer)
        await writer.finish_turn("completed")
        rt.end_request_activity(event)
        received = "\n".join(plain(m) for m in provider.requests[0])
        actual = re.findall(r"TICKET\d{3}", received)
        if mode == "ok":
            prompt = "\n".join(prompts)
            check("group.summary", [len(prompts), "GX833" in received, actual], [1, True, RECORDS[-20:]])
            check("group.isolation", ["FOREIGN-329" in text for text in (prompt, received)], [False, False])
            check("group.image", ["NA713" in prompt, OLD in prompt], [True, False])
            saved = (await db.conversation_store.read(conv.cid)).messages
            check("group.temporary", [plain(m) for m in saved],
                  ["站台 NA713", "收到站台图", event.message_str, "明天下午"])
        elif mode in ("error", "bad"):
            check("group." + mode, [len(prompts), actual, "INVALID-442" in received],
                  [1, RECORDS[-20:], False])
        else:
            check("group." + mode, [len(prompts), actual, "GX833" in received],
                  [0, RECORDS if mode == "off" else [], False])


async def admission(db, enabled):
    # 直接在宿主允许执行回合的边界暂停 A 的首条请求。回调返回 False，无需启动外部模型。
    manager = ConversationManager(db)
    subagents = SimpleNamespace(store=SimpleNamespace(find_native_conversation=lambda *_: None))
    async with runtime({"unlock_group_sender_concurrency": enabled}):
        engine = AstrAgentRuntime(SimpleNamespace(conversation_manager=manager),
                                  agent_configs=None, subagents=subagents)
        active, release = asyncio.Event(), asyncio.Event()
        entered = []
        sessions = {}

        async def queue(label, sender, group="500"):
            event = message(label, group=group, sender=sender)
            umo = event.unified_msg_origin
            if umo not in sessions:
                meta = await db.conversation_store.create(umo=umo, platform_id=event.get_platform_id())
                sessions[umo] = meta.conversation_id
            request = AgentInput(event=event, permissions=AgentPermissions.from_event(event))
            session = await engine.open_session(umo, session_id=sessions[umo], input=request)

            async def gate():
                entered.append(label)
                if label == "A1":
                    active.set()
                    await release.wait()
                return False

            return await session.run_turn(request, admit=gate)

        try:
            first = await queue("A1", "704")
            await asyncio.wait_for(active.wait(), 3)
            follow = await queue("A2", "704")
            peer = await queue("B", "709")
            # 独立群聊的一轮完整执行，给已提交的同群回合进入各自入口的机会。
            other = await queue("outside", "704", group="505")
            await asyncio.wait_for(other.result(), 3)
            early = set(entered)
            if enabled:
                first.request_stop()
            else:
                release.set()
            results = await asyncio.wait_for(
                asyncio.gather(first.result(), follow.result(), peer.result()), 3,
            )
            states = [result.status.value for result in results]
            if enabled:
                check("sender.parallel", ["B" in early, "outside" in early], [True, True])
                check("sender.serial", ["A2" in early, entered.count("A2")], [False, 1])
                check("sender.cancel", states, ["cancelled", "completed", "completed"])
            else:
                check("sender.off", [sorted(early), sorted(entered), states],
                      [["A1", "outside"], ["A1", "A2", "B", "outside"], ["completed"] * 3])
        finally:
            release.set()
            await engine.close()


async def identical_turns(db):
    # 两位成员恰好提了同一句问题。按相同文字去重会吞掉一轮有效问答。
    async with runtime({"unlock_group_sender_concurrency": True}):
        manager = ConversationManager(db)
        store = db.conversation_store
        umo = message("发车了吗").unified_msg_origin
        cid = (await store.create(umo=umo, platform_id="mock")).conversation_id
        writers = [await manager.create_event_writer(cid, unified_msg_origin=umo, link_display=False)
                   for _ in range(2)]
        for writer in writers:
            await writer.start_turn({"kind": "agent"})
        turn = [{"role": "user", "content": "发车了吗"}, {"role": "assistant", "content": "还没有"}]
        try:
            for writer in writers:
                await writer.save_history(deepcopy(turn))
                await writer.finish_turn("completed")
        except ConversationConflictError:
            actual = "并发保存发生版本冲突"
        else:
            actual = [(m["role"], plain(m)) for m in (await store.read(cid)).messages]
        check("sender.identical", actual, [("user", "发车了吗"), ("assistant", "还没有")] * 2)


async def run():
    async with database() as db:
        for mode in ("ok", "error", "bad", "private", "off"):
            await group_history(db, mode)
        for enabled in (True, False):
            await admission(db, enabled)
        await identical_turns(db)
