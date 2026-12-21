"""配置实时切换、多个提示来源和合并转发重试的用户行为。"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import Image, Node, Nodes, Plain
from astrbot.core.message.message_event_result import MessageEventResult, ResultContentType
from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.pipeline.respond.stage import RespondStage
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.star_handler import EventType
from case_caption import BLUE, RED, color
from case_reg_dashboard import Bridge, features, load_plugin, settings
from case_reg_delivery_forward import node
from case_reg_delivery_limit import render
from chat import OfflineProvider, begin, database, finish_step, message, plain, runtime, save, start
from outcomes import check
from tool_turn import answer


async def clean():
    active = "output_length_limit_enabled"
    provider_key = "output_length_limit_provider_id"
    persona_key = "output_length_limit_persona_id"
    voices = {"guide": "采用展馆导览的语气", "editor": "采用栏目编辑的语气"}
    observed = []

    class Editor:
        def __init__(self, name):
            self.name = name

        async def text_chat(self, **kwargs):
            content = kwargs.get("prompt", "") + kwargs.get("system_prompt", "")
            matches = [name for name, value in voices.items() if value in content]
            voice = matches[0] if len(matches) == 1 else "unknown"
            observed.append((self.name, voice))
            return answer(f"{self.name}/{voice}")

    bridge = Bridge()
    bridge.models = ["east", "west"]
    providers = {name: Editor(name) for name in bridge.models}
    bridge.get_provider_by_id = providers.get
    bridge.persona_manager = SimpleNamespace(
        personas=[SimpleNamespace(persona_id=k, name=k) for k in voices],
        get_persona_v3_by_id=lambda key: {"prompt": voices[key]},
    )
    cfg = AstrBotConfig(config_path=str(Path.cwd() / "limit.json"), default_config={
        active: True, "output_length_limit_max_chars": 24,
        provider_key: "east", persona_key: "guide",
    })
    plugin = load_plugin(bridge, cfg)
    try:
        async with database() as db:
            result, updates = [], []
            for text, changes in [
                ("展览时间", ()),
                ("预约办法", ((provider_key, "west"), (persona_key, "editor"))),
                ("停车位置", ((provider_key, "east"),)),
            ]:
                for key, value in changes:
                    status, _ = await bridge.request("setting", key=key, value=value)
                    updates.append(status)
                original = f"咨询{text}，详细内容以正式公告为准，请注意开馆时间和票务安排。"
                sent, saved, _ = await render(plugin.runtime, db, message(text), answer(original))
                result.append([sent, saved])
            current = settings(features(await bridge.read()).get(active, {}))
            selected = [current.get(k, {}).get("state", {}).get("value") for k in (provider_key, persona_key)]
            check("settings", [updates, selected], [[200, 200, 200], ["east", "editor"]])
            check("models", [name for name, _ in observed], ["east", "west", "east"])
            check("voices", [voice for _, voice in observed], ["guide", "editor", "editor"])
            expected = ["east/guide", "west/editor", "east/editor"]
            check("answers", result, [[[item], [item]] for item in expected])
    finally:
        await plugin.terminate()


TRAVEL = r'''from astrbot.api.star import Star
from astrbot.api.event import filter


class Travel(Star):
    def __init__(self, context):
        self.context = context

    @filter.on_llm_request(priority=60)
    async def trip(self, event, req):
        title = "换乘提醒" if event.get_extra("change") else "路线安排"
        req.system_prompt += "\n" + title + "\n" + event.get_extra("train")

    @filter.on_llm_request(priority=50)
    async def forecast(self, event, req):
        req.system_prompt += "\n出行天气\n" + event.get_extra("weather")
'''


async def dynamic():
    from case_reload import SWITCH, install_demo

    ctx, _ = await install_demo(TRAVEL)
    async with runtime({SWITCH: True}, ctx) as rt:
        async def ask(index, changed):
            event = message("明天怎么走")
            event.set_extra("train", f"班次-T{index}")
            event.set_extra("weather", f"降雨时段-W{index}")
            event.set_extra("change", changed)
            req = ProviderRequest(prompt=event.message_str, system_prompt="提供旅行建议", contexts=[])
            model = OfflineProvider(answer("行程已确认。"))
            try:
                await rt.sanitize_request(event, req)
                await call_event_hook(event, EventType.OnLLMRequestEvent, req)
                runner = await start(rt, event, req, model, prepared=True)
                await finish_step(runner)
            finally:
                rt.end_request_activity(event)
            request = model.requests[0] if len(model.requests) == 1 else []
            return ["".join(plain(m) for m in request if m["role"] == role) for role in ("system", "user")]

        for index in range(1, 5):
            system, user = await ask(index, False)
        stable = ["提供旅行建议", "路线安排", "出行天气"]
        moving = ["班次-T4", "降雨时段-W4"]
        check("separate", [[system.count(x), user.count(x)] for x in stable + moving],
              [[1, 0]] * 3 + [[0, 1]] * 2)
        system, user = await ask(5, True)
        text = system + user
        check("change", [text.count(x) for x in (
            "换乘提醒", "班次-T5", "出行天气", "降雨时段-W5", "明天怎么走",
            "路线安排", "班次-T4", "降雨时段-W4",
        )], [1, 1, 1, 1, 1, 0, 0, 0])
        check("other", [system.count("出行天气"), user.count("降雨时段-W5")], [1, 1])


async def flatten(parts):
    result = []
    for part in parts:
        if isinstance(part, Nodes):
            result.extend(await flatten(part.nodes))
        elif isinstance(part, Node):
            result.extend(await flatten(part.content))
        elif isinstance(part, Plain):
            result.append(("text", part.text))
        elif isinstance(part, Image):
            source = "data:image/png;base64," + await part.convert_to_base64()
            result.append(("image", color(source)))
        else:
            result.append(("other", type(part).__name__))
    return result


async def forward():
    head = "现场效果参考："
    note = "灯光会影响照片中的颜色，请以实物为准。"
    tail = "更多款式见展厅。"
    length = len(head + note)
    settings = {
        "optimize_forward_nodes": True, "optimize_long_reply_context": True,
        "forward_node_max_length": length, "forward_node_hard_limit": length,
    }
    config = deepcopy(DEFAULT_CONFIG)
    config["platform_settings"]["segmented_reply"].update(enable=False, split_words=["。"])
    stage = RespondStage()
    await stage.initialize(SimpleNamespace(astrbot_config=config))
    original = "展厅有两种配色，可对照样图看效果。"
    expected = [("text", head), ("image", "red"), ("text", note + head),
                ("image", "blue"), ("text", note + tail)]
    async with database() as db, runtime(settings) as rt:
        store = db.conversation_store
        event = message("把两种配色和说明一起发给我")
        conv, writer = await begin(store, event)
        req = ProviderRequest(prompt=event.message_str, contexts=[], conversation=conv)
        runner = await start(rt, event, req, OfflineProvider(answer(original)), writer=writer)
        await finish_step(runner)
        await save(req, runner, writer)

        # 模型给出纯文本，结果装饰器随后附两张色卡。这个顺序与平台转发流程一致。
        event.set_result(MessageEventResult(chain=[Plain(original)], result_content_type=ResultContentType.LLM_RESULT))
        event.get_result().chain = [node(
            Plain(head), Image.fromBytes(RED), Plain(note),
            Plain(head), Image.fromBytes(BLUE), Plain(note), Plain(tail),
        )]
        delivered = []

        async def send(chain):
            cards = await flatten(chain.chain)
            if sum(len(value) for kind, value in cards if kind == "text") > length:
                raise RuntimeError("send_group_forward_msg retcode=1200")
            # 连续的文字可任意切段，图像必须作为真实组件送达。
            for kind, value in cards:
                if kind == "text" and delivered and delivered[-1][0] == "text":
                    delivered[-1] = ("text", delivered[-1][1] + value)
                else:
                    delivered.append((kind, value))

        event.send = send
        await stage.process(event)
        await writer.finish_turn("completed")
        rt.end_request_activity(event)
        stored = (await store.read(conv.cid)).messages
        check("cards", [value for kind, value in delivered if kind == "image"], ["red", "blue"])
        check("delivery", delivered, expected)
        check("history", [plain(m) for m in stored if m["role"] == "assistant"], [(head + note) * 2 + tail])
