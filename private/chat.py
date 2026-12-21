"""真实宿主消息、模型输入记录与一次性 SQLite 夹具。"""

import logging
from contextlib import asynccontextmanager
from copy import deepcopy
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.message import Message, dump_messages
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.astr_agent_runtime import history
from astrbot.core.db.po import Conversation
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.message.components import Plain
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, Group, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.provider import Provider
from astrna.runtime import AstrNaRuntime

EVENT_IDS = count()
LOG = logging.getLogger("offline")


def message(text, pieces=None, group="501", sender="701"):
    msg = AstrBotMessage()
    msg.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
    msg.self_id = "902"
    msg.session_id = group or sender
    msg.message_id = f"demo-{next(EVENT_IDS)}"
    msg.group = Group(group) if group else None
    msg.sender = MessageMember(sender, "guest")
    msg.message = list(pieces) if pieces is not None else [Plain(text)]
    msg.message_str = text
    msg.raw_message = None
    return AstrMessageEvent(
        text, msg, PlatformMetadata("aiocqhttp", "offline", "mock"), msg.session_id
    )


def plain(item):
    content = item.get("content")
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content or [] if part.get("type") == "text")


class OfflineProvider(Provider):
    def __init__(self, *responses):
        super().__init__({"id": "offline", "modalities": ["text", "image", "tool_use"]}, {})
        self.set_model("offline")
        self.responses = iter(responses)
        self.requests = []

    def get_current_key(self):
        return ""

    def set_key(self, key):
        raise RuntimeError("离线模型不使用密钥")

    async def get_models(self):
        return [self.get_model()]

    async def text_chat(self, **kwargs):
        items = kwargs.get("contexts") or []
        if items and isinstance(items[0], Message):
            items = dump_messages(items, include_temporary=True)
        self.requests.append(deepcopy(items))
        try:
            return next(self.responses)
        except StopIteration as exc:
            raise RuntimeError("出现额外的模型请求") from exc


@asynccontextmanager
async def database():
    db = SQLiteDatabase(str(Path.cwd() / f"{uuid4().hex}.db"))
    try:
        await db.initialize()
        yield db
    finally:
        await db.engine.dispose()


@asynccontextmanager
async def runtime(config, context=None):
    instance = AstrNaRuntime(context, config, LOG, plugin_version="1.8.6")
    try:
        yield instance
    finally:
        await instance.terminate()


async def begin(store, event):
    from astrbot.core.agent.conversation_events import ConversationEventWriter

    umo = event.unified_msg_origin
    meta = await store.create(umo=umo, platform_id=event.get_platform_id())
    cid = meta.conversation_id
    writer = ConversationEventWriter(store, await store.read(cid), link_display=False)
    await writer.start_turn({"kind": "agent"})
    return Conversation(platform_id=event.get_platform_id(), user_id=umo, cid=cid), writer


async def start(rt, event, req, provider, *, writer=None, mode="full", executor=None, hooks=None,
                prepared=False):
    event.is_at_or_wake_command = True
    event.set_extra("provider_request", req)
    if not prepared:
        await rt.sanitize_request(event, req)
    agent = SimpleNamespace(event=event, context=rt.context, send_to_user=True)
    runner = ToolLoopAgentRunner()
    await runner.reset(
        provider=provider, request=req, run_context=ContextWrapper(context=agent),
        tool_executor=executor or object(), agent_hooks=hooks or BaseAgentRunHooks(),
        tool_schema_mode=mode, conversation_event_sink=writer.consume if writer else None,
    )
    return runner


async def finish_step(runner):
    async for _ in runner.step():
        pass


async def save(req, runner, writer):
    return await history.save_agent_history(
        req=req, llm_response=runner.final_llm_resp,
        all_messages=runner.run_context.messages, runner_stats=runner.stats,
        commit=None, writer=writer,
    )
