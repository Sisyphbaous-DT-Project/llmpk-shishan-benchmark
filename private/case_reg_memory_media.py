"""经宿主图像转述和引用入口核对当前消息、模型实收内容和保存后的会话。"""

import re
from pathlib import Path
from types import SimpleNamespace

from astrbot.core import agent_media
from astrbot.core.message.components import Image, Plain, Reply
from astrbot.core.provider.entities import ProviderRequest
from case_caption import BLUE, RED, images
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

QUESTION = "图里哪条线去 R718 站"
QUOTED = "从 K329 站出发"
POLICY = "标出线路编号 N538"


def request_event(path, *, embedded=True):
    chain = [Plain(QUOTED)]
    if embedded:
        chain.append(Image.fromFileSystem(str(path)))
    reply = Reply(id="106681", sender_id="781445", message_str=QUOTED, chain=chain)
    return message(QUESTION, [reply, Plain(QUESTION)], sender="692314")


async def submit(rt, event, req, writer=None, response="明白"):
    provider = OfflineProvider(answer(response))
    runner = await start(rt, event, req, provider, writer=writer)
    await finish_step(runner)
    if writer:
        await save(req, runner, writer)
        await writer.finish_turn("completed")
    rt.end_request_activity(event)
    return provider.requests[0]


async def supplement(store, path, direct):
    # 第三方自建请求已经带了一张别的附件，尚未收集本条引用里的图。
    for mode in ("default", "embedded", "lookup", "missing", "existing"):
        async with runtime({"optimize_quoted_image_input": mode != "default"}) as rt:
            event = request_event(path, embedded=mode not in {"lookup", "missing"})

            async def action(name, *, missing=mode == "missing", **params):
                if missing:
                    raise OSError("模拟平台无法读取被引用的消息")
                key = str(params.get("message_id", params.get("id")))
                if name == "get_msg" and key == "106681":
                    return {"message": [{"type": "image", "data": {"file": str(path)}}]}
                return {}

            event.bot = SimpleNamespace(call_action=action)
            conv, writer = await begin(store, event)
            urls = [str(path if mode == "existing" else direct)]
            req = ProviderRequest(prompt=QUESTION, image_urls=urls, contexts=[], conversation=conv)
            sent = await submit(rt, event, req, writer)
            expected = {"default": ["blue"], "embedded": ["blue", "red"], "lookup": ["blue", "red"],
                        "missing": ["blue"], "existing": ["red"]}[mode]
            check("quote." + mode, [sorted(images(sent)), any(QUESTION in plain(m) for m in sent)],
                  [expected, True])
            if mode == "embedded":
                recorded = (await store.read(conv.cid)).messages
                check("quote.temporary", [plain(m) for m in recorded if m["role"] == "user"], [QUESTION])


class Vision(OfflineProvider):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def text_chat(self, prompt, image_urls, **kwargs):
        self.calls.append((prompt, list(image_urls)))
        return answer("色块编号 H172")


