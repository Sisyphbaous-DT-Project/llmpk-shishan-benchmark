"""固定配置下，群例外、内置命令和其他插件的真实宿主分发结果。"""

from contextlib import contextmanager
from functools import partial
from types import SimpleNamespace as NS
from unittest.mock import patch

from astrbot.core.message.components import At, AtAll, Plain, Reply
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.process_stage.method.star_request import StarRequestSubStage
from astrbot.core.pipeline.process_stage.stage import ProcessStage
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.filter.event_message_type import (
    EventMessageType,
    EventMessageTypeFilter,
)
from astrbot.core.star.star import StarMetadata, star_map
from astrbot.core.star.star_handler import (
    EventType,
    StarHandlerMetadata,
    star_handlers_registry,
)
from chat import message, runtime
from outcomes import check

CORE = "astrbot.builtin_stars.builtin_commands.main"
MENTION = "astrbot.builtin_stars.astrbot.main"
ADDON = "data.plugins.weather.main"
AT = "disable_group_at_bot_wake"
REPLY = "disable_group_reply_to_bot_wake"
ALLOW = "custom_builtin_commands_enabled"
LIST = "custom_builtin_commands_allowlist"


class Receiver:
    async def process(self, event):
        event.deliveries.append("chat")
        yield None


@contextmanager
def handler_errors(event):
    # AstrBot 会记录并吸收部分插件异常。此时不能把缺少的输出算作成功拦截。
    failures = []
    original = event.trace.record

    def record_event(action, **fields):
        if action == "handler_end" and fields.get("status") == "error":
            failures.append(fields.get("handler"))
        original(action, **fields)

    with patch.object(event.trace, "record", record_event):
        yield
    if failures:
        raise RuntimeError(f"插件处理失败 {failures}")


async def dispatcher(disabled=False):
    config = {
        "wake_prefix": ["/"], "admins_id": ["799"], "disable_builtin_commands": disabled,
        "platform_settings": {"no_permission_reply": False},
        "provider_settings": {"enable": True, "prompt_prefix": "", "identifier": False},
    }
    context = NS(get_config=lambda umo: config)
    ctx = PipelineContext(config, NS(context=context), "offline")
    wake, process = WakingCheckStage(), ProcessStage()
    await wake.initialize(ctx)
    process.ctx = ctx
    process.agent_sub_stage = Receiver()
    process.star_request_sub_stage = StarRequestSubStage()
    await process.star_request_sub_stage.initialize(ctx)

    async def dispatch(event, receive=None):
        event.deliveries = []
        with handler_errors(event):
            await wake.process(event)
            if not event.is_stopped():
                async for _ in process.process(event):
                    if receive and event.get_result() is not None:
                        await receive(event.get_result())
        return event.deliveries

    return dispatch


async def record(name, event, **params):
    event.deliveries.append([name, params])
    event.stop_event()


def register_handlers():
    # 用宿主原有命令的过滤器与权限，替换末端动作，避免触发真实模型切换等操作。
    from astrbot.builtin_stars.builtin_commands import main as builtin

    star_map[builtin.__name__].reserved = True
    star_map[builtin.__name__].name = "builtin_commands"
    for entry in star_handlers_registry.get_handlers_by_module_name(CORE):
        entry.handler = partial(record, entry.handler_name)
        if entry.handler_name == "stats":
            entry.enabled = False
        if entry.handler_name == "new_conv":
            for rule in entry.event_filters:
                if isinstance(rule, CommandFilter):
                    rule.command_name = "fresh"

    async def observe(event):
        event.observed.append([piece.toDict() for piece in event.get_messages()])

    async def greet(event):
        parts = event.get_messages()
        if len(parts) == 1 and isinstance(parts[0], At) and str(parts[0].qq) == "902":
            event.deliveries.append("greet")

    def handler(module, name, callback):
        return StarHandlerMetadata(EventType.AdapterMessageEvent, f"{module}_{name}", name,
                                   module, callback, [EventMessageTypeFilter(EventMessageType.ALL)])

    star_map[ADDON] = StarMetadata(name="weather", author="offline", module_path=ADDON)
    star_map[MENTION] = StarMetadata(name="native", author="offline", module_path=MENTION, reserved=True)
    listener = handler(ADDON, "observe", observe)
    listener.extras_configs["priority"] = 100
    star_handlers_registry.append(listener)
    star_handlers_registry.append(handler(MENTION, "handle_empty_mention", greet))

    async def forecast(self, event):
        await record("forecast", event)

    # 同名处理器属于外部插件，不应被内置指令允许列表接管。
    addon = handler(ADDON, "reset", forecast)
    addon.event_filters = [CommandFilter("forecast", handler_md=addon)]
    addon.handler = partial(forecast, None)
    star_handlers_registry.append(addon)


