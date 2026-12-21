"""群内 A 停自己的工作。B 仍须收到自己的结果，且只送一次。"""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from astrbot.builtin_stars.builtin_commands.commands.conversation import (
    ConversationCommands,
)
from astrbot.core.agent.output import PlainOutput
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentPermissions,
    AgentSession,
    AgentSessionRef,
    InputReceipt,
    TurnResult,
)
from astrbot.core.agent.tool import ToolSet
from astrbot.core.astr_agent_runtime.main_agent.subagent import apply_subagents
from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime
from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
from astrbot.core.astr_agent_runtime.subagents.store import AgentScope, SubAgentStore
from astrbot.core.db.po import Conversation
from astrbot.core.pipeline.process_stage.method.agent_sub_stages.internal import InternalAgentSubStage
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.context import Context
from astrbot.core.utils.active_event_registry import active_event_registry
from chat import database, message, runtime
from outcomes import check


async def receive(stage, event):
    """保留管线的事件上下文，交给宿主原生的唤醒、去重和回执处理入口。"""
    stage.accepted = await apply_subagents(stage.req, stage.ctx, event, runtime=stage.engine)
    yield None


async def consume(db, ctx, service, parent, queued, key):
    accepted, committed = [], None
    if len(queued) == 1:
        event = queued[0]
        umo = event.unified_msg_origin
        ctx.get_config = lambda **kw: {"agent": {"config": {"subagents": {"enabled": True}}}}
        stage = InternalAgentSubStage.__new__(InternalAgentSubStage)
        stage.ctx = ctx
        stage.engine = NS(subagents=service, agent_configs=NS())
        conversation = Conversation(platform_id="mock", user_id=umo, cid=parent.session_id)
        for attempt in range(2):
            history = list((await db.conversation_store.read(parent.session_id)).messages)
            stage.req = ProviderRequest(prompt=event.message_str, contexts=history, conversation=conversation)
            stage.accepted = None
            async for _ in stage.process(event):
                pass
            accepted.append([stage.accepted, event.is_stopped()])
            if attempt == 0 and stage.accepted and not event.is_stopped():
                await db.conversation_store.append(parent.session_id, [], history=[
                    {"role": "user", "content": event.message_str},
                ])
        persisted = SubAgentStore(db)
        await persisted.load()
        committed = persisted.agents[key].turns[-1].delivery.value
    check("finished.accepted", accepted, [[True, False], [False, True]])
    check("finished.committed", committed, "committed")