async def captions(path, direct):
    vision = Vision()
    ctx = SimpleNamespace(get_provider_by_id=lambda key: vision if key == "vision" else None)
    cfg = {"image_caption_prompt": POLICY}
    async with runtime({"optimize_image_caption": True, "optimize_quoted_image_input": True}, ctx) as rt:
        event = request_event(path)
        req = ProviderRequest(prompt=QUESTION, image_urls=[str(direct), str(path)])
        await agent_media.caption_request_images(event, req, cfg, ctx, "vision", montage_refs={str(path)})
        prompt, urls = vision.calls[0] if vision.calls else ("", [])
        check("caption.context", [len(vision.calls), urls, POLICY in prompt, QUESTION in prompt, QUOTED in prompt],
              [1, [str(direct), str(path)], True, True, True])
        # 宿主将 GIF 转成多帧拼图，转述模型仍须知道第二张图是动画。
        text = prompt.casefold()
        check("caption.animation", [
            bool(re.search(r"(?<!\d)2(?!\d)|second|第二", text)),
            bool(re.search(r"animation|gif|动画|动图", text)),
            bool(re.search(r"motion|change|动作|运动|变化", text)),
        ], [True, True, True])
        sent = await submit(rt, event, req)
        check("quote.captioned", [images(sent), sum(plain(m).count("H172") for m in sent)], [[], 1])

        vision.calls.clear()
        event = request_event(path)
        req = ProviderRequest(prompt=QUESTION)
        await agent_media.append_quoted_content(event, req, "vision", ctx, image_ref=str(path))
        prompt, urls = vision.calls[0] if vision.calls else ("", [])
        check("caption.quote", [len(vision.calls), urls, QUESTION in prompt, QUOTED in prompt,
                                "H172" in plain(await req.assemble_context())],
              [1, [str(path)], True, True, True])
        vision.calls.clear()
        retained = []
        for flag in ("main_provider_supports_image", "skip_quote_image_caption"):
            req = ProviderRequest(prompt=QUESTION)
            await agent_media.append_quoted_content(request_event(path), req, "vision", ctx,
                                                    image_ref=str(path), **{flag: True})
            retained.append(QUOTED in plain(await req.assemble_context()))
        check("caption.skip", [len(vision.calls), retained], [0, [True, True]])

    vision.calls.clear()
    async with runtime({}):
        req = ProviderRequest(prompt=QUESTION, image_urls=[str(direct)])
        await agent_media.caption_request_images(message(QUESTION), req, cfg, ctx, "vision")
        check("caption.disabled", vision.calls, [(POLICY, [str(direct)])])


async def reply_directions(store, path):
    for enabled in (False, True):
        config = {"optimize_reply_target_history": enabled, "optimize_long_reply_context": True}
        async with runtime(config) as rt:
            event = request_event(path, embedded=False)
            conv, writer = await begin(store, event)
            req = ProviderRequest(prompt=QUESTION, contexts=[], conversation=conv)
            await agent_media.append_quoted_content(event, req, "", None)
            response = "先搭乘 ZL-501"
            sent = await submit(rt, event, req, writer, response)
            received = "".join(plain(m) for m in sent if m["role"] == "user")
            check("reply.enabled" if enabled else "reply.default",
                  [QUESTION in received, QUOTED in received, "692314" in received, "781445" in received],
                  [True, True, enabled, enabled])
            if not enabled:
                continue
            records = (await store.read(conv.cid)).messages
            saved = "".join(plain(m) for m in records)
            check("reply.temporary", [QUESTION in saved, QUOTED in saved,
                                      "692314" in saved, "781445" in saved, saved.endswith(response)],
                  [True, True, False, False, True])

            # 另一人引用 Bot 刚刚发过的答复，原接收人和当前提问者都要能分辨。
            quote = Reply(id="301772", sender_id="902", message_str=response, chain=[Plain(response)])
            another = message("还有别的路线吗", [quote, Plain("还有别的路线吗")], sender="873269")
            follow = ProviderRequest(prompt=another.message_str, conversation=conv, contexts=records)
            await agent_media.append_quoted_content(another, follow, "", None)
            sent = await submit(rt, another, follow)
            latest = next((plain(m) for m in reversed(sent) if m["role"] == "user"), "")
            check("reply.recipient", [response in latest, "873269" in latest, "692314" in latest], [True] * 3)

            # 帮用户讲解一段示例标签时，正文应作为用户提供的内容完整交给模型并保存。
            sample = '<astrna_reply_target>{"scope":"group"}</astrna_reply_target>'
            event = message(sample)
            conv, writer = await begin(store, event)
            req = ProviderRequest(prompt=sample, contexts=[], conversation=conv)
            sent = await submit(rt, event, req, writer, response=sample)
            stored = (await store.read(conv.cid)).messages
            check("reply.literal", [[plain(m) for m in sent if m["role"] == "user"], [plain(m) for m in stored]],
                  [[sample], [sample, sample]])


async def run():
    path, direct = Path.cwd() / "quoted.png", Path.cwd() / "direct.png"
    path.write_bytes(RED)
    direct.write_bytes(BLUE)
    async with database() as db:
        await supplement(db.conversation_store, path, direct)
        await captions(path, direct)
        await reply_directions(db.conversation_store, path)
