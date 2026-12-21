"""控制台主开关与宿主持久化竞争。检查页面报告、刷新结果和实际落盘值。"""

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import astrbot.core
from astrbot.core.config import AstrBotConfig
from case_reg_dashboard import Bridge, features, load_plugin
from outcomes import check

KEY = "unlock_group_sender_concurrency"


@asynccontextmanager
async def panel(name):
    path = Path.cwd() / f"panel-{name}.json"
    api = Bridge()
    config = AstrBotConfig(config_path=str(path), default_config={KEY: False})
    plugin = load_plugin(api, config)

    async def state():
        row = features(await api.read())[KEY]
        disk = json.loads(path.read_text("utf-8-sig"))
        return [row["enabled"], row["capability"]["effective"], disk[KEY]]

    try:
        yield api, config, plugin, state
    finally:
        await plugin.terminate()


async def rejected():
    async with panel("reject") as (api, config, plugin, state):
        # 对外的运行时变更入口在应用过程中报错，拒绝的配置不能短暂写进配置文件。
        update = plugin.runtime.update_dashboard_switch
        persisted = []
        commit = config._write_config_snapshot

        def reject(key, value):
            update(key, value)
            if value:
                raise RuntimeError("模拟运行时无法完成启用")

        def observe(self, snapshot, revision, indent):
            ok = commit(snapshot, revision, indent)
            if ok:
                persisted.append(snapshot[KEY])
            return ok

        with (patch.object(plugin.runtime, "update_dashboard_switch", reject),
              patch.object(type(config), "_write_config_snapshot", observe)):
            status, _ = await api.request("switch", key=KEY, value=True)
        before_retry = await state()
        retried, _ = await api.request("switch", key=KEY, value=True)
        check("master.reject", [status >= 400, True in persisted, before_retry, retried, await state()],
              [True, False, [False, False, False], 200, [True, True, True]])


async def save_failure(permanent):
    async with panel(f"error-{permanent}") as (api, config, _, state):
        commit = config._write_config_snapshot
        lost_ack = False

        def unavailable(self, snapshot, revision, indent):
            nonlocal lost_ack
            if lost_ack and permanent:
                raise OSError("模拟设备不可写")
            ok = commit(snapshot, revision, indent)
            if not lost_ack:
                # 先让宿主提交成功，再模拟确认丢失。只回退内存会留下不一致的存档。
                lost_ack = True
                raise OSError("模拟保存确认丢失")
            return ok

        with patch.object(type(config), "_write_config_snapshot", unavailable):
            status, body = await api.request("switch", key=KEY, value=True)
        if not lost_ack:
            raise RuntimeError("未抵达指定的宿主写入边界")
        return status, body.get("message") or body.get("detail"), await state()


async def disconnected():
    async with panel("disconnect") as (api, config, _, state):
        save = config.save_config_async
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def delayed(self, *args, **kwargs):
            started.set()
            try:
                await release.wait()
                return await save(*args, **kwargs)
            finally:
                finished.set()

        with patch.object(type(config), "save_config_async", delayed):
            pending = asyncio.create_task(api.request("switch", key=KEY, value=True))
            try:
                await asyncio.wait_for(started.wait(), 3)
                pending.cancel()
            finally:
                release.set()
                try:
                    await pending
                except asyncio.CancelledError:
                    pass
            await asyncio.wait_for(finished.wait(), 3)
        check("master.disconnect", await state(), [True, True, True])


async def superseded():
    async with panel("newer") as (api, config, _, state):
        # 宿主分配完快照版本后，从原配置页先写入新选择。由真实宿主裁决哪个版本落盘。
        commit = config._write_config_snapshot
        competing = True

        def interleave(self, snapshot, revision, indent):
            nonlocal competing
            if competing:
                competing = False
                self.save_config({KEY: False})
            return commit(snapshot, revision, indent)

        with patch.object(type(config), "_write_config_snapshot", interleave):
            status, body = await api.request("switch", key=KEY, value=True)
        canonical = status == 200 and body.get("value") is False and body.get("superseded", True) is True
        conflict = status == 409 and bool(body.get("message") or body.get("detail"))
        check("master.newer", [canonical or conflict, await state()], [True, [False, False, False]])


async def run():
    prefs = SimpleNamespace(range_get_async=AsyncMock(return_value=[]), get_async=AsyncMock(return_value=None),
                            global_get=AsyncMock(return_value=None))
    with patch.object(astrbot.core, "sp", prefs):
        await rejected()
        ordinary_status, ordinary_message, restored = await save_failure(False)
        status, message, (enabled, effective, disk) = await save_failure(True)
        # 若用其他方式恢复了落盘值，允许与普通失败使用相同提示。
        distinct = disk is False or (status, message) != (ordinary_status, ordinary_message)
        check("master.compensation", [
            ordinary_status >= 400, restored, status >= 400, bool(message), distinct, enabled, effective,
        ], [True, [False, False, False], True, True, True, False, False])
        await disconnected()
        await superseded()
