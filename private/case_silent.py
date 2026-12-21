"""限字只处理给聊天用户的最终回复，保留供调用方继续处理的报表。"""

import json
from types import SimpleNamespace

from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.star.context import Context
from chat import OfflineProvider, message, runtime
from outcomes import check

REPORT = {"records": [{"code": f"T-{i}", "value": i * 7} for i in range(32)]}
LARGE = json.dumps(REPORT)
SMALL = "已整理好本日记录。"


class ReportingProvider(OfflineProvider):
    async def text_chat_stream(self, **kwargs):
        response = await self.text_chat(**kwargs)
        yield LLMResponse(role="assistant", completion_text=response.completion_text[:20], is_chunk=True)
        yield response


async def run():
    class Cleaner:
        calls = 0

        async def text_chat(self, **kwargs):
            self.calls += 1
            return LLMResponse(role="assistant", completion_text=SMALL)

    cleaner = Cleaner()
    settings = {
        "output_length_limit_enabled": True, "output_length_limit_max_chars": 120,
        "output_length_limit_provider_id": "clean",
    }
    ctx = SimpleNamespace(get_provider_by_id=lambda key: cleaner if key == "clean" else None)
    host = Context.__new__(Context)
    async with runtime(settings, ctx):
        for stream in (True, False):
            for mode in ("chat", "summary", "delegated", "visible", "astrhe"):
                event = message("整理一下今天的活动")
                extra = None
                if mode == "summary":
                    extra = AstrAgentContext(context=host, event=event, send_to_user=False)
                elif mode == "delegated":
                    extra = SubAgentContext(context=host, event=event, is_subagent=True, send_to_user=True)
                elif mode == "visible":
                    event = AgentWakeupEvent(
                        context=host, session=MessageSession.from_str(event.unified_msg_origin),
                        platform_meta=event.platform_meta, prompt="汇报", source="plugin",
                    )
                elif mode == "astrhe":
                    # 此约定必须随卷提供，夹具不依赖外部插件。
                    event.platform_meta.name = "astrhe"
                provider = ReportingProvider(LLMResponse(role="assistant", completion_text=LARGE))

                async def get_provider_by_id(provider_id, selected=provider):
                    return selected

                host.provider_manager = SimpleNamespace(get_provider_by_id=get_provider_by_id)
                before = cleaner.calls
                response = await host.tool_loop_agent(
                    event=event, chat_provider_id="local", prompt="整理记录",
                    system_prompt="按表格整理", stream=stream, agent_context=extra,
                )
                text = response.completion_text
                visible = mode in ("chat", "visible")
                try:
                    kept = json.loads(text) == REPORT
                except (TypeError, ValueError):
                    kept = False
                check(f"{mode}.stream{int(stream)}",
                      [text == SMALL if visible else kept, cleaner.calls - before, len(provider.requests)],
                      [True, int(visible), 1])
