"""同一群的两条追问，分别核对模型首次读取、持久化和换人后重读。"""

import json
import re
from types import SimpleNamespace

from astrbot.core.agent.runtime import AgentInput, AgentPermissions
from astrbot.core.astr_agent_runtime.session import NativeAgentSession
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

PEOPLE = [("8126", "墨兰", "车次 N412"), ("9271", "青竹", "改到 Q725")]


def pairing(items):
    # 宿主可把多人的追问合进同一条 user 消息。按实际出现的身份卡和原话核对归属。
    seen = []
    for msg in items:
        if msg.get("role") != "user":
            continue
        text = plain(msg)
        tokens = [(match.start(), phrase) for _, _, phrase in PEOPLE
                  for match in re.finditer(re.escape(phrase), text)]
        cursor = 0
        while (pos := text.find("{", cursor)) != -1:
            try:
                obj, end = json.JSONDecoder().raw_decode(text, pos)
            except ValueError:
                cursor = pos + 1
                continue
            user = obj.get("user") if isinstance(obj, dict) else None
            if isinstance(user, dict) and "user_id" in user:
                tokens.append((pos, (str(user["user_id"]), user.get("nickname"))))
            cursor = end
        seen.extend(item for _, item in sorted(tokens, key=lambda row: row[0]))
    return seen


async def exercise(db, enabled):
    session_options = {"identifier": enabled, "group_name_display": False}
    context = SimpleNamespace(get_config=lambda umo=None: {"provider_settings": session_options})
    config = {"optimize_identity_metadata": True, "group_member_identity_display": True}
    async def member(action, **params):
        if action == "get_group_member_info":
            return {"role": "member"}
        return []

    async with runtime(config, context) as rt:
        event = message("计划这次周末出行")
        store = db.conversation_store
        conv, writer = await begin(store, event)
        req = ProviderRequest(prompt=event.message_str, contexts=[], conversation=conv)
        provider = OfflineProvider(LLMResponse(role="assistant", completion_text="按两条补充调整"))
        runner = await start(rt, event, req, provider, writer=writer)
        session = NativeAgentSession(SimpleNamespace(context=context), conv.cid, event.unified_msg_origin)
        session._runner = runner

        def offer(person):
            sender, name, text = person
            extra = message(text, sender=sender)
            extra.bot = SimpleNamespace(call_action=member)
            extra.message_obj.sender.nickname = name
            extra.message_obj.group_id = "501"
            request = AgentInput(event=extra, permissions=AgentPermissions.from_event(extra))
            return session.steer_turn(None, request) is not None

        # 两种实现必须收到相同的两条追问，不能要求先经过某个资料查询方法。
        offered = [offer(person) for person in PEOPLE]
        await finish_step(runner)
        await save(req, runner, writer)
        await writer.finish_turn("completed")
        rt.end_request_activity(event)
        saved = (await store.read(conv.cid)).messages
        again = message("再看一下", sender="7322")
        next_req = ProviderRequest(prompt=again.message_str, contexts=saved, conversation=conv)
        next_provider = OfflineProvider(LLMResponse(role="assistant", completion_text="明白"))
        await finish_step(await start(rt, again, next_req, next_provider))
        rt.end_request_activity(again)
        label = "enabled" if enabled else "disabled"
        check(label + ".accepted", offered, [True, True])
        for phase, items in (("first", provider.requests[0]), ("saved", saved), ("later", next_provider.requests[0])):
            expected = []
            for uid, name, phrase in PEOPLE:
                if enabled:
                    expected.append((uid, name))
                expected.append(phrase)
            check(label + "." + phase, pairing(items), expected)


async def run():
    async with database() as db:
        await exercise(db, True)
        await exercise(db, False)
