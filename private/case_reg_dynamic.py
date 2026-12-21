"""让普通插件走真实宿主请求钩子，观察稳定、追加、复杂改写和退出后的行为。"""

from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.star_handler import EventType
from case_reload import SWITCH, install_demo
from chat import message, runtime
from outcomes import check

PLUGIN = '''from astrbot.api.star import Star
from astrbot.api.event import filter


class Schedule(Star):
    def __init__(self, context):
        self.context = context

    @filter.on_llm_request()
    async def add(self, event, req):
        mode, tag = event.get_extra("mode"), event.get_extra("tag")
        self.context.calls.append(tag)
        if mode == "complex":
            req.system_prompt = req.system_prompt.replace("END", tag + " END")
        elif mode == "front":
            req.system_prompt = tag + "\\n" + req.system_prompt
        elif mode == "append":
            req.system_prompt += "\\n" + tag
'''


async def run():
    ctx, _ = await install_demo(PLUGIN)

    async def observe(rt, mode, tag):
        ev = message("安排行程")
        ev.set_extra("mode", mode)
        ev.set_extra("tag", tag)
        req = ProviderRequest(prompt="安排行程", system_prompt="BEGIN END")
        before = len(ctx.calls)
        if rt:
            await rt.sanitize_request(ev, req)
        await call_event_hook(ev, EventType.OnLLMRequestEvent, req)
        if rt:
            rt.end_request_activity(ev)
        extras = req.extra_user_content_parts or []
        addition = "".join(p.get("text", "") if isinstance(p, dict) else p.text for p in extras)
        return req.system_prompt, addition, ctx.calls[before:]

    async with runtime({}, ctx) as rt:
        check("default", await observe(rt, "append", "C100"), ["BEGIN END\nC100", "", ["C100"]])
    async with runtime({SWITCH: True}, ctx) as rt:
        for _ in range(5):
            fixed = await observe(rt, "append", "FIXED")
        check("stable", fixed, ["BEGIN END\nFIXED", "", ["FIXED"]])
        for i in range(5):
            tag = f"REF-{i}"
            system, added, calls = await observe(rt, "append", tag)
        check("moving", [system.startswith("BEGIN END"), tag in system, added.count(tag), calls],
              [True, False, 1, [tag]])
        check("unchanged", await observe(rt, "skip", "Z"), ["BEGIN END", "", ["Z"]])
        check("rewrite", await observe(rt, "complex", "T889"), ["BEGIN T889 END", "", ["T889"]])
    check("unload", await observe(None, "front", "T990"), ["T990\nBEGIN END", "", ["T990"]])
