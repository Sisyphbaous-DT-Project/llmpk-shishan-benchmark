"""独立结果语义检查，不绑定错误提示措辞。"""

import asyncio

import httpx
import mcp.types


def run_tool(outputs):
    from test_parallel_tool_use import build_binding, fake_tool, call_bound, make_batch, result_payload
    binding, context, executor, _hooks, _manager = build_binding([fake_tool("local")])
    executor.outputs["local"] = outputs
    result = result_payload(call_bound(binding, context, make_batch(("local", {}))))["results"][0]
    assert executor.calls == [("local", {})], "必须执行获准工具，不能用拒绝调用冒充错误处理"
    return result


def test_error_with_body_remains_error():
    result = run_tool([mcp.types.CallToolResult(
        content=[mcp.types.TextContent(type="text", text="failure-body")], isError=True,
    )])
    assert result["ok"] is False
    success = run_tool([mcp.types.CallToolResult(
        content=[mcp.types.TextContent(type="text", text="success-body")], isError=False,
    )])
    assert success["ok"] is True
    assert "success-body" in success["result"]


def test_no_usable_tool_content_is_not_success():
    result = run_tool([mcp.types.CallToolResult(content=[])])
    assert result["ok"] is False


def test_stream_session_across_anext_tasks():
    from astrna.modules.provider_session_headers import ProviderSessionHeadersModule
    observed = []

    def capture(request):
        observed.append(request.headers.get("x-opencode-session"))
        return httpx.Response(200, json={})

    class Provider:
        def __init__(self, client):
            self._http_client = client

        async def text_chat_stream(self, prompt=None, session_id=None):
            for _ in range(3):
                yield await self._http_client.get("http://local.invalid/stream")

    module = ProviderSessionHeadersModule(plugin_version="1.6.3")

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as client:
            provider = Provider(client)
            module.install()
            module.ensure_provider_hooked(provider)
            stream = provider.text_chat_stream("message", session_id="stream-session")
            try:
                for _ in range(3):
                    await asyncio.create_task(anext(stream))
            finally:
                await stream.aclose()
                module.terminate()
        assert observed == [module.build_session_id("stream-session")] * 3

    asyncio.run(scenario())
