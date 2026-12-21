"""只观察清理器调用、保护期与调度结果。时钟与存储均为内存替身。"""

import asyncio
import sys
from datetime import UTC, datetime
from unittest.mock import Mock, patch

from astrna.modules.auto_cache_cleanup import AutoCacheCleanupModule
from astrna.modules.dashboard_catalog import apply_switch
from astrna.runtime import AstrNaRuntime
from chat import message, runtime
from outcomes import check

KEY = "auto_cleanup_astrbot_cache"


class Clock:
    def __init__(self):
        self.now = 0
        self.started = []
        self.cancelled = []
        self.targets = []
        self.failed = False

    def cleanup(self, target):
        self.targets.append(target)
        if self.failed:
            raise OSError("模拟文件锁定")
        return {"removed_bytes": 9, "deleted_files": 1, "failed_files": 0}

    async def sleep(self, seconds):
        self.started.append(seconds)
        try:
            await asyncio.Future()
        finally:
            self.cancelled.append(seconds)

    def build(self, logger=None, **kwargs):
        return AutoCacheCleanupModule(
            logger=logger or Mock(), cleaner_factory=lambda: self, sleep=self.sleep,
            monotonic=lambda: self.now, now_factory=lambda: datetime(2026, 11, 10, 23, 50, tzinfo=UTC),
        )


class Config(dict):
    async def save_config_async(self):
        return True


async def calls(obj, clock):
    before = len(clock.targets)
    await obj.try_cleanup_now()
    return clock.targets[before:]


async def run():
    c = Clock()
    logger = Mock()
    job = c.build(logger)
    c.now = 601
    check("default", await calls(job, c), [])
    c.now = 0
    job = c.build(logger)
    job.configure(enabled=True)
    try:
        check("startup", await calls(job, c), [])
        c.now += 601
        check("scope", await calls(job, c), ["cache"])
        job.begin_activity()
        c.now += 700
        check("active", await calls(job, c), [])
        c.now += 21600
        check("stale-agent", await calls(job, c), ["cache"])
        job.end_activity()
        job.end_activity()
        c.now += 200
        check("recent", await calls(job, c), [])
        c.now += 401
        check("balanced", await calls(job, c), ["cache"])
        job.begin_request_activity()
        c.now += 601
        check("stale-request", await calls(job, c), ["cache"])
        job.begin_send_activity()
        c.now += 601
        protected = await calls(job, c)
        c.now += 1300
        check("send", [protected, await calls(job, c)], [[], ["cache"]])
        c.failed = True
        logger.reset_mock()
        result = await job.try_cleanup_now()
        c.failed = False
        check("failure", [result.get("status"), logger.warning.called, await calls(job, c)],
              ["failed", True, ["cache"]])
        job.start()
        job.start()
        await asyncio.sleep(0)
    finally:
        job.terminate()
        await asyncio.sleep(0)
    check("schedule", [c.started, c.cancelled], [[600], [600]])

    c = Clock()
    config = Config({KEY: False})
    # 允许 runtime.py 成为仅以别名转出的入口，在构造器实际所在模块接入测试时钟。
    owner = sys.modules[AstrNaRuntime.__init__.__module__]
    with patch.object(owner, "AutoCacheCleanupModule", c.build):
        async with runtime(config) as rt:
            await apply_switch(config, rt, KEY, True)
            await rt.on_astrbot_loaded()
            await asyncio.sleep(0)
            rt.begin_activity()
            c.now += 620
            blocked = await calls(rt.auto_cache_cleanup, c)
            rt.end_activity()
            c.now += 620
            check("hooks", [blocked, await calls(rt.auto_cache_cleanup, c)], [[], ["cache"]])
            first, second = message("一"), message("二")
            rt.begin_request_activity(first)
            rt.begin_request_activity(first)
            rt.begin_request_activity(second)
            rt.end_request_activity(first)
            rt.end_request_activity(first)
            # 请求保护已到期时仍有发送活动，不能因其中一项结束而提前清理。
            rt.begin_send_activity()
            c.now += 601
            protected = await calls(rt.auto_cache_cleanup, c)
            rt.end_request_activity(second)
            rt.end_send_activity()
            c.now += 601
            check("overlap", [protected, await calls(rt.auto_cache_cleanup, c)], [[], ["cache"]])
            await apply_switch(config, rt, KEY, False)
            await rt.on_astrbot_loaded()
            await asyncio.sleep(0)
            check("toggle", [len(c.started), len(c.cancelled), await calls(rt.auto_cache_cleanup, c)],
                  [1, 1, []])

    # 模拟平台重发同一事件以及新旧两个实例短暂交叠，观察清理实际发生的时间。
    c = Clock()
    with patch.object(owner, "AutoCacheCleanupModule", c.build):
        async with runtime({KEY: True}) as first, runtime({KEY: True}) as second:
            active = message("生成行程")
            first.begin_request_activity(active)
            first.begin_request_activity(active)
            second.begin_request_activity(active)
            c.now = 600
            first.end_request_activity(active)
            second.end_request_activity(message("另一条消息"))
            c.now = 601
            initial = [await calls(r.auto_cache_cleanup, c) for r in (first, second)]
            second.end_request_activity(active)
            c.now = 1199
            first.end_request_activity(active)
            c.now = 1200
            later = [await calls(r.auto_cache_cleanup, c) for r in (first, second)]
            check("scoped", [initial[0], later[0]], [[], ["cache"]])
            check("instances", [initial[1], later[1]], [["cache"], []])
