"""群聊身份通过模型请求和注册的群工具观察，不读插件的缓存结构。"""

import sys
import time
from contextlib import ExitStack
from datetime import date, datetime
from unittest.mock import patch

from astrbot.core.agent.message import TextPart
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from case_reg_identity import ADMINS, BIRTH, HOST_TEXT, MEMBER, RECENT, Group, profiles
from chat import OfflineProvider, finish_step, plain, runtime, start
from outcomes import check


async def read_card(rt, event):
    req = ProviderRequest(prompt=event.message_str, contexts=[],
                          extra_user_content_parts=[TextPart(text=HOST_TEXT)])
    provider = OfflineProvider(LLMResponse(role="assistant", completion_text="好的"))
    runner = await start(rt, event, req, provider)
    await finish_step(runner)
    rt.end_request_activity(event)
    cards = profiles("".join(map(plain, provider.requests[0])))
    return cards[0] if len(cards) == 1 else {}


async def management(ctx, rt, case):
    if case == "001":
        ev = ctx.event()
        ev.message_obj.raw_message = {}
        user = (await read_card(rt, ev)).get("user", {})
        check("fallback.card", [user.get("user_id"), user.get("nickname")], ["50101", "松子"])
        other = (await read_card(rt, ctx.event())).get("user", {})
        check("fallback.account", other.get("nickname"), "Pine")
        return
    if case == "002":
        group = (await read_card(rt, ctx.event())).get("group", {})
        def display(person):
            return [person.get(k) for k in ("user_id", "nickname", "account_nickname")]
        check("card.owner", display(group.get("owner") or {}), ["50103", "桃子", "Peach"])
        check("card.admin", [display(p) for p in group.get("admins", [])], [["50102", "小月", "Luna"]])
        return

    async def owner(bot, uid):
        ctx.rows[-1] = dict(ctx.rows[-1], user_id=uid, nickname="店长", card="店长")
        ev = ctx.event()
        ev.message_obj.self_id = bot
        group = (await read_card(rt, ev)).get("group", {})
        return (group.get("owner") or {}).get("user_id")

    if case == "021":
        ctx.offline = True
        check("retry.unavailable", await owner("801", "50103"), None)
        ctx.offline = False
        check("retry.return", await owner("801", "50103"), "50103")
        return

    # 相同群号，在两套账号上看见不同名单。经过一天后群主已变更。
    original = time.monotonic
    elapsed = 0
    with patch("time.monotonic", lambda: original() + elapsed):
        check("directory.first", await owner("801", "50103"), "50103")
        check("directory.peer", await owner("802", "60203"), "60203")
        elapsed = 13 * 3600
        check("directory.back", await owner("801", "50103"), "50103")
        elapsed = 25 * 3600
        check("directory.fresh", await owner("801", "50104"), "50104")


def calendar(day):
    """给插件可见的日历固定日期，宿主、事件循环及计时器用真实时间。"""
    class Today(date):
        @classmethod
        def today(cls):
            return day

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(day.year, day.month, day.day, 12, tzinfo=tz)

    stack = ExitStack()
    for name, module in list(sys.modules.items()):
        if name.startswith("astrna.") and module:
            for key, value in list(vars(module).items()):
                if value is date or value is datetime:
                    stack.enter_context(patch.object(module, key, Today if value is date else Clock))
    return stack


async def tools(ctx, case):
    ev = ctx.event()
    if case == "022":
        for scope in ("admin", "all", "owner"):
            reply = await ctx.ask(ADMINS, ev, scope=scope)
            owner = (reply.get("owner") or {}).get("user", {}).get("user_id")
            admins = [p.get("user", {}).get("user_id") for p in reply.get("admins", [])]
            check("roles." + scope, [reply.get("ok"), owner, admins],
                  [True, None if scope == "admin" else "50103", [] if scope == "owner" else ["50102"]])
    elif case == "025":
        ctx.rows[1]["card"] = "松子"
        for direction in ("normal", "reversed"):
            reply = await ctx.ask(MEMBER, ev, target="松子")
            matches = sorted(str(p.get("user_id")) for p in reply.get("candidates", []))
            check("names." + direction, [reply.get("ok"), reply.get("error"), matches],
                  [False, "ambiguous_member", ["50101", "50102"]])
            ctx.rows.reverse()
        answer = await ctx.ask(MEMBER, ev, target="@50102")
        check("names.resolve", answer.get("user", {}).get("user_id"), "50102")
    else:
        action = ctx.call_action

        async def birthdays(name, **kwargs):
            if name == "get_stranger_info":
                month, day = {"50101": (2, 29), "50102": (1, 1), "50103": (3, 1)}[str(kwargs["user_id"])]
                return {"birthday_month": month, "birthday_day": day, "birthday_year": 2000}
            return await action(name, **kwargs)

        ctx.call_action = birthdays
        with calendar(date(2027, 12, 31)):
            answer = await ctx.ask(BIRTH, ev, target="@50101")
            check("birthday.profile", answer.get("birthday"), {"month": "2", "day": "29"})
            reply = await ctx.ask(RECENT, ev, days=63)
            check("birthday.upcoming", [[p.get("user", {}).get("user_id"), p.get("days_until")]
                                       for p in reply.get("birthdays", [])],
                  [["50102", 1], ["50101", 60], ["50103", 61]])


async def run(case):
    ctx = Group()
    if case in {"022", "025", "059"}:
        async with runtime({"provide_group_identity_tools": True}, ctx):
            await tools(ctx, case)
    else:
        config = {"optimize_identity_metadata": True, "account_nickname_display": True,
                  "account_nickname_only": case == "001", "group_member_identity_display": case != "001"}
        async with runtime(config, ctx) as rt:
            await management(ctx, rt, case)
