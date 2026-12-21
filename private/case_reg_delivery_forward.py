"""从装饰完成的宿主消息到平台接收和 SQLite 历史，分别检查拆分和正文归属。"""

from copy import deepcopy
from types import SimpleNamespace

from astrbot.core.agent.conversation_events import ConversationEventWriter
from astrbot.core.agent.message import load_messages
from astrbot.core.astr_agent_runtime import history
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import At, Node, Nodes, Plain
from astrbot.core.message.message_event_result import (
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.pipeline.respond.stage import RespondStage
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
from tool_turn import answer

FORWARD = "optimize_forward_nodes"
LONG = "optimize_long_reply_context"
LIMITS = {"forward_node_max_length": 64, "forward_node_hard_limit": 96}
FIRST, LAST = "第一段" * 24 + "……", "下一段" * 54
BODY = FIRST + LAST
ORIGINAL = "准备稿：" + BODY
FINAL = "定稿：" + BODY


def node(*parts, name="AstrBot", sender="902"):
    return Node(name=name, uin=sender, content=list(parts))


def visible(parts):
    chunks = []
    for part in parts:
        if isinstance(part, Plain):
            chunks.append(part.text)
        elif isinstance(part, At):
            chunks.append("@" + str(part.qq))
        elif isinstance(part, Nodes):
            chunks.append(visible(part.nodes))
        elif isinstance(part, Node):
            chunks.append(visible(part.content))
        else:
            chunks.append(type(part).__name__)
    return "".join(chunks)


async def deliver(stage, event, chain, *, failure="", model=True):
    received = []

    async def send(message_chain):
        received.append(deepcopy(message_chain.chain))
        if failure:
            raise OSError(failure)

    event.send = send
    kind = ResultContentType.LLM_RESULT if model else ResultContentType.GENERAL_RESULT
    event.set_result(MessageEventResult(chain=chain, result_content_type=kind))
    await stage.process(event)
    return received


def as_nodes(received):
    nodes = []
    for chain in received:
        for part in chain:
            if isinstance(part, Nodes):
                nodes.extend(part.nodes)
            elif isinstance(part, Node):
                nodes.append(part)
            else:
                return []
    return nodes


async def splitting(stage):
    async with runtime(LIMITS):
        sent = await deliver(stage, message("转发"), [node(Plain(BODY))])
        check("forward.default", [visible(n.content) for n in as_nodes(sent)], [BODY])

    async with runtime({**LIMITS, FORWARD: True}) as rt:
        sent = await deliver(stage, message("转发"), [node(Plain(FIRST), At(qq="802"), Plain(LAST))])
        blocks = as_nodes(sent)
        content = [visible(n.content) for n in blocks]
        check("forward.complete", "".join(content), FIRST + "@802" + LAST)
        check("forward.bound", [len(blocks) > 1, all(
            n.content and sum(len(p.text) for p in n.content if isinstance(p, Plain)) <= 96 for n in blocks
        )], [True, True])
        check("forward.author", sorted({(str(n.uin), n.name) for n in blocks}), [("902", "AstrBot")])

        sent = await deliver(stage, message("标点"), [node(Plain(BODY))])
        first = as_nodes(sent)
        check("forward.break", visible(first[0].content) if first else None, FIRST)
        maximum = BODY[:96]
        boundary = await deliver(stage, message("临界长度"), [node(Plain(maximum))])
        check("forward.threshold", [visible(n.content) for n in as_nodes(boundary)], [maximum])

        manual = await deliver(stage, message("手动转发"), [node(Plain(BODY), name="访客", sender="807")])
        check("forward.manual", [(n.name, str(n.uin), visible(n.content)) for n in as_nodes(manual)],
              [("访客", "807", BODY)])
        named = await deliver(stage, message("同名成员转发"), [node(Plain(BODY), sender="807")])
        check("forward.sender", [(str(n.uin), visible(n.content)) for n in as_nodes(named)], [("807", BODY)])
        nested = await deliver(stage, message("已有转发"), [node(node(Plain(BODY)), Plain("附言"))])
        check("forward.nested", [visible(n.content) for n in as_nodes(nested)], [BODY + "附言"])
        existing = await deliver(stage, message("已有分组"), [Nodes([node(Plain(BODY)), node(Plain("结束"))])])
        check("forward.grouped", [visible(n.content) for n in as_nodes(existing)], [BODY, "结束"])

        rt.update_dashboard_setting("forward_node_hard_limit", 260)
        relaxed = await deliver(stage, message("修改长度"), [node(Plain(BODY))])
        check("forward.setting", [visible(n.content) for n in as_nodes(relaxed)], [BODY])
        rt.update_dashboard_setting("forward_node_hard_limit", 96)
        for label, platform, parts, failure in [
            ("transport", "aiocqhttp", [node(Plain(BODY))], "连接中断"),
            ("other", "webchat", [node(Plain(BODY))], "send_group_forward_msg failed"),
            ("plain", "aiocqhttp", [Plain(BODY)], "send_group_forward_msg failed"),
        ]:
            event = message("发送")
            event.platform_meta.name = platform
            attempts = await deliver(stage, event, parts, failure=failure)
            if label == "other":
                check("forward.other", [visible(n.content) for n in as_nodes(attempts)], [BODY])
            else:
                check("forward." + label, [visible(chain) for chain in attempts], [BODY])


async def prepare(rt, store, event, text, *, conversation=None):
    if conversation is None:
        conversation, writer = await begin(store, event)
        prior = []
    else:
        snapshot = await store.read(conversation.cid)
        prior = snapshot.messages
        writer = ConversationEventWriter(store, snapshot, link_display=False)
        await writer.start_turn({"kind": "agent"})
    req = ProviderRequest(prompt=event.message_str, contexts=prior, conversation=conversation)
    provider = OfflineProvider(LLMResponse(role="assistant", completion_text=text))
    runner = await start(rt, event, req, provider, writer=writer)
    await finish_step(runner)
    await save(req, runner, writer)
    await writer.finish_turn("completed")
    rt.end_request_activity(event)
    return conversation


async def answers(store, conversation):
    records = (await store.read(conversation.cid)).messages
    return [plain(m) for m in records if m["role"] == "assistant"]


async def history_rounds(stage, store):
    event = message("原始记录")
    async with runtime({}) as rt:
        conv = await prepare(rt, store, event, ORIGINAL)
        await deliver(stage, event, [node(Plain(FINAL))])
        check("history.default", await answers(store, conv), [ORIGINAL])

    async with runtime({**LIMITS, LONG: True, FORWARD: True}) as rt:
        for label, parts, wanted in [
            ("nested", [node(node(Plain("定稿：")), Plain(BODY))], FINAL),
            ("grouped", [Nodes([node(Plain("定稿：" + FIRST)), node(Plain(LAST))])], FINAL),
            ("general", [node(Plain(FINAL))], ORIGINAL),
            ("tail", [Plain("最后一小段")], ORIGINAL),
            ("replace", [node(Plain(FINAL))], FINAL),
        ]:
            event = message("整理说明", group="" if label == "grouped" else "501")
            conv = await prepare(rt, store, event, ORIGINAL)
            if label == "replace":
                event.set_result(MessageEventResult(
                    chain=[node(Plain("旧的排版"))], result_content_type=ResultContentType.LLM_RESULT,
                ))
            sent = await deliver(stage, event, parts, model=label != "general")
            check("history." + label, ["".join(visible(c) for c in sent), await answers(store, conv)],
                  ["最后一小段" if label == "tail" else FINAL, [wanted]])

        # 同一会话先保存两条回复，后到的发送成功回执只能修正它对应的那一条。
        a, b = message("第一问"), message("第二问", sender="702")
        shared = await prepare(rt, store, a, "初稿甲")
        await prepare(rt, store, b, "初稿乙", conversation=shared)
        await deliver(stage, b, [node(Plain("第二条"))])
        await deliver(stage, a, [node(Plain("第一条"))])
        check("history.reverse", await answers(store, shared), ["第一条", "第二条"])

        # 发送链的两个开关独立生效。关掉任一项时另一项继续工作。
        pending = message("拆分切换前提交")
        previous = await prepare(rt, store, pending, ORIGINAL)
        rt.update_dashboard_switch(FORWARD, False)
        event = message("只优化历史")
        conv = await prepare(rt, store, event, ORIGINAL)
        await deliver(stage, pending, [node(Plain("早先的定稿"))])
        check("history.rebuild", await answers(store, previous), ["早先的定稿"])
        sent = await deliver(stage, event, [node(Plain(FINAL))])
        check("history.without_split", [[visible(n.content) for n in as_nodes(sent)], await answers(store, conv)],
              [[FINAL], [FINAL]])
        rt.update_dashboard_switch(FORWARD, True)
        rt.update_dashboard_switch(LONG, False)
        event = message("只拆分节点")
        conv = await prepare(rt, store, event, ORIGINAL)
        sent = await deliver(stage, event, [node(Plain(FINAL))])
        check("forward.without_history", [len(as_nodes(sent)) > 1, await answers(store, conv)],
              [True, [ORIGINAL]])

    async with runtime({**LIMITS, LONG: True, FORWARD: True}) as rt:
        event = message("发送前卸载")
        conv = await prepare(rt, store, event, ORIGINAL)
    sent = await deliver(stage, event, [node(Plain(FINAL))])
    check("history.unload", [[visible(n.content) for n in as_nodes(sent)], await answers(store, conv)],
          [[FINAL], [ORIGINAL]])


def contents(rows):
    return [
        [row["role"], plain(row),
         [(c["id"], c["function"]["name"], c["function"]["arguments"]) for c in row.get("tool_calls") or []],
         [part.get("think") for part in row.get("content") or []
          if isinstance(part, dict) and part["type"] == "think"]]
        for row in rows
    ]


async def save_contract(store):
    # 宿主还支持没有事件写入器的调用。通过公开反序列化接口构造临时消息，
    # 从真正提交的内容判断是否保留，不依赖插件如何追踪消息。
    async with runtime({LONG: True}):
        user = {"role": "user", "content": "整理记录"}
        old = {"role": "assistant", "content": "早先的回复"}
        transient = {"role": "assistant", "content": "临时草稿", "_no_save": True}
        call = {"id": "lookup-0", "type": "function",
                "function": {"name": "lookup", "arguments": "{}"}}
        pending = {"role": "assistant", "content": "等查询", "tool_calls": [call]}
        note = {"type": "think", "think": "先确认日期"}
        draft = {"role": "assistant", "content": [note, {"type": "text", "text": "整理中"}]}
        final = {"role": "assistant", "content": [note, {"type": "text", "text": "展示内容"}]}
        for label, rows, wanted in [
            ("no_save", [user, transient], [user]),
            ("preserve", [user, old, user, transient], [user, old, user]),
            ("tool", [user, pending], [user, pending]),
            ("reasoning", [user, draft], [user, final]),
        ]:
            event = message("整理记录")
            conv, writer = await begin(store, event)
            await writer.finish_turn("completed")

            async def commit(messages, usage, cid=conv.cid):
                await store.append(cid, [], history=messages)

            ok = await history.save_agent_history(
                req=ProviderRequest(prompt=event.message_str, conversation=conv),
                llm_response=answer("展示内容"), all_messages=load_messages(deepcopy(rows)),
                runner_stats=None, commit=commit,
            )
            saved = (await store.read(conv.cid)).messages
            check("history." + label, [ok, contents(saved)], [True, contents(wanted)])


async def run():
    config = deepcopy(DEFAULT_CONFIG)
    config["platform_settings"]["segmented_reply"].update(enable=False, split_words=["……"])
    stage = RespondStage()
    await stage.initialize(SimpleNamespace(astrbot_config=config))
    await splitting(stage)
    async with database() as db:
        await history_rounds(stage, db.conversation_store)
        await save_contract(db.conversation_store)
