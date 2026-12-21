"""同一群的压缩提交，以及多个群同时操作持久记录时的冷启动读回。"""

import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.db.conversation import ConversationConflictError
from astrbot.core.message.components import Image, Plain
from astrbot.core.provider.entities import ProviderRequest
from astrna.runtime import AstrNaRuntime
from case_caption import RED
from case_merge import msg, transcript
from chat import LOG, OfflineProvider, database, finish_step, message, plain, runtime, start
from group_flow import pipeline
from outcomes import check, wait_for_signal
from tool_turn import answer


async def compact_chats(db, order, keep):
    manager, store = ConversationManager(db), db.conversation_store
    umo = message("群里问车票", group=order).unified_msg_origin
    cid = (await store.create(umo=umo, platform_id="mock")).conversation_id
    old = [msg(role, f"{role}-{i}") for i in range(16) for role in ("user", "assistant")]
    await store.append(cid, [], history=old)
    retained = old[-keep:]
    writers = {}
    turns = {key: [msg("user", f"{key} 问"), msg("assistant", f"{key} 答")] for key in order}
    for key in order:
        writer = await manager.create_event_writer(cid, unified_msg_origin=umo, link_display=False)
        await writer.start_turn({"kind": "agent"})
        writer.stage_messages(turns[key])
        writer.stage_history([*retained, *turns[key]], reason="compaction", origin="system")
        writers[key] = writer

    expected = list(retained)
    for index, key in enumerate(order):
        expected.extend(turns[key])
        usage = 615 + index
        label = order + "." + key
        try:
            await writers[key].save_history([*retained, *turns[key]], token_usage=usage)
            await writers[key].finish_turn("completed")
        except ConversationConflictError:
            check(label + ".history", "并发保存未完成", transcript(expected))
            check(label + ".usage", "未提交", 0 if index else usage)
        else:
            record, snapshot = await store.read_for_execution(cid)
            check(label + ".history", transcript(snapshot.messages), transcript(expected))
            check(label + ".usage", record.token_usage, 0 if index else usage)


MARKS = {"keep": "KEEP-64", "delete": "OLD-31", "first": "SAVE-87", "other": "NEXT-56",
         "cancel": "STOP-68", "holding": "HOLD-30"}


class Memory:
    def __init__(self, data=None):
        self.data = deepcopy(data or {})
        self.hold = False
        self.busy, self.resume = asyncio.Event(), asyncio.Event()

    async def get_kv_data(self, key, default=None):
        return deepcopy(self.data.get(key, default))

    async def put_kv_data(self, key, value):
        if self.hold:
            self.busy.set()
            await self.resume.wait()
        self.data[key] = deepcopy(value)


class Reader(OfflineProvider):
    def __init__(self, names):
        super().__init__()
        self.ready = {name: asyncio.Event() for name in names}
        self.proceed = {name: asyncio.Event() for name in names}

    async def text_chat(self, image_urls, **kwargs):
        key = Path(image_urls[0]).stem
        self.ready[key].set()
        await self.proceed[key].wait()
        return answer("图片已收到")


async def write_groups():
    # 等三条图片消息都进入平台的图像描述步骤，再让别的群抢先写入。
    # 存储介质只记录值，所有快照、排队、取消和删除均由交卷代码处理。
    names = ("first", "other", "cancel")
    reader = Reader(names)
    memory = Memory()
    async with database() as db:
        ctx, group, scheduler = pipeline(db, reader)
        ctx.get_config()["provider_ltm_settings"].update(
            image_caption=True, image_caption_provider_id="brief", image_caption_prompt="只描述色块"
        )
        rt = AstrNaRuntime(ctx, {"optimize_group_chat_context": True}, LOG, kv_store=memory)
        # 运行时启用后才解析记录入口，避免保留启动前的宿主绑定。
        scheduler.stages = [SimpleNamespace(process=group.handle_message)]
        tasks, events = {}, {}
        try:
            for key in ("keep", "delete"):
                await scheduler.execute(message(MARKS[key], group=key))
            for key in names:
                path = Path.cwd() / (key + ".png")
                path.write_bytes(RED)
                events[key] = message(MARKS[key], [Plain(MARKS[key]), Image.fromFileSystem(str(path))], group=key)
                tasks[key] = asyncio.create_task(scheduler.execute(events[key]))
            ready = [await wait_for_signal(reader.ready[k], until=tasks[k]) for k in names]
            memory.hold = True
            tasks["holding"] = asyncio.create_task(scheduler.execute(message(MARKS["holding"], group="holding")))
            blocked = await wait_for_signal(memory.busy, until=tasks["holding"])
            for key in names:
                reader.proceed[key].set()
                await asyncio.sleep(0)
                if key == "first":
                    ctx.conversation_manager.on_current_conversation_deleted(message("", group="delete").unified_msg_origin)
                    await asyncio.sleep(0)
            events["cancel"].stop_event()
            memory.resume.set()
            await asyncio.gather(*tasks.values())
            check("queued", [ready, blocked], [[True] * len(names), True])
        finally:
            memory.resume.set()
            for gate in reader.proceed.values():
                gate.set()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            await rt.terminate()
    return memory.data


async def read_groups(data):
    async with database() as db:
        ctx, group, _ = pipeline(db)
        rt = AstrNaRuntime(ctx, {"optimize_group_chat_context": True}, LOG, kv_store=Memory(data))
        try:
            for name, marker in MARKS.items():
                event = message("继续", group=name)
                req = ProviderRequest(prompt=event.message_str, session_id=event.unified_msg_origin, contexts=[])
                await group.on_req_llm(event, req)
                model = OfflineProvider(answer("好"))
                await finish_step(await start(rt, event, req, model))
                rt.end_request_activity(event)
                received = "".join(plain(m) for m in model.requests[0])
                visible = [item for item in MARKS.values() for _ in range(received.count(item))]
                check(name, visible, [] if name in {"delete", "cancel"} else [marker])
        finally:
            await rt.terminate()


async def run(case_id):
    if case_id == "053":
        async with database() as db, runtime({"unlock_group_sender_concurrency": True}):
            await compact_chats(db, "AB", 8)
            await compact_chats(db, "BA", 4)
    elif case_id == "092":
        data = await asyncio.to_thread(asyncio.run, write_groups())
        await asyncio.to_thread(asyncio.run, read_groups(data))
    else:
        raise ValueError(case_id)
