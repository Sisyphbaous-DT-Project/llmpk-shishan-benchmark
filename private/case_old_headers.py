"""把标记和用户自定义值都带到离线 HTTP 接收端核对。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import astrbot
import httpx

from case_headers import Provider, expected
from chat import runtime
from outcomes import check


async def run(case):
    seen = []

    def receive(request):
        seen.append(request.headers.copy())
        return httpx.Response(200, json={})

    def client():
        return httpx.AsyncClient(transport=httpx.MockTransport(receive), trust_env=False)

    a, b, c = "mock:GroupMessage:green", "mock:GroupMessage:blue", "mock:FriendMessage:blue"
    version = astrbot.__version__
    official = "astrbot/" + version
    config = {"provider_session_headers_enabled": True, "provider_session_headers_extra_name": "x-room",
              "provider_session_headers_user_agent": True}
    async with client() as first, client() as second:
        provider = Provider(first)
        ctx = SimpleNamespace(get_all_providers=lambda: [provider])

        async def send(session, **headers):
            await provider.text_chat("下一班车", session_id=session, headers=headers)
            return seen[-1]

        async with runtime(config, ctx):
            if case == "003":
                marked = await send(a, **{"X-Room": "gateway-A"})
                plain = await send(b)
                check("extra.custom", [marked.get("x-room"), marked.get("x-opencode-session")],
                      ["gateway-A", expected(a)])
                check("extra.default", plain.get("x-room"), expected(b))
            elif case == "004":
                custom = official + " LocalGateway/2"
                headers = await send(a, **{"User-Agent": custom})
                check("agent.custom", headers.get("user-agent"), custom)
                headers = await send(b, **{"User-Agent": official})
                check("agent.official", "AstrNa/1.8.6" in headers.get("user-agent", "").split(), True)
            elif case == "024":
                with patch.object(astrbot, "__version__", ""):
                    await send(a, **{"User-Agent": official})
                for i in range(2):
                    headers = await send(b, **{"User-Agent": official})
                    ua = headers.get("user-agent", "").split()
                    check("ready." + str(i), ["AstrBot/" + version in ua, "AstrNa/1.8.6" in ua], [True, True])
            elif case == "029":
                stream = provider.text_chat_stream("还有吗", session_id=b)
                try:
                    for _ in range(3):
                        await asyncio.create_task(anext(stream))
                finally:
                    await stream.aclose()
                check("stream.follow", [h.get("x-opencode-session") for h in seen], [expected(b)] * 3)
                check("stream.after", (await send(None)).get("x-opencode-session"), expected(None))
            elif case == "051":
                await send(a)
                await send(b)
                first.event_hooks["request"] = []
                await send(a)
                provider._http_client = second
                await send(c)
                await send(b)
                sessions = [h.get("x-opencode-session") for h in seen]
                check("refresh.begin", sessions[:2], [expected(a), expected(b)])
                check("refresh.reset", sessions[2], expected(a))
                check("refresh.switch", sessions[3:], [expected(c), expected(b)])
            else:
                raise ValueError(case)