async def run():
    register_handlers()
    native = await dispatcher()
    disabled = await dispatcher(True)

    async def send(text="看看", *, group="501", sender="701", signal="", dispatch=native):
        chain = []
        if "a" in signal:
            chain.append(At(qq="902"))
        if "r" in signal:
            chain.append(Reply(id="prior", sender_id="902", message_str="引用"))
        if "*" in signal:
            chain.append(AtAll())
        if text:
            chain.append(Plain(text))
        event = message(text, chain, group=group, sender=sender)
        async def unexpected(chain):
            event.deliveries.append("额外响应")
        event.send = unexpected
        event.observed = []
        parts = [piece.toDict() for piece in chain]
        result = await dispatch(event)
        if signal and event.observed != [parts]:
            result.append("普通插件未收到完整消息")
        return result

    async with runtime({}):
        check("commands.default", [await send("/sid"), await send("/sid", dispatch=disabled)],
              [[["sid", {}]], ["chat"]])
        check("at.native", await send("", signal="a"), ["greet", "chat"])

    allowed = {ALLOW: True, LIST: ["sid", "new", "provider", "set", "stats"]}
    async with runtime(allowed):
        for mode, dispatch in (("enabled", native), ("disabled", disabled)):
            check("commands." + mode, [
                await send("/sid", dispatch=dispatch), await send("/stop", dispatch=dispatch),
            ], [[["sid", {}]], ["chat"]])
        check("commands.permission", [
            await send("/provider 2"), await send("/provider 2", sender="799"),
        ], [[], [["provider", {"idx": 2, "idx2": None}]]])
        check("commands.rename", [
            await send("/fresh", sender="799"), await send("/new", sender="799"),
        ], [[["new_conv", {}]], ["chat"]])
        check("commands.unavailable", await send("/stats"), ["chat"])
        check("commands.arguments", await send("/set fruit apple"),
              [["set_variable", {"key": "fruit", "value": "apple"}]])
        check("commands.addon", await send("/forecast", dispatch=disabled), [["forecast", {}]])

    async with runtime({ALLOW: True, LIST: []}):
        check("commands.empty", [await send("/sid"), await send("/forecast")],
              [["chat"], [["forecast", {}]]])
    async with runtime({ALLOW: True, LIST: "/SID; /new"}):
        check("commands.legacy", [await send("/sid"), await send("/fresh", sender="799")],
              [[["sid", {}]], [["new_conv", {}]]])

    scoped = {AT: True, AT + "_group_ids": ["501"], REPLY: True, REPLY + "_group_ids": ["502"]}
    async with runtime({**allowed, **scoped}):
        check("at.scoped", [await send(signal="a"), await send(signal="a", group="502")],
              [[], ["chat"]])
        check("reply.scoped", [await send(signal="r", group="502"), await send(signal="r")],
              [[], ["chat"]])
        check("at.bare", [await send("", signal="a"), await send("", signal="a", group="502")],
              [[], ["greet", "chat"]])
        check("at.all_members", await send(signal="a*"), ["chat"])
        check("reply.mixed", [await send(signal="ar", group="502"), await send(signal="ar")],
              [["chat"], ["chat"]])
        check("commands.group", [await send("sid", signal="a", dispatch=disabled),
                                 await send("sid", signal="r", group="502", dispatch=disabled)],
              [[["sid", {}]], [["sid", {}]]])

    async with runtime({AT: True, REPLY: True, AT + "_all_groups": True, REPLY + "_all_groups": True}):
        check("at.all_groups", [await send(signal="a", group="503"), await send(signal="a", group="")],
              [[], ["chat"]])
        check("reply.all_groups", [await send(signal="r", group="503"), await send(signal="r", group="")],
              [[], ["chat"]])
        check("reply.both", [await send(signal="ar"), await send("/明确唤醒", signal="ar")],
              [[], ["chat"]])
    async with runtime({REPLY: True, REPLY + "_group_ids": " 501， 502 ;503 "}):
        check("reply.legacy", [await send(signal="r", group=g) for g in ("501", "502", "503", "504")],
              [[], [], [], ["chat"]])
    check("commands.unload", [await send("/stop"), await send("/sid", dispatch=disabled),
                              await send(signal="ar")], [[["stop", {}]], ["chat"], ["chat"]])
