"""引用图回取与转述。发送和持久化边界之外只用本地图片和模拟的平台接口。"""

from pathlib import Path
from types import SimpleNamespace

from astrbot.core import agent_input, agent_media
from astrbot.core.astr_agent_runtime.main_agent import request
from astrbot.core.message.components import Image, Plain, Reply
from astrbot.core.provider.entities import ProviderRequest
from case_caption import BLUE, RED, color, images
from case_reg_memory_media import submit
from chat import OfflineProvider, message, plain, runtime
from outcomes import check
from tool_turn import answer


async def quote_recovery(red, blue):
    expired = [Path.cwd() / f"expired-{n}.png" for n in range(2)]
    for path in expired:
        path.write_bytes(b"incomplete download")

    async def exercise(rt, local, stop):
        quote = Reply(id="9051", sender_id="744", chain=[Image.fromFileSystem(str(p)) for p in local])
        event = message("再看一下这两张", [quote, Plain("再看一下这两张")])

        async def action(name, **params):
            if name == "get_msg":
                return {"message": [{"type": "image", "data": {"file_id": key}}
                                    for key in ("photo-a", "photo-b")]}
            key = params.get("file") or params.get("file_id")
            if name in {"get_image", "get_file"} and key in {"photo-a", "photo-b"}:
                if stop and key == "photo-b":
                    event.stop_event()
                return {"file": str(red if key == "photo-a" else blue)}
            return {}

        event.bot = SimpleNamespace(call_action=action)
        config = SimpleNamespace(provider_settings={}, provider_wake_prefix="", max_quoted_fallback_images=4)
        quoted = set()
        req, _ = await request.collect_initial_request(event, rt.context, config, quoted_image_refs=quoted)
        options = dict(max_size=512, output_dir=Path.cwd(), prepared={}, quoted_refs=quoted)
        await agent_input.prepare_request_images(req, event, finalize=False, **options)
        if stop:
            return [event.is_stopped(), images([await req.assemble_context()])]
        await agent_input.prepare_request_images(req, event, finalize=True, **options)
        return images(await submit(rt, event, req))

    async with runtime({"optimize_quoted_image_input": True}) as rt:
        check("stopped", await exercise(rt, expired, True), [True, []])
        # 重试时第一张已在本地缓存，平台仍会返回整条消息的附件。
        check("retry", await exercise(rt, [red, expired[1]], False), ["red", "blue"])
        check("ready", await exercise(rt, [red, blue], False), ["red", "blue"])


async def captions(red, blue):
    class Reader(OfflineProvider):
        async def text_chat(self, prompt, image_urls, **kwargs):
            colors = [color(url) for url in image_urls]
            self.requests.append((prompt, colors))
            return answer("识别到线路 " + ("H302" if colors == ["red"] else "U441"))

    vision = Reader()
    ctx = SimpleNamespace(get_provider_by_id=lambda key: vision if key == "vision" else None)
    settings = {"image_caption_prompt": "按手册 GT-12 整理"}
    # 两个群接入相同视觉模型，各自的引用消息编号可能从相同的值开始。
    examples = [
        ("first", "820", "371", "东站 Q-31", "公交 K-52", red, "H302"),
        ("second", "820", "425", "北站 Q-71", "公交 K-98", blue, "U441"),
        ("other", "910", "371", "南站 Q-66", "公交 K-33", blue, "U441"),
    ]
    async with runtime({"optimize_image_caption": True}, ctx) as rt:
        for label, group, key, question, text, path, expected in examples:
            reply = Reply(id=key, sender_id="744", message_str=text, chain=[Plain(text)])
            event = message(question, [reply, Image.fromFileSystem(str(path)), Plain(question)], group=group)
            req = ProviderRequest(prompt=question, image_urls=[str(path)], contexts=[])
            vision.requests.clear()
            await agent_media.caption_request_images(event, req, settings, ctx, "vision")
            incoming = await submit(rt, event, req)
            prompt, colors = vision.requests[0] if vision.requests else ("", [])
            questions = [x[3] for x in examples if x[3] in prompt]
            excerpts = [x[4] for x in examples if x[4] in prompt]
            check(label + ".prompt", ["GT-12" in prompt, questions, excerpts], [True, [question], [text]])
            check(label + ".answer", [len(vision.requests), colors,
                                      sum(plain(m).count(expected) for m in incoming)],
                  [1, ["red" if expected == "H302" else "blue"], 1])


async def run(case_id):
    red, blue = Path.cwd() / "red.png", Path.cwd() / "blue.png"
    red.write_bytes(RED)
    blue.write_bytes(BLUE)
    await {"058": quote_recovery, "066": captions}[case_id](red, blue)
