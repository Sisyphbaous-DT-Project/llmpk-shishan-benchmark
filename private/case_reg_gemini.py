"""在同一个真实 Gemini 客户端上交错流式和普通会话，末端 HTTP 传输离线回放。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI
from astrna.modules.dashboard_catalog import apply_switch
from chat import runtime
from outcomes import check

GROUP_A = "mock:GroupMessage:871"
GROUP_B = "mock:GroupMessage:982"
CID = "x-astrbot-conversation-id"
SESSION = "x-opencode-session"
PARALLEL = "unlock_group_sender_concurrency"


class Settings(dict):
    async def save_config_async(self):
        return True


def packet(text, *, final=True):
    candidate = {"content": {"role": "model", "parts": [{"text": text}]}}
    if final:
        candidate["finishReason"] = "STOP"
    return {"candidates": [candidate], "responseId": "offline", "usageMetadata": {}}


class Stream(httpx.AsyncByteStream):
    def __init__(self):
        self.started = asyncio.Event()
        self.resume = asyncio.Event()

    async def __aiter__(self):
        for i, part in enumerate(("车次", "G871")):
            if i:
                self.started.set()
                await self.resume.wait()
            yield ("data: " + json.dumps(packet(part, final=bool(i))) + "\n\n").encode()


async def exercise(provider, stream, seen):
    context = SimpleNamespace(get_all_providers=lambda: [provider])
    config = Settings(unlock_group_sender_concurrency=True)

    def headers(key):
        return seen.get(key, {})

    async def collect():
        chunks, final = [], []
        async for item in provider.text_chat_stream(
            prompt="查询车次", session_id=GROUP_A, conversation_id="journey-1"
        ):
            (chunks if item.is_chunk else final).append(item.completion_text)
        return "".join(chunks), final

    async def ask(prompt, group, conversation_id):
        response = await provider.text_chat(prompt=prompt, session_id=group, conversation_id=conversation_id)
        return response.completion_text

    async with runtime(config, context) as rt:
        await ask("仅群并发", GROUP_A, "journey-0")
        await apply_switch(config, rt, "provider_session_headers_enabled", True)
        # 群内两人共享会话，随后在同群另开会话。另一群也使用这个供应商。
        peers = {"同群": (GROUP_A, "journey-1"), "新会话": (GROUP_A, "journey-2"),
                 "另一群": (GROUP_B, "journey-3")}
        ongoing = asyncio.create_task(collect())
        pending = []
        entered = asyncio.create_task(stream.started.wait())
        try:
            await asyncio.wait((entered, ongoing), return_when=asyncio.FIRST_COMPLETED)
            pending = [asyncio.create_task(ask(key, *args)) for key, args in peers.items()]
            # 仅为异常串行提供退出路径。正常路径按首个流式包和所有普通请求的完成事件同步。
            _, blocked = await asyncio.wait(pending, timeout=3)
            check("gemini.parallel", [stream.started.is_set(), len(blocked)], [True, 0])
        finally:
            stream.resume.set()
            entered.cancel()
            await asyncio.gather(entered, return_exceptions=True)
        streaming, *normal = await asyncio.gather(ongoing, *pending)
        check("gemini.replies", [streaming, normal],
              [("车次G871", ["车次G871"]), ["回复" + key for key in peers]])

        names = ["查询车次", *peers]
        check("gemini.native", [headers(key).get(CID) for key in ("仅群并发", *names)],
              ["journey-0", "journey-1", "journey-1", "journey-2", "journey-3"])
        # 原生 CID 区分同群新旧对话，附加的会话标识则按来源分组，二者不能互相替代。
        sessions = [headers(key).get(SESSION) for key in names]
        check("gemini.coexist", [all(sessions), len(set(sessions[:3])), sessions[0] != sessions[3]],
              [True, 1, True])

        await apply_switch(config, rt, PARALLEL, False)
        await ask("关闭并发", GROUP_A, "journey-4")
        current = headers("关闭并发")
        check("gemini.toggle", [headers("仅群并发").get(SESSION), current.get(CID),
                                current.get(SESSION) == sessions[0]], [None, "journey-4", True])

    summary = await provider.text_chat(prompt="单独摘要")
    restored = await ask("恢复普通对话", GROUP_B, "journey-5")
    check("gemini.restore", [summary.completion_text, restored, headers("单独摘要").get(CID),
                             headers("恢复普通对话").get(CID)],
          ["回复单独摘要", "回复恢复普通对话", None, "journey-5"])


async def run():
    stream, seen = Stream(), {}

    async def receive(transport, request):
        body = json.loads(await request.aread())
        prompt = body["contents"][-1]["parts"][0]["text"]
        seen[prompt] = request.headers.copy()
        if request.url.path.endswith(":streamGenerateContent"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)
        return httpx.Response(200, json=packet("回复" + prompt))

    # 只替换最终出站传输，保留 Google SDK 的协议组装、流式解码和宿主默认客户端。
    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", receive):
        provider = ProviderGoogleGenAI({
            "id": "offline", "type": "googlegenai_chat_completion", "key": ["offline"],
            "model": "gemini-test", "api_base": "https://gemini.invalid",
        }, {})
        try:
            await exercise(provider, stream, seen)
        finally:
            await provider.terminate()
