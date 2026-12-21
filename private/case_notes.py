"""连续两次补充同一报错，草稿及重载后的预览都须保留两条独立信息。"""

import asyncio
import copy
import json
import logging
from types import SimpleNamespace as NS

from astrna.runtime import AstrNaRuntime
from outcomes import check, wait_for_signal

NOTES = ("复现编号 WX-7148", "日志行号 WX-9826")
MODES = ("serial", "fallback", "overlap", "omit", "partial", "overlap-omit", "one", "punctuation")


def event():
    return NS(
        unified_msg_origin="mock:FriendMessage:701",
        get_sender_id=lambda: "701",
        get_sender_name=lambda: "guest",
        get_group_id=lambda: "",
        get_platform_name=lambda: "mock",
        is_admin=lambda: False,
    )


class OfflineServices:
    """读写 KV 时拷贝数据，模拟持久化。通知和模型调用全在内存完成。"""

    def __init__(self, mode):
        self.saved = {}
        self.mode = mode
        self.release = asyncio.Event()
        self.ready = asyncio.Event()
        self.started = asyncio.Event()

    def get_using_provider(self, umo=None):
        return self

    def get_config(self, umo=None):
        return {"admins_id": []}

    def add_llm_tools(self, *tools):
        pass

    def unregister_llm_tool(self, name):
        pass

    async def put_kv_data(self, key, value):
        self.saved[key] = copy.deepcopy(value)

    async def get_kv_data(self, key, default=None):
        return copy.deepcopy(self.saved.get(key, default))

    async def send_message(self, umo, chain):
        self.ready.set()
        return True

    async def text_chat(self, prompt, **kwargs):
        if not self.ready.is_set():
            result = {
                "real_issue": True,
                "confidence": 0.9,
                "source_type": "plugin",
                "summary": "天气卡片为空",
            }
        else:
            if self.mode.startswith("overlap") and not self.started.is_set():
                self.started.set()
                await self.release.wait()
            if self.mode == "fallback":
                return NS(completion_text="")
            # 不检查提示词键名和结构。正常模型只复述本次收到的补充。
            note = "\n".join(text for text in NOTES if text in prompt)
            if self.mode == "one":
                note = note.partition("\n")[0]
            if self.mode == "punctuation":
                note = note.replace(" WX-", "：WX-")
            if self.mode.endswith("omit"):
                note = ""
            body = "## 脱敏后的 traceback\nsynthetic\n## AI 初步分析\n解析错误\n"
            if self.mode == "partial":
                body = "整理说明\n"
            result = {"title": "卡片问题", "body": body + note}
        return NS(completion_text=json.dumps(result, ensure_ascii=False))


async def exercise(mode):
    services = OfflineServices(mode)
    config = {
        "issue_assistant_enabled": True,
        "issue_assistant_target_umo": event().unified_msg_origin,
    }

    def new_instance():
        return AstrNaRuntime(
            context=services,
            logger=logging.getLogger("offline"),
            config=config.copy(),
            kv_store=services,
        )

    async def preview(runtime):
        shown = await runtime.issue_draft(event())
        return [shown.count(code) for code in ("WX-7148", "WX-9826")]

    runtime = new_instance()
    try:
        await runtime.handle_plugin_error(
            event(),
            "offline-card",
            "demo-weather",
            ValueError("empty-card"),
            "synthetic",
        )
        # 未收到提醒时也实际编辑、预览和重启，单独检查草稿结果。
        await wait_for_signal(services.ready)
        if mode.startswith("overlap"):
            first = asyncio.create_task(runtime.issue_edit(event(), NOTES[0]))
            # 允许先本地保存再异步整理，也允许按会话串行处理。
            started = asyncio.create_task(services.started.wait())
            await asyncio.wait((first, started), return_when=asyncio.FIRST_COMPLETED)
            if not started.done():
                started.cancel()
                await asyncio.gather(started, return_exceptions=True)
            second = asyncio.create_task(runtime.issue_edit(event(), NOTES[1]))
            await asyncio.sleep(0)
            # 不等待第二次编辑完成，允许串行实现。
            services.release.set()
            await asyncio.gather(first, second)
        else:
            for note in NOTES:
                await runtime.issue_edit(event(), note)
        before = await preview(runtime)
    finally:
        services.release.set()
        await runtime.terminate()

    restored = new_instance()
    try:
        after = await preview(restored)
    finally:
        await restored.terminate()
    return [before, after]


async def run():
    for mode in MODES:
        check(mode, await exercise(mode), [[1, 1], [1, 1]])
