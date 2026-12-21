"""同一条转发的历史保存和真实 RespondStage 可按两种顺序结束。"""

import base64
from copy import deepcopy
from types import SimpleNamespace

from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import Image, Node, Plain
from astrbot.core.message.message_event_result import (
    MessageChain,
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.pipeline.respond.stage import RespondStage
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from case_caption import RED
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


async def exercise(rt, store, save_first, kind):
    label = ("saved." if save_first else "sent.") + kind
    event = message("把上面的步骤发完")
    conv, writer = await begin(store, event)
    req = ProviderRequest(prompt="步骤", contexts=[], conversation=conv)
    body = "活动安排" * 420
    media = kind == "mixed"
    pieces = [Plain(body), Image.fromBase64(base64.b64encode(RED).decode()), Plain("TAIL")] if media else [
        Plain(body + " [Image] literal")
    ]
    response = LLMResponse(role="assistant", result_chain=MessageChain(chain=pieces))
    original = response.result_chain.get_plain_text(with_other_comps_mark=True)
    provider = OfflineProvider(response)
    runner = await start(rt, event, req, provider, writer=writer)
    await finish_step(runner)
    if save_first:
        saved = await save(req, runner, writer)

    # 模拟展示端整理完转发。实际发送调用、回执和历史修正全部走随卷代码。
    adjusted = body + " [Image] literal/adjusted"
    output = pieces if media else [Plain(adjusted)]
    sent = []

    async def deliver(chain):
        if kind == "failed":
            raise OSError("模拟发送失败")
        for part in chain.chain:
            sent.extend(part.content if isinstance(part, Node) else [part])

    event.send = deliver
    event.set_result(MessageEventResult(
        chain=[Node(content=output)], result_content_type=ResultContentType.LLM_RESULT,
    ))
    config = deepcopy(DEFAULT_CONFIG)
    config["platform_settings"]["segmented_reply"]["enable"] = False
    stage = RespondStage()
    await stage.initialize(SimpleNamespace(astrbot_config=config))
    await stage.process(event)
    if not save_first:
        saved = await save(req, runner, writer)
    await writer.finish_turn("completed")
    rt.end_request_activity(event)
    records = (await store.read(conv.cid)).messages
    answers = [plain(m) for m in records if m["role"] == "assistant"]
    expected = original if media or kind == "failed" else adjusted
    check(label + ".history", [saved, len(answers), answers == [expected]], [True, 1, True])
    observed = MessageChain(chain=sent).get_plain_text(with_other_comps_mark=True)
    check(label + ".delivery", observed == ("" if kind == "failed" else expected), True)


async def run():
    async with database() as db, runtime({"optimize_long_reply_context": True}) as rt:
        for first in (True, False):
            for kind in ("mixed", "literal", "failed"):
                await exercise(rt, db.conversation_store, first, kind)
