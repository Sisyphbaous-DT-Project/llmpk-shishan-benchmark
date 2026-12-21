"""由宿主实际分发消息，观察旧请求晚归、热重载和其他插件共存时的行为。"""

import asyncio
from functools import wraps
from unittest.mock import patch

from astrbot.core.message.components import At, Plain
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.provider.entities import ProviderRequest
from astrna.runtime import AstrNaRuntime
from case_notes import OfflineServices
from case_reg_dashboard_wake import ALLOW, AT, LIST, dispatcher, register_handlers
from case_reg_memory_media import request_event
from chat import LOG, message, runtime
from outcomes import check, wait_for_signal

OLD = {ALLOW: True, LIST: ["sid"], AT: True, AT + "_group_ids": ["501"]}
NEW = {ALLOW: True, LIST: ["stop"], AT: True, AT + "_group_ids": ["502"]}
HOST = [[["sid", {}]], [["stop", {}]], ["chat"], ["chat"]]
ORIGINAL = [[["sid", {}]], ["chat"], [], ["chat"]]
REPLACED = [["chat"], [["stop", {}]], ["chat"], []]


async def deliver(dispatch, text, group="501", at=False):
    chain = [At(qq="902"), Plain(text)] if at else None
    event = message(text, chain, group=group)
    event.observed = []
    return await dispatch(event)


async def observe(dispatch):
    return [await deliver(dispatch, "/sid"), await deliver(dispatch, "/stop"),
            await deliver(dispatch, "在吗", at=True), await deliver(dispatch, "在吗", "502", True)]


class Services(OfflineServices):
    """在网络和存储边界暂停，测试不替换任何插件方法。"""

    def __init__(self):
        super().__init__("serial")
        self.cancelled = asyncio.Event()

    async def call_action(self, name, **params):
        self.started.set()
        await self.release.wait()
        return {"message": []}

    async def get_kv_data(self, key, default=None):
        self.started.set()
        await self.release.wait()
        return default

    async def text_chat(self, **kwargs):
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            await self.release.wait()
            raise
        return await super().text_chat(**kwargs)


def configured(api, *, quote=False):
    return AstrNaRuntime(api, {**OLD,
        "optimize_quoted_image_input": quote,
        "issue_assistant_enabled": not quote,
        "issue_assistant_devkit_enabled": not quote,
        "issue_assistant_target_umo": "mock:FriendMessage:701",
    }, LOG, kv_store=api)


async def pending(dispatch, mode):
    api = Services()
    quote = mode != "issue"
    old = configured(api, quote=quote)
    event = request_event(None, embedded=False) if quote else message("分析报错", group="")
    event.bot = api
    task = asyncio.create_task(old.sanitize_request(event, ProviderRequest(prompt=event.message_str)))
    try:
        started = await wait_for_signal(api.started, until=task)
        before = await observe(dispatch)
        await old.terminate()
        if mode == "reload":
            async with runtime(NEW):
                middle = await observe(dispatch)
                api.release.set()
                await asyncio.gather(task, return_exceptions=True)
                check(mode, [started, before, middle, await observe(dispatch)], [True, ORIGINAL, REPLACED, REPLACED])
        else:
            api.release.set()
            await asyncio.gather(task, return_exceptions=True)
            check(mode, [started, before, await observe(dispatch)], [True, ORIGINAL, HOST])
    finally:
        api.release.set()
        await asyncio.gather(task, return_exceptions=True)
        await old.terminate()
        if not task.cancelled():
            task.result()


async def draining(dispatch):
    api = Services()
    old = configured(api)
    closing = None
    try:
        await old.handle_plugin_error(message("查天气"), "offline-card", "weather",
                                      ValueError("empty report"), "synthetic")
        started = await wait_for_signal(api.started)
        closing = asyncio.create_task(old.terminate())
        # 等待模型收到取消请求，或宿主已经完成卸载。允许在后台回收未退出的模型。
        cancelled = asyncio.create_task(api.cancelled.wait())
        await asyncio.wait([closing, cancelled], timeout=3, return_when=asyncio.FIRST_COMPLETED)
        cancelled.cancel()
        await asyncio.gather(cancelled, return_exceptions=True)
        while_waiting = await observe(dispatch)
        api.release.set()
        await closing
        check("draining", [started, while_waiting, await observe(dispatch), api.ready.is_set()],
              [True, HOST, HOST, False])
    finally:
        api.release.set()
        if closing:
            await closing
        else:
            await old.terminate()


async def coexist(dispatch, disabled):
    calls = []
    saved_process = WakingCheckStage.process
    try:
        async with runtime(OLD):
            handle = WakingCheckStage.process

            @wraps(handle)
            async def recorder(stage, event):
                calls.append(event.message_str)
                return await handle(stage, event)

            WakingCheckStage.process = recorder
            first = await observe(dispatch)
        after = await observe(dispatch)
        async with runtime(NEW):
            next_group = await observe(dispatch)
        check("foreign", [first, after, next_group, calls],
              [ORIGINAL, HOST, REPLACED, ["/sid", "/stop", "在吗", "在吗"] * 3])
    finally:
        WakingCheckStage.process = saved_process

    @wraps(saved_process)
    async def yield_once(stage, event):
        await asyncio.sleep(0)
        return await saved_process(stage, event)

    with patch.object(WakingCheckStage, "process", yield_once):
        # 同一个宿主默认禁用全部指令。两个请求交错，启用的和禁用的指令各执行两次。
        async with runtime(OLD):
            concurrent = await asyncio.gather(*(deliver(disabled, name, group) for group in ["501", "502"]
                                                for name in ["/sid", "/stop"]))
    check("parallel", [concurrent, await deliver(disabled, "/sid")],
          [[[["sid", {}]], ["chat"], [["sid", {}]], ["chat"]], ["chat"]])


async def run():
    register_handlers()
    native = await dispatcher()
    for kind in ("quote", "issue", "reload"):
        await pending(native, kind)
    await draining(native)
    await coexist(native, await dispatcher(True))
