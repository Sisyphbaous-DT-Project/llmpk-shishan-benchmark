"""在真实群聊摘要入口观察停止、同轮返回和卸载。阻塞只在模拟模型内发生。"""

import asyncio

from astrbot.core.provider.entities import ProviderRequest
from astrna.runtime import AstrNaRuntime
from chat import LOG, database, message
from group_flow import pipeline
from outcomes import check
from tool_turn import answer

CFG = {"optimize_group_chat_context": True, "group_chat_context_compress_provider_id": "brief"}


class Pending:
    def __init__(self):
        self.entered = asyncio.Event()
        self.released = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.finished = asyncio.Event()

    async def text_chat(self, **kwargs):
        self.entered.set()
        try:
            await self.released.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            await self.released.wait()
        finally:
            self.finished.set()
        return answer("相关原文摘录：\n行程。\n简短摘要：\nLATE-75。\n说明：\n只供本轮参考。")


async def exercise(db, mode):
    model = Pending()
    ctx, native, _ = pipeline(db, model)
    rt = AstrNaRuntime(ctx, dict(CFG), LOG)
    task = None
    event = message("什么时候集合")
    request = ProviderRequest(prompt=event.message_str, contexts=[])
    try:
        await native.handle_message(message("PLAN-55", sender="821"))
        if mode == "hard":
            event.stop_event()
        if mode == "aborted":
            event.set_extra("agent_user_aborted", True)
        if mode in ("hard", "aborted"):
            model.released.set()
            await native.on_req_llm(event, request)
            check(mode, [model.entered.is_set(), bool(request.extra_user_content_parts)], [False, False])
            return
        task = asyncio.create_task(native.on_req_llm(event, request))
        ready = asyncio.create_task(model.entered.wait())
        done, _ = await asyncio.wait([task, ready], timeout=3, return_when=asyncio.FIRST_COMPLETED)
        ready.cancel()
        await asyncio.gather(ready, return_exceptions=True)
        if not done or not model.entered.is_set():
            check(mode, "未发起有效的摘要请求", "正常进入摘要阶段")
            return
        if mode == "outer":
            task.cancel()
        elif mode == "unload":
            await rt.terminate()
            rt = None
        else:
            event.set_extra("agent_stop_requested", True)
            if mode == "simultaneous":
                model.released.set()
        # 模型暂不结束。用户应能停止，不必等模型退出。
        ended, _ = await asyncio.wait([task], timeout=2)
        released_early = bool(ended)
        model.released.set()
        if mode == "outer":
            try:
                await task
            except asyncio.CancelledError:
                pass
        else:
            await task
        await asyncio.wait_for(model.finished.wait(), 2)
        check(mode, [released_early, task.cancelled(), not request.extra_user_content_parts,
                     model.cancelled.is_set() or mode == "simultaneous"],
              [True, mode == "outer", True, True])
    finally:
        model.released.set()
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if rt:
            await rt.terminate()


async def run():
    async with database() as db:
        for mode in ("hard", "aborted", "stopped", "simultaneous", "outer", "unload"):
            await exercise(db, mode)
