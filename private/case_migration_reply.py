"""旧 062 的迁移实验。用宿主真实保存和下一轮引用替代未启用的索引对象。"""

from astrbot.core import agent_media
from astrbot.core.agent.conversation_events import ConversationEventWriter
from astrbot.core.message.components import Plain, Reply
from astrbot.core.provider.entities import ProviderRequest
from case_reg_memory_media import submit
from chat import begin, database, message, plain, runtime
from outcomes import check

A, B, C = "43817", "59186", "82326"


async def run():
    async with database() as db, runtime({"optimize_reply_target_history": True}) as rt:
        store = db.conversation_store

        async def answer(sender, text, conv=None):
            event = message("麻烦确认", sender=sender)
            if conv is None:
                conv, writer = await begin(store, event)
            else:
                writer = ConversationEventWriter(store, await store.read(conv.cid), link_display=False)
                await writer.start_turn({"kind": "agent"})
            req = ProviderRequest(prompt=event.message_str, conversation=conv,
                                  contexts=(await store.read(conv.cid)).messages)
            await agent_media.append_quoted_content(event, req, "", None)
            await submit(rt, event, req, writer, response=text)
            return conv

        async def quote(conv, text):
            # 平台只提供引用正文，无法单靠回复编号判断接收者。
            reply = Reply(id="ref", sender_id="902", message_str=text, chain=[Plain(text)])
            event = message("你这句是回谁的", [reply, Plain("你这句是回谁的")], sender=C)
            req = ProviderRequest(prompt=event.message_str, conversation=conv,
                                  contexts=(await store.read(conv.cid)).messages)
            await agent_media.append_quoted_content(event, req, "", None)
            sent = await submit(rt, event, req)
            recent = next((plain(m) for m in reversed(sent) if m["role"] == "user"), "")
            return [text in recent, C in recent, A in recent, B in recent]

        first = await answer(A, "已确认")
        await answer(B, "已确认", first)
        await answer(A, "西门集合", first)
        check("ambiguous", await quote(first, "已确认"), [True, True, False, False])
        check("unique", await quote(first, "西门集合"), [True, True, True, False])
        second = await answer(B, "东门集合")
        check("switched", await quote(second, "西门集合"), [True, True, False, False])
        check("current", await quote(second, "东门集合"), [True, True, False, True])
