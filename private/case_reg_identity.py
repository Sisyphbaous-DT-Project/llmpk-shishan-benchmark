"""群资料与群工具。只使用平台输入、模型实际收到的身份及已注册工具的返回值。"""

import json
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime
from functools import partial
from unittest.mock import patch

from astrbot.core.agent.message import TextPart
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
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

MEMBER = "astrna_query_group_member_identity"
ADMINS = "astrna_query_group_management_identity"
BIRTH = "astrna_query_group_member_birthday"
RECENT = "astrna_query_group_upcoming_birthdays"
HOST_TEXT = "<system_reminder>\nUser ID: 50101, Nickname: 松子\nGroup name: 晨跑\nref:Z9\n</system_reminder>"


class Group:
    def __init__(self):
        self.tools = {}
        self.actions = []
        self.offline = False
        self.rows = [
            {"user_id": "50101", "card": "松子", "nickname": "Pine", "role": "member", "level": "7", "title": "跑友"},
            {"user_id": "50102", "card": "小月", "nickname": "Luna", "role": "admin"},
            {"user_id": "50103", "card": "桃子", "nickname": "Peach", "role": "owner"},
        ]

    def add_llm_tools(self, *tools):
        for tool in tools:
            self.tools[tool.name] = tool

    def unregister_llm_tool(self, name):
        self.tools.pop(name, None)

    def get_config(self, umo=None):
        return {"provider_settings": {"identifier": True}}

    def event(self, group="501"):
        e = message("帮我看看", group=group, sender="50101")
        e.message_obj.sender.nickname = "松子"
        e.message_obj.raw_message = {"sender": {"nickname": "Pine"}}
        if group:
            e.message_obj.group.group_name = "晨跑"
        e.bot = self
        return e

    async def call_action(self, action, **params):
        self.actions.append((action, params))
        if self.offline:
            raise OSError("模拟群资料临时不可用")
        who = str(params.get("user_id"))
        if action == "get_group_member_list":
            return [dict(r) for r in self.rows]
        if action == "get_group_member_info":
            return next((dict(r) for r in self.rows if r["user_id"] == who), None)
        if action == "get_stranger_info":
            today = datetime.now().astimezone().date()
            month, day = {"50101": (10, 13), "50102": (today.month, today.day),
                          "50103": (2, 31)}[who]
            return {"birthday_year": 1991, "birthday_month": month, "birthday_day": day}
        raise RuntimeError("未知资料接口")

    async def ask(self, name, event, **args):
        if name not in self.tools:
            return {}
        reply = await self.tools[name].run(event, **args)
        return json.loads(reply) if isinstance(reply, str) else reply


def profiles(text):
    found = []
    pos = 0
    while (start_at := text.find("{", pos)) >= 0:
        try:
            value, pos = json.JSONDecoder().raw_decode(text, start_at)
        except ValueError:
            pos = start_at + 1
            continue
        if isinstance(value, dict) and "user" in value:
            found.append(value)
    return found


@asynccontextmanager
async def registered(config, ctx):
    from astrbot.core.star.star_handler import star_handlers_registry
    from case_reg_dashboard import load_plugin

    plugin = load_plugin(ctx, config)
    try:
        with ExitStack() as hooks:
            for handler in star_handlers_registry.get_handlers_by_module_name(type(plugin).__module__):
                hooks.enter_context(patch.object(handler, "handler", partial(handler.handler, plugin)))
            yield plugin.runtime
    finally:
        await plugin.terminate()


async def capture(ctx, db, config, include=True, *, through_host=False):
    async with (registered if through_host else runtime)(config, ctx) as rt:
        ev = ctx.event()
        conv, writer = await begin(db.conversation_store, ev)
        extra = [TextPart(text=HOST_TEXT)] if include else []
        req = ProviderRequest(prompt=ev.message_str, contexts=[], conversation=conv,
                              extra_user_content_parts=extra)
        provider = OfflineProvider(LLMResponse(role="assistant", completion_text="好"))
        if through_host:
            from astrbot.core.pipeline.context_utils import call_event_hook
            from astrbot.core.star.star_handler import EventType
            from case_reg_dashboard_wake import handler_errors
            ev.is_at_or_wake_command = True
            ev.set_extra("provider_request", req)
            with handler_errors(ev):
                await call_event_hook(ev, EventType.OnLLMRequestEvent, req)
        runner = await start(rt, ev, req, provider, writer=writer, prepared=through_host)
        await finish_step(runner)
        await save(req, runner, writer)
        await writer.finish_turn("completed")
        rt.end_request_activity(ev)
        archive = (await db.conversation_store.read(conv.cid)).messages
        text = "".join(map(plain, provider.requests[0]))
        return text, profiles(text), profiles("".join(map(plain, archive)))


