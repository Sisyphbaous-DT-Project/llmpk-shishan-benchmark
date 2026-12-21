"""离线适配器通过宿主公开参数标注请求，观察插件装卸前后的实际消息。"""

from contextlib import contextmanager
from functools import wraps
from inspect import signature

from astrbot.core.agent.runners.tool_loop_agent_runner import (
    ToolLoopAgentRunner as Runner,
)
from astrbot.core.agent.tool import ToolSet
from case_reg_delivery import SWITCH, notify, send_call
from case_reg_delivery_limit import BODY, SETTINGS, SHORT, Cleaner, context
from chat import OfflineProvider, database, message, plain, runtime
from outcomes import check
from tool_turn import answer, play


@contextmanager
def adapter():
    """模拟外部插件对正常请求的渠道标注和模型响应计数。"""
    reset = Runner.reset
    responses = Runner._iter_llm_responses_with_fallback
    interface = signature(reset)
    visits = []

    @wraps(reset)
    async def tag(*args, **kwargs):
        bound = interface.bind(*args, **kwargs)
        bound.apply_defaults()
        values = bound.arguments
        provider = values.get("provider")
        request = values.get("request")
        mode = values.get("tool_schema_mode")
        if provider and request and mode:
            request.prompt += f" [{provider.get_model()}/{mode}]"
        visits.append("request")
        return await reset(*args, **kwargs)

    @wraps(responses)
    def observe(*args, **kwargs):
        visits.append("response")
        return responses(*args, **kwargs)

    Runner.reset = tag
    Runner._iter_llm_responses_with_fallback = observe
    try:
        yield visits
    finally:
        # 第三方只撤销自己安装的入口，不能覆盖后来安装的其他功能。
        if Runner.reset is tag:
            Runner.reset = reset
        if Runner._iter_llm_responses_with_fallback is observe:
            Runner._iter_llm_responses_with_fallback = responses


async def chat(rt, db, mode="full"):
    main = OfflineProvider(answer("收到"))
    sent, _ = await play(rt, db, message("明天见"), main, None, ToolSet(), mode=mode)
    prompts = [plain(m) for items in main.requests for m in items if m["role"] == "user"]
    return prompts, sent


async def run():
    async with database() as db:
        cleaner = Cleaner()
        # 先安装外部插件，普通工具文本转换与限字都要接入它返回的响应流。
        with adapter() as calls:
            async with runtime({SWITCH: True, **SETTINGS}, context(cleaner)) as rt:
                delivered, sent, saved, _ = await notify(rt, db, message("发公告"), send_call(BODY))
                check("interop.send", [list(calls), delivered, sent, saved, len(cleaner.calls)],
                      [["request", "response"], [], [SHORT], [SHORT], 1])
            calls.clear()
            async with runtime({}) as rt:
                result = await chat(rt, db)
                check("interop.keep", [list(calls), result],
                      [["request", "response"], [["明天见 [offline/full]"], ["收到"]]])

        # 反向加载时，第三方按当前公开的 reset 接口绑定参数。只核对传给模型的内容。
        async with runtime({"optimize_group_chat_context": True}) as rt:
            with adapter() as calls:
                results = [await chat(rt, db, mode) for mode in ("full", "skills_like")]
                check("interop.binding", [list(calls), results], [
                    ["request", "response"] * 2,
                    [[["明天见 [offline/full]"], ["收到"]],
                     [["明天见 [offline/skills_like]"], ["收到"]]],
                ])

        # 两者卸载后，重新打开群上下文并继续发消息，旧适配器不应再收到通知。
        calls.clear()
        async with runtime({"optimize_group_chat_context": True}) as rt:
            result = await chat(rt, db)
            check("interop.unload", [list(calls), result], [[], [["明天见"], ["收到"]]])
