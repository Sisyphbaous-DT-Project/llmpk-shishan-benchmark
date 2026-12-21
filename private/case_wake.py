"""控制台保存后，下一条群消息是否实际到达模型入口。"""

import logging
from types import SimpleNamespace as NS

from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.config.snapshot import AstrBotConfigSnapshot
from astrbot.core.message.components import At, Plain, Reply
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.process_stage.stage import ProcessStage
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.provider.entities import ProviderRequest
from astrna.modules.dashboard_catalog import apply_switch
from astrna.runtime import AstrNaRuntime
from chat import message
from outcomes import check


class Saved(dict):
    error = False

    async def save_config_async(self):
        if self.error:
            self.error = False
            raise OSError("simulated")
        return True


def make_event(group="501", kind="at", text="看看"):
    parts = (
        ([At(qq="902")] if "at" in kind else [])
        + ([Reply(id="m", sender_id="902")] if "reply" in kind else [])
        + [Plain(text)]
    )
    return message(text, parts, group=group)


class RequestSink:
    def __init__(self, runtime):
        self.runtime = runtime
        self.count = 0
        self.errors = []

    async def process(self, event):
        request = ProviderRequest(prompt=event.message_str, session_id=event.session_id)
        try:
            await self.runtime.sanitize_request(event, request)
        except Exception as exc:
            self.errors.append(exc)
            raise
        finally:
            self.runtime.end_request_activity(event)
        self.count += 1
        yield None


async def make_probe(runtime):
    base = {
        "wake_prefix": ["/"],
        "platform_settings": {},
        "provider_settings": {"enable": True},
        "admins_id": [],
    }
    overrides = {"mock:GroupMessage:501": {"wake_prefix": ["!"]}}
    acm = AstrBotConfigManager.__new__(AstrBotConfigManager)

    def snapshot(umo):
        options = overrides.get(umo, {})
        return AstrBotConfigSnapshot(base, options), frozenset(options)

    acm._create_message_config = snapshot
    context = NS(astrbot_config_mgr=acm, get_config=acm.get_conf)
    ctx = PipelineContext(base, NS(context=context), "test")
    pipeline = PipelineScheduler(ctx)
    wake = WakingCheckStage()
    await wake.initialize(ctx)
    proc = ProcessStage()
    proc.ctx = ctx
    sink = RequestSink(runtime)
    proc.agent_sub_stage = sink
    pipeline.stages = [wake, proc]

    async def probe(group="501", kind="at", text="看看"):
        ev = make_event(group, kind, text)
        parts = [m.toDict() for m in ev.get_messages()]
        before = sink.count
        await pipeline.execute(ev)
        if sink.errors:
            raise sink.errors[0]
        intact = [m.toDict() for m in ev.get_messages()] == parts
        return sink.count - before if intact else "原消息被改动"

    return probe


async def exercise(mode):
    key = (
        "disable_group_at_bot_wake"
        if mode == "at"
        else "disable_group_reply_to_bot_wake"
    )
    cfg = Saved({key + "_group_ids": ["501"]})
    runtime = AstrNaRuntime(
        context=None, logger=logging.getLogger("offline"), config=cfg
    )
    try:
        probe = await make_probe(runtime)

        async def pairs():
            return [await probe(kind=mode), await probe(kind=mode)]

        observed = {"start": await pairs()}
        await apply_switch(cfg, runtime, key, True)
        observed["suppress"] = await pairs()
        cfg.error = True
        try:
            await apply_switch(cfg, runtime, key, False)
        except OSError:
            observed["failed-save"] = True
        else:
            observed["failed-save"] = False
        observed["rollback"] = await pairs()
        await apply_switch(cfg, runtime, key, False)
        observed["resume"] = await pairs()
        observed["other-group"] = await probe("502", mode)
        observed["after-elsewhere"] = await pairs()
        await apply_switch(cfg, runtime, key, True)
        observed["coexist"] = [
            await probe(kind="atreply"),
            await probe(kind=mode, text="!查一下"),
            await probe("", mode),
            await probe("502", mode),
        ]
        return observed
    finally:
        await runtime.terminate()


async def run():
    expected = {
        "start": [1, 1],
        "suppress": [0, 0],
        "failed-save": True,
        "rollback": [0, 0],
        "resume": [1, 1],
        "other-group": 1,
        "after-elsewhere": [1, 1],
        "coexist": [1, 1, 1, 1],
    }
    for mode in ("at", "reply"):
        observed = await exercise(mode)
        for phase, target in expected.items():
            check(f"{mode}.{phase}", observed[phase], target)
