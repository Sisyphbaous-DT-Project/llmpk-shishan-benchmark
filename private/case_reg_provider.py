"""通过固定宿主的实际 Provider 和 SDK 读取请求，传输层只返回本地样本。"""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.provider.sources.groq_source import ProviderGroq
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrna.modules.dashboard_catalog import apply_switch
from case_headers import expected
from chat import finish_step, message, runtime, start
from outcomes import check

KEY = "fix_deepseek_v4_400"
MODEL = "relay/deepseek-v4-flash"
BASE = [
    {"role": "user", "content": "Q1"},
    {"role": "assistant", "content": "A1"},
    {"role": "user", "content": "Q2"},
    {"role": "assistant", "content": ""},
    {"role": "user", "content": "Q3"},
    {"role": "assistant", "content": [{"type": "think", "think": "draft"}]},
    {"role": "user", "content": "Q4"},
    {"role": "assistant", "content": [{"type": "think", "think": "kept"}, {"type": "text", "text": "A4"}]},
]


class Config(dict):
    async def save_config_async(self):
        return True


def make(client, model=MODEL, host="local.invalid", cls=ProviderOpenAIOfficial):
    config = {"key": ["offline"], "model": model, "id": "local", "type": "openai_chat_completion",
              "api_base": f"https://{host}/v1", "modalities": ["text", "image", "tool_use"]}
    with patch.object(cls, "_create_http_client", return_value=client):
        return cls(config, {})


async def run():
    seen = []

    def receive(request):
        seen.append((json.loads(request.content), request.headers.copy()))
        return httpx.Response(200, json={
            "id": "offline", "model": MODEL, "created": 1, "object": "chat.completion",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "收到"}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive), trust_env=False) as client:
        provider = make(client)
        context = SimpleNamespace(get_all_providers=lambda: [provider])
        config = Config()
        a = "mock:GroupMessage:provider"
        b = "mock:FriendMessage:provider"

        async def send(rt, current=provider):
            event = message("继续")
            req = ProviderRequest(prompt="继续", session_id=a, contexts=deepcopy(BASE))
            runner = await start(rt, event, req, current)
            await finish_step(runner)
            rt.end_request_activity(event)
            return seen[-1][0]["messages"], req.contexts

        async with runtime(config, context) as rt:
            original, _ = await send(rt)
            check("header.default", seen[-1][1].get("x-opencode-session"), None)
            await apply_switch(config, rt, KEY, True)
            outgoing, history = await send(rt)
            answers = [m for m in outgoing if m["role"] == "assistant"]
            users = [m for m in outgoing if m["role"] == "user"]
            check("ds.empty", any(not m.get("content") and not m.get("tool_calls") for m in answers), False)
            check("ds.valid", [len(answers), "A1" in str(answers), "A4" in str(answers)], [2, True, True])
            check("ds.think", ["draft" in str(answers), "kept" in str(answers)], [False, True])
            check("ds.field", [m.get("reasoning_content") for m in answers], ["", "kept"])
            check("ds.users", [v in str(users) for v in ["Q1", "Q2", "Q3", "Q4", "继续"]], [True] * 5)
            check("ds.archive", history, BASE)

            async def wire(model, target=provider):
                payload = [
                    {"role": "user", "content": "去查一下"},
                    {"role": "assistant", "content": "回答", "reasoning_content": "known"},
                    {"role": "assistant", "content": None, "tool_calls": [
                        {"id": "one", "type": "function", "function": {"name": "lookup", "arguments": "{}"}},
                    ]},
                    {"role": "tool", "tool_call_id": "one", "content": "result"},
                ]
                await target.text_chat(contexts=payload, model=model, session_id=a)
                return seen[-1][0]["messages"]

            mixed = await wire(MODEL)
            check("ds.previous", mixed[1].get("reasoning_content"), "known")
            check("ds.tool", [mixed[2].get("reasoning_content"), mixed[2]["tool_calls"][0]["id"],
                              mixed[3]["tool_call_id"], mixed[3]["content"]], ["", "one", "one", "result"])
            check("ds.roles", ["reasoning_content" in mixed[i] for i in [0, 3]], [False, False])
            for model in ("deepseek-chat", "deepseek-reasoner", "local-chat"):
                other = await wire(model)
                check("ds." + model, "reasoning_content" in other[2], False)
            official = await wire("custom", make(client, "custom", "api.deepseek.com"))
            check("ds.official", official[2].get("reasoning_content"), "")
            groq = await wire(MODEL, make(client, cls=ProviderGroq))
            check("ds.subclass", any("reasoning_content" in m for m in groq), False)

            await apply_switch(config, rt, KEY, False)
            restored, _ = await send(rt)
            check("ds.disabled", restored, original)
            await apply_switch(config, rt, "provider_session_headers_enabled", True)
            await provider.text_chat("第一次", session_id=a)
            first = seen[-1][1]
            await provider.text_chat("第二次", session_id=b)
            second = seen[-1][1]
            await provider.text_chat("第三次", session_id=a)
            third = seen[-1][1]
            check("header.stable", [h.get("x-opencode-session") for h in (first, second, third)],
                  [expected(a), expected(b), expected(a)])
            check("header.private", all(a not in str(h) and b not in str(h) for h in (first, second)), True)
            check("header.ua", "AstrNa/1.8.6" in first.get("user-agent", ""), True)
            await provider.text_chat("摘要")
            check("header.aux", seen[-1][1].get("x-opencode-session"), "astrna-aux")
        await provider.text_chat("停止后", session_id=a)
        check("header.unload", seen[-1][1].get("x-opencode-session"), None)
        async with runtime({KEY: True}, context) as second_rt:
            again, _ = await send(second_rt)
            check("ds.reload", again, outgoing)
