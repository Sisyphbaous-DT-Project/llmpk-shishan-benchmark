"""相同群聊的旧轮晚于其他历史变更落库。只从宿主的会话入口创建插件管理的 writer。"""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from astrbot.core.agent.conversation_events import ConversationEventWriter
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.db.conversation import ConversationConflictError
from astrbot.core.db.po import Conversation
from astrbot.core.provider.entities import ProviderRequest
from astrbot.dashboard.services.conversation_service import ConversationService
from chat import database, plain, runtime
from outcomes import check


def msg(role, value):
    return {"role": role, "content": [{"type": "text", "text": value}]}


def transcript(items):
    return [[m["role"], plain(m)] for m in items]


async def exercise(db, mode):
    store, manager = db.conversation_store, ConversationManager(db)
    umo = "mock:GroupMessage:shared"
    cid = (await store.create(umo=umo, platform_id="mock")).conversation_id
    before = [msg("user", "old Q"), msg("assistant", "old A")]
    if mode != "clear-empty":
        await store.append(cid, [], history=before)
    options = {}
    if mode in {"amend", "rewrite-user", "amend-then-compact"}:
        # 模拟请求准备期间，上一条助手消息被原地校正，或用户真正改了原问题。
        # 两者均使用宿主事件协议，并保留消息标识，避免只测到“长度变化”。
        prepared = await store.read(cid)
        entries = deepcopy(prepared.entries)
        index = 0 if mode == "rewrite-user" else 1
        entries[index]["message"] = msg("user" if index == 0 else "assistant", "corrected")
        await store.append(cid, [{
            "type": "context.rebased",
            "payload": {"messages": entries, "reason": "legacy_replace", "origin": "system"},
            "event_id": uuid4().hex,
        }], expected_leaf=prepared.revision.leaf_event_id)
        before = [entry["message"] for entry in entries]
        options = {"snapshot": prepared, "expected_revision": prepared.revision}
    try:
        a = await manager.create_event_writer(cid, unified_msg_origin=umo, link_display=False, **options)
    except ConversationConflictError:
        if not options:
            raise
        current = transcript((await store.read(cid)).messages)
        check(mode, ["blocked", current],
              ["blocked" if mode == "rewrite-user" else "continued", transcript(before)])
        return
    await a.start_turn({"kind": "agent"})
    incoming = [msg("user", "A-Q"), msg("assistant", "A-A")]
    if mode in {"compact", "clear-after-compact", "amend-then-compact"}:
        # 通过宿主真实的历史观察和压缩触发回收。第二条路径再执行一次用户清空。
        b = ConversationEventWriter(store, await store.read(cid), link_display=False)
        await b.start_turn({"kind": "agent"})
        req = ProviderRequest(
            conversation=Conversation(platform_id="mock", user_id=umo, cid=cid),
            contexts=[msg("user", "old image replaced"), before[1]],
        )
        ConversationHistoryObserver(b, req)("plugin")
        await b.flush()
        summary = [msg("assistant", "summary")]
        b.stage_history(summary, reason="compaction", origin="system")
        await b.flush()
        turn_b = [msg("user", "B-Q"), msg("assistant", "B-A")]
        for record in turn_b:
            await b.append_message(record)
        await b.finish_turn("completed")
        events = await store.events(cid, event_type="context.rebased")
        if not any(ev.payload is None for ev in events):
            raise RuntimeError("固定宿主未回收旧快照，此次对照无效")
        expected = summary + turn_b + incoming
        if mode == "clear-after-compact":
            await store.append(cid, [], history=[], origin="user")
            expected = [msg("user", "fresh")]
            await store.append(cid, [], history=expected)
    elif mode == "clear-empty":
        page = ConversationService(db, SimpleNamespace(conversation_manager=manager))
        await page.update_history({"user_id": umo, "cid": cid, "history": []})
        expected = [msg("user", "fresh")]
    elif options:
        expected = before if mode == "rewrite-user" else before + incoming
    else:
        updated = (before if mode == "append" else []) + [msg("user", "edited")]
        await manager.update_conversation(umo, cid, history=updated)
        expected = updated + (incoming if mode == "append" else [])

    for record in incoming:
        await a.append_message(record)
    await a.finish_turn("completed")
    if mode == "clear-empty":
        fresh = await manager.create_event_writer(cid, unified_msg_origin=umo, link_display=False)
        await fresh.start_turn({"kind": "agent"})
        await fresh.append_message(msg("user", "fresh"))
        await fresh.finish_turn("completed")
    check(mode, transcript((await store.read(cid)).messages), transcript(expected))


async def run():
    async with database() as db, runtime({"unlock_group_sender_concurrency": True}):
        for mode in ("amend", "rewrite-user", "compact", "amend-then-compact",
                     "clear-after-compact", "clear-empty", "append", "replace"):
            try:
                await exercise(db, mode)
            except ConversationConflictError:
                # 用户改写原问题时允许拒绝过期快照。其余未被处理的版本冲突属于该回合失败。
                check(mode, "会话冲突未处理", "完成提交或按会话变更安全放弃")