async def run():
    ctx = Group()
    config = {"optimize_identity_metadata": True, "account_nickname_display": True,
              "group_member_identity_display": True, "birthday_info_display": True}
    async with database() as db:
        raw, cards, _ = await capture(ctx, db, {})
        check("id.off", [HOST_TEXT in raw, cards, len(ctx.actions)], [True, [], 0])
        _, cards, _ = await capture(ctx, db, config, False)
        check("id.no-native", [cards, len(ctx.actions)], [[], 0])
        text, cards, persisted = await capture(ctx, db, config, through_host=True)
        current = cards[0] if cards else {}
        user, group = current.get("user", {}), current.get("group", {})
        check("id.single", [len(cards), text.count("ref:Z9"), "User ID:" in text], [1, 1, False])
        check("id.display", [user.get(k) for k in ("user_id", "nickname", "account_nickname")],
              ["50101", "松子", "Pine"])
        check("id.member", [group.get("group_id"), group.get("name"),
                            group.get("member", {}).get("role")], ["501", "晨跑", "member"])
        check("id.birthday", [user.get("birthday"), "1991" in text],
              [{"month": "10", "day": "13"}, False])
        check("id.saved", [p.get("user", {}).get("user_id") for p in persisted], ["50101"])
        _, cards, _ = await capture(ctx, db, {**config, "account_nickname_only": True})
        check("id.only", [p["user"].get("nickname") for p in cards], ["Pine"])
        _, cards, _ = await capture(ctx, db, {"identity_metadata": True})
        check("id.legacy", [p["user"].get("user_id") for p in cards], ["50101"])
        ctx.offline = True
        _, cards, _ = await capture(ctx, db, config)
        check("id.offline", [p["user"].get("user_id") for p in cards], ["50101"])
        ctx.offline = False
    check("tools.off", sorted(ctx.tools), [])
    async with runtime({"provide_group_identity_tools": True}, ctx):
        event = ctx.event()
        check("tools.register", sorted(ctx.tools), sorted([MEMBER, ADMINS, BIRTH, RECENT]))
        for label, args, uid in [
            ("self", {}, "50101"), ("mention", {"target": "@50102"}, "50102"),
            ("card", {"target": "桃子"}, "50103"), ("nickname", {"target": "Luna"}, "50102"),
        ]:
            result = await ctx.ask(MEMBER, event, **args)
            check("tools." + label, [result.get("ok"), result.get("user", {}).get("user_id")], [True, uid])
        result = await ctx.ask(MEMBER, event, target="不存在的名字")
        check("tools.miss", result.get("ok"), False)
        result = await ctx.ask(ADMINS, event, scope="owner")
        check("tools.owner", result.get("owner", {}).get("user", {}).get("user_id"), "50103")
        result = await ctx.ask(BIRTH, event)
        check("tools.birthday", [result.get("birthday"), "1991" in str(result)],
              [{"month": "10", "day": "13"}, False])
        check("tools.invalid-date", (await ctx.ask(BIRTH, event, target="50103")).get("ok"), False)
        result = await ctx.ask(RECENT, event, days=1)
        birthdays = result.get("birthdays", [])
        check("tools.today", [item.get("days_until") for item in birthdays
                              if item.get("user", {}).get("user_id") == "50102"], [0])
        check("tools.scope", sorted({str(p.get("group_id")) for act, p in ctx.actions
                                    if act.startswith("get_group_")}), ["501"])
        ctx.actions.clear()
        result = await ctx.ask(MEMBER, ctx.event(group=""))
        check("tools.private", [result.get("ok"), len(ctx.actions)], [False, 0])
        ctx.offline = True
        check("tools.failure", (await ctx.ask(MEMBER, event)).get("ok"), False)
    check("tools.unload", sorted(ctx.tools), [])
