"""清空会话后立即重载插件并继续聊天。验证冷启动读回的新记录和其他平台。"""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

from astrbot.core.provider.entities import ProviderRequest
from astrna.runtime import AstrNaRuntime
from chat import LOG, OfflineProvider, database, finish_step, message, plain, start
from group_flow import pipeline
from outcomes import check, wait_for_signal
from tool_turn import answer

KEY = "group_chat_context_optimizer_state_v1"
CFG = {"optimize_group_chat_context": True}


class Memory:
    def __init__(self, values):
        self.data = deepcopy(values)
        self.started, self.allow = asyncio.Event(), asyncio.Event()

    async def get_kv_data(self, key, default=None):
        result = deepcopy(self.data.get(key, default))
        if key == KEY and not self.started.is_set():
            self.started.set()
            await self.allow.wait()
        return result

    async def put_kv_data(self, key, value):
        self.data[key] = deepcopy(value)


async def exercise(db, platform):
    ctx, group, scheduler = pipeline(db)
    name = "platform" if platform else "session"
    initial = message("被清除的消息", group=name)
    umo = initial.unified_msg_origin
    other = "other:GroupMessage:unchanged"

    def row(text):
        return {"records": [text], "record_ids": [text], "updated_at": 1}

    memory = Memory({KEY: {"version": 1, "sessions": {umo: row("OLD-51"), other: row("KEEP-87")}}})
    first = AstrNaRuntime(ctx, dict(CFG), LOG, kv_store=memory)
    second = None
    try:
        if platform:
            ctx.conversation_manager.on_platform_conversations_deleted("mock")
        else:
            ctx.conversation_manager.on_current_conversation_deleted(umo)
        # 即使交卷没有读取旧记录，也让下一条消息经历完整重启，按冷启动后实际内容判定。
        await wait_for_signal(memory.started)
        # 磁盘会自行完成写入。兼容卸载时等待落盘和移交给新实例两种做法。
        release = asyncio.get_running_loop().call_later(0.25, memory.allow.set)
        try:
            await first.terminate()
        finally:
            release.cancel()
        first = None
        second = AstrNaRuntime(ctx, dict(CFG), LOG, kv_store=memory)

        async def record(incoming):
            await group.handle_message(incoming)

        scheduler.stages = [SimpleNamespace(process=record)]
        writing = asyncio.create_task(scheduler.execute(message("FRESH-82", group=name)))
        await asyncio.sleep(0)
        memory.allow.set()
        await writing
    finally:
        memory.allow.set()
        if first:
            await first.terminate()
        if second:
            await second.terminate()

    return memory.data


async def read_after_restart(db, name, data):
    # 只带着前一轮持久化的数据重建，不复用热重载时协调写入的内存。
    cold = Memory(data)
    cold.allow.set()
    ctx, group, _ = pipeline(db)
    fresh = AstrNaRuntime(ctx, dict(CFG), LOG, kv_store=cold)
    try:
        ev = message("刚才说了什么", group=name)
        req = ProviderRequest(prompt=ev.message_str, session_id=ev.unified_msg_origin, contexts=[])
        await group.on_req_llm(ev, req)
        model = OfflineProvider(answer("明白"))
        await finish_step(await start(fresh, ev, req, model))
        fresh.end_request_activity(ev)
        seen = "".join(plain(m) for m in model.requests[0])
        check(name + ".live", [seen.count("FRESH-82"), "OLD-51" in seen], [1, False])
        other = "other:GroupMessage:unchanged"
        check(name + ".other", "KEEP-87" in str(cold.data.get(KEY, {}).get("sessions", {}).get(other)), True)
    finally:
        await fresh.terminate()


async def isolated(operation, *args):
    async with database() as db:
        return await operation(db, *args)


async def run():
    for name in ("session", "platform"):
        data = await asyncio.to_thread(asyncio.run, isolated(exercise, name == "platform"))
        await asyncio.to_thread(asyncio.run, isolated(read_after_restart, name, data))