async def exercise(db, active):
    # 只替换平台、子任务内容和父回合的接收端。调度、停止命令和收据走真实宿主。
    name = "running" if active else "finished"
    group = "group-" + name
    umo = "mock:GroupMessage:" + group
    cid = (await db.conversation_store.create(umo=umo, platform_id="mock")).conversation_id
    parent = AgentSessionRef("astrbot", cid)
    scope = AgentScope(umo, parent.session_id)
    ctx = Context.__new__(Context)
    ctx._db = db
    ctx.get_locale = AsyncMock(return_value="zh-CN")
    record = NS(conversation_id=parent.session_id, umo=umo)
    metadata = NS(get_metadata=AsyncMock(return_value=record))
    ctx.conversation_manager = NS(db=NS(conversation_store=metadata))
    engine = AstrAgentRuntime(ctx, agent_configs=None, subagents=None)
    engine.subagents = NS(store=NS(find_native_conversation=lambda *_: None))

    def event(sender):
        ev = message("查询到站时间", group=group, sender=sender)
        ev.plugins_name = ["plugin-" + sender[-1]]
        return ev

    def caller(ev):
        return SubAgentContext(
            context=ctx, event=ev, agent_session=parent, subagent_scope=scope,
            delegable_tools=ToolSet(), send_to_user=True, permissions=AgentPermissions.from_event(ev),
        )

    a, b = event("user-a"), event("user-b")
    started = asyncio.Event()
    ran, offered = [], []
    queue = asyncio.Queue()

    class Child(AgentSession):
        async def execute_turn(self, turn):
            ran.append(turn.input.event.get_sender_id())
            if turn.input.sequence == 1:
                started.set()
                await asyncio.Future()
            return TurnResult(content=(PlainOutput(text="T208-1840"),))

        async def history(self):
            return []

    child = Child("child-" + name, umo)

    async def route(source, **kwargs):
        if (kwargs.get("options") or {}).get("profile") == "subagent":
            return child
        return await engine.open_session(source, **kwargs)

    router = NS(open_session=route, close=child.close)
    service = SubAgentService(SubAgentStore(db), {"astrbot": router})
    service.delivery.context = NS(
        get_event_queue=lambda: queue,
        get_config=lambda **kwargs: {"admins_id": []},
        get_platform_inst=lambda key: NS(meta=lambda: PlatformMetadata("aiocqhttp", "offline", key)),
    )
    try:
        native = await engine.open_session(umo, session_id=parent.session_id)
        native.history = AsyncMock(return_value=[])
        for ev in (a, b):
            req = AgentInput(event=ev, permissions=AgentPermissions.from_event(ev))
            session = await engine.open_session(umo, session_id=parent.session_id, input=req)
            session.history = AsyncMock(return_value=[])
        session_b = session

        class Active:
            done = False
            input = NS(event=b)

            def steer(self, received):
                offered.append((received.event.get_sender_id(), received.content[0].text))
                receipt = InputReceipt()
                receipt.resolve(True)
                return receipt

            async def result(self):
                session_b.active_turn = None

        if active:
            session_b.active_turn = Active()
        info = await service.spawn(caller(a), [{"type": "plain", "text": "A"}])
        key = info["agent_id"]
        await asyncio.wait_for(started.wait(), 5)
        # 同一人又补充一次，随后另一人也来追问。停下 A 时既要结束在跑的，
        # 也要撤销 A 等待中的补充，但 B 的追问应继续执行。
        await service.send(caller(a), key, [{"type": "plain", "text": "A-extra"}])
        await service.send(caller(b), key, [{"type": "plain", "text": "B"}])
        await ConversationCommands(ctx).stop(event("user-a"))

        # 没有回执也要从数据库确认任务究竟执行到了哪一步。存储异常仍由外层拒绝计分。
        deadline = asyncio.get_running_loop().time() + 8
        while True:
            state = SubAgentStore(db)
            await state.load()
            turns = state.agents[key].turns
            if (offered and turns[-1].delivery.value == "committed") or not queue.empty():
                break
            if all(t.state.value == "cancelled" for t in turns) or asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(0.02)
        queued = [queue.get_nowait() for _ in range(queue.qsize())]
        direct = [who for who, _ in offered]
        later = [e.get_sender_id() for e in queued]
        content = "".join(text for _, text in offered) + "".join(e.message_str for e in queued)
        check(name + ".executed", ran, ["user-a", "user-b"])
        check(name + ".scope", active_event_registry.get_background_stop_signal(b).is_set(), False)
        check(name + ".states", [t.state.value for t in turns], ["cancelled", "cancelled", "completed"])
        check(name + ".route", [direct, later], [["user-b"], []] if active else [[], ["user-b"]])
        check(name + ".owner", [f"[subagent-result:{key}:{i}]" in content for i in (1, 2, 3)],
              [False, False, True])
        check(name + ".receipt", turns[-1].delivery.value, "committed" if active else "pending")
        check(name + ".answer", "T208-1840" in content, True)
        if not active:
            await consume(db, ctx, service, parent, queued, key)
    finally:
        await service.close()
        await engine.close()


async def run():
    with patch.object(InternalAgentSubStage, "process", receive):
        async with database() as db, runtime({"unlock_group_sender_concurrency": True}):
            await exercise(db, True)
            await exercise(db, False)
