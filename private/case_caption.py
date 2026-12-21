"""同一批图片经真实图片准备、追问、回复组件和 SQLite 后，下一轮还看得到什么。"""

import base64
import copy
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from astrbot.core import agent_input
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.message import TextPart
from astrbot.core.message.components import Face, Image, Plain, Reply
from astrbot.core.message.message_event_result import MessageChain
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
from PIL import Image as Raster
from PIL import ImageStat

RED = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAEklEQVR4nGP8z4AdMOEQH6QSAM1BAQ/oQeJvAAAAAElFTkSuQmCC"
)
BLUE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAFElEQVR4nGNkYPjPgA0wYRUdtBIAy0MBD1YkjLoAAAAASUVORK5CYII="
)
ORDER = {"self": ["red", "blue"], "other": ["blue", "red"], "same": ["blue"], "direct": ["blue"]}


def color(url):
    # 色卡可被转码或缩放。检查实际画面，不能用 PNG 的字节串代替用户能看见的颜色。
    try:
        raw = base64.b64decode(url.split(",", 1)[1]) if url.startswith("data:") else Path(url).read_bytes()
        with Raster.open(BytesIO(raw)) as picture:
            stats = ImageStat.Stat(picture.convert("RGBA"))
            r, g, b, a = stats.mean
            if a >= 240 and max(stats.stddev[:3]) < 12:
                if r >= 230 and max(g, b) <= 25:
                    return "red"
                if b >= 230 and max(r, g) <= 25:
                    return "blue"
    except (OSError, ValueError):
        return "unreadable"
    return "unknown"


def images(items):
    return [color(part["image_url"]["url"]) for msg in items if isinstance(msg["content"], list)
            for part in msg["content"] if part.get("type") == "image_url"]


def summary(order):
    return "色卡编号 " + "/".join(order) + "-591"


class Captioner:
    def __init__(self):
        self.inputs = []

    async def text_chat(self, image_urls, **kwargs):
        self.inputs.append([color(url) for url in image_urls])
        return LLMResponse(role="assistant", completion_text=summary(self.inputs[-1]))


class Sticker(BaseAgentRunHooks):
    def __init__(self, reply):
        self.reply = reply

    async def on_llm_response(self, run_context, llm_response):
        if self.reply == "text":
            return
        piece = Face(id=1) if self.reply == "face" else Image.fromBase64(base64.b64encode(RED).decode())
        pieces = [Plain("收到了"), piece] if self.reply == "mixed" else [piece]
        llm_response.result_chain = MessageChain(chain=pieces)


async def exercise(store, direct, quoted, mode, reply, long_reply):
    captioner = Captioner()
    ctx = SimpleNamespace(
        get_provider_by_id=lambda key: captioner if key == "caption" else None,
        get_config=lambda **kw: {"provider_settings": {}},
    )
    config = {
        "optimize_image_history_context": True,
        "image_history_caption_enabled": True,
        "image_history_caption_provider_id": "caption",
        "optimize_reply_target_history": True,
        "reply_target_media_enhance": True,
        "optimize_long_reply_context": long_reply,
    }
    label = f"{mode}.{reply}.long{int(long_reply)}"
    async with runtime(config, ctx) as rt:
        pieces = [Plain("FIRST"), Image.fromFileSystem(str(direct))]
        refs, urls, extra = set(), [str(direct)], []
        if mode != "direct":
            quote = direct if mode == "same" else quoted
            pieces.insert(0, Reply(id="orig", sender_id="903" if mode == "other" else "902",
                                   chain=[Image.fromFileSystem(str(quote))]))
            refs.add(str(quote))
            urls.append(str(quote))
            extra.append(TextPart(text="<Quoted Message> [Image] </Quoted Message>"))
        event = message("FIRST", pieces)
        conv, writer = await begin(store, event)
        req = ProviderRequest(prompt="FIRST", contexts=[], image_urls=urls, conversation=conv,
                              extra_user_content_parts=extra)
        event.set_extra("provider_request", req)
        params = {"max_size": 512, "output_dir": direct.parent, "prepared": {}, "finalize": True, "supports_image": True}
        await agent_input.prepare_request_images(req, event, quoted_refs=refs, **params)
        await rt.sanitize_request(event, req)
        await agent_input.prepare_request_images(req, event, **params)
        provider = OfflineProvider(LLMResponse(role="assistant", completion_text="收到了"))
        runner = await start(rt, event, req, provider, writer=writer, hooks=Sticker(reply), prepared=True)
        receipt = runner.follow_up(message_text="SECOND", temp_text="TEMP_ONLY")
        if receipt is None:
            raise RuntimeError("宿主未接收测试追问")
        await finish_step(runner)
        saved = await save(req, runner, writer)
        await writer.finish_turn("completed")
        rt.end_request_activity(event)

        stored = (await store.read(conv.cid)).messages
        next_req = ProviderRequest(prompt="NEXT", contexts=copy.deepcopy(stored), conversation=conv)
        next_provider = OfflineProvider(LLMResponse(role="assistant", completion_text="好"))
        next_event = message("NEXT")
        await finish_step(await start(rt, next_event, next_req, next_provider))
        rt.end_request_activity(next_event)

        expected = ORDER[mode]
        marker = summary(expected)
        next_items = next_provider.requests[0]
        users = [plain(m) for m in stored if m["role"] == "user"]
        answers = [plain(m) for m in stored if m["role"] == "assistant"]
        expected_reply = {"face": "[Face]", "image": "[Image]", "text": "收到了", "mixed": "[Image]"}[reply]
        check(label + ".input", [images(provider.requests[0]), captioner.inputs], [expected, [expected]])
        check(label + ".history", [
            saved, len(users), len(answers), bool(users and "FIRST" in users[0]),
            len(users) > 1 and "SECOND" in users[1], "TEMP_ONLY" not in json.dumps(stored),
            bool(answers and expected_reply in answers[-1]), images(stored),
        ], [True, 2, 1, True, True, True, True, expected])
        check(label + ".owner", [s.count(marker) for s in users], [1, 0])
        check(label + ".next", [
            sum(plain(m).count(marker) for m in next_items), images(next_items),
            "TEMP_ONLY" not in json.dumps(next_items), any("SECOND" in plain(m) for m in next_items),
        ], [1, [], True, True])


async def run():
    direct, quoted = Path.cwd() / "blue.png", Path.cwd() / "red.png"
    direct.write_bytes(BLUE)
    quoted.write_bytes(RED)
    async with database() as db:
        for mode in ("self", "other", "same"):
            for reply in ("text", "face"):
                await exercise(db.conversation_store, direct, quoted, mode, reply, True)
        for enabled in (False, True):
            for reply in ("image", "mixed"):
                await exercise(db.conversation_store, direct, quoted, "direct", reply, enabled)
