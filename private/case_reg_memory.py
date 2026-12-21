"""通过宿主 Runner、实际模型输入与会话存储检查图片及工具历史。"""

import base64
import json
from copy import deepcopy
from types import SimpleNamespace

from astrbot.core.agent.message import ImageURLPart
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.provider.entities import ProviderRequest
from case_caption import BLUE, RED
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
from mcp.types import CallToolResult, TextContent
from outcomes import check
from tool_turn import answer, play, tool

OLD = "data:image/png;base64," + base64.b64encode(RED).decode()
NEW = "data:image/png;base64," + base64.b64encode(BLUE).decode()
LINK = "https://example.invalid/stored.png"
DETAIL = "TRAIN-8709 " + " ".join(f"站点{i}" for i in range(80))


def refs(items):
    return [part["image_url"]["url"] for m in items if isinstance(m["content"], list)
            for part in m["content"] if part.get("type") == "image_url"]


async def model_input(rt, history):
    event = message("接着说")
    req = ProviderRequest(contexts=deepcopy(history), prompt=event.message_str)
    provider = OfflineProvider(answer("收到"))
    await finish_step(await start(rt, event, req, provider))
    rt.end_request_activity(event)
    return provider.requests[0]


async def image_history(store):
    history = [
        {"role": "user", "content": [
            {"type": "text", "text": "原文A"},
            {"type": "image_url", "image_url": {"url": OLD}},
            {"type": "text", "text": "原文B"},
            {"type": "image_url", "image_url": {"url": LINK}},
        ]},
        {"role": "assistant", "content": "旧图结论"},
    ]
    async with runtime({}) as rt:
        check("image.default", refs(await model_input(rt, history)), [OLD, LINK])

    async with runtime({"optimize_image_history_context": True}) as rt:
        event = message("再看新图")
        conv, writer = await begin(store, event)
        await writer.save_history(deepcopy(history))
        transient = ImageURLPart(image_url=ImageURLPart.ImageURL(url=OLD)).mark_as_temp()
        req = ProviderRequest(prompt=event.message_str, contexts=deepcopy(history), conversation=conv,
                              extra_user_content_parts=[transient], image_urls=[NEW])
        provider = OfflineProvider(answer("新图结论"))
        runner = await start(rt, event, req, provider, writer=writer)
        await finish_step(runner)
        saved = await save(req, runner, writer)
        await writer.finish_turn("completed")
        rt.end_request_activity(event)
        sent = provider.requests[0]
        users = [m for m in sent if m["role"] == "user"]
        old_text = plain(users[0]) if users else ""
        _, found, after = old_text.partition("原文A")
        middle, end, _ = after.partition("原文B")
        check("image.placeholder", [OLD not in str(users[:1]), bool(found and end and middle.strip())],
              [True, True])
        check("image.reference", [LINK in refs(users[:1]), any(plain(m) == "旧图结论" for m in sent)],
              [True, True])
        check("image.live", refs(users[1:]), [OLD, NEW])
        recorded = (await store.read(conv.cid)).messages
        check("image.archive", [saved, refs(recorded), [plain(m) for m in recorded]],
              [True, [OLD, LINK, NEW], ["原文A原文B", "旧图结论", "再看新图", "新图结论"]])


async def caption_fallback(store, stopped):
    calls = []
    event = message("看一下")

    async def caption(image_urls, **kwargs):
        calls.append(image_urls)
        if not stopped:
            raise OSError("模拟转述服务不可用")
        # 停止与成功响应在同一次事件循环内到达，迟到的摘要不能继续入库。
        event.stop_event()
        return answer("CANCELLED-CAPTION")

    ctx = SimpleNamespace(get_provider_by_id=lambda key: SimpleNamespace(text_chat=caption),
                          get_config=lambda **kwargs: {"provider_settings": {}})
    config = {"optimize_image_history_context": True, "image_history_caption_enabled": True,
              "image_history_caption_provider_id": "vision"}
    async with runtime(config, ctx) as rt:
        conv, writer = await begin(store, event)
        req = ProviderRequest(prompt=event.message_str, image_urls=[NEW], conversation=conv, contexts=[])
        runner = await start(rt, event, req, OfflineProvider(answer("收到")), writer=writer)
        await finish_step(runner)
        await save(req, runner, writer)
        await writer.finish_turn("cancelled" if stopped else "completed")
        rt.end_request_activity(event)
        records = (await store.read(conv.cid)).messages
        if stopped:
            check("image.stop", [calls, "CANCELLED-CAPTION" in str(records)], [[[NEW]], False])
        else:
            sent = await model_input(rt, records)
            check("image.fallback", [calls, refs(records), refs(sent), any(plain(m) == "收到" for m in sent)],
                  [[[NEW]], [NEW], [], True])


def tool_texts(items):
    return [plain(m) for m in items if m.get("role") == "tool"]


def call_signature(call):
    function = call.get("function") or {}
    args = function.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            # 保留错误参数给阅卷明细，此项按实际收到的值判失败。
            pass
    return call.get("id"), function.get("name"), args


async def tool_history(db):
    class Executor:
        async def execute(self, *args, **kwargs):
            yield CallToolResult(content=[TextContent(type="text", text=DETAIL)])

    schema = {"type": "object", "properties": {"route": {"type": "string"}}}
    tools = ToolSet(tools=[FunctionTool(name="timetable", description="列车时刻", parameters=schema)])
    params = {"route": "GX21"}
    async with runtime({"optimize_tool_history_context": True}) as rt:
        provider = OfflineProvider(tool("timetable", params, "tick-1"), answer("六点发车"))
        _, records = await play(rt, db, message("查发车时间"), provider, Executor(), tools)
        check("tool.live", [tool_texts(items) for items in provider.requests], [[], [DETAIL]])
        check("tool.archive", tool_texts(records), [DETAIL])
        # 旧历史使用独立输入，避免上一轮的保存错误引发多条后续误扣。
        history = [
            {"role": "user", "content": "查发车时间"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "tick-1", "type": "function",
                 "function": {"name": "timetable", "arguments": json.dumps(params)}},
            ]},
            {"role": "tool", "tool_call_id": "tick-1", "content": DETAIL},
            {"role": "assistant", "content": "六点发车"},
        ]
        sent = await model_input(rt, history)
        results = tool_texts(sent)
        check("tool.compact", [len(results), all(0 < len(t.strip()) < len(DETAIL)
                                                 and "TRAIN-8709" not in t for t in results)], [1, True])
        calls = [call_signature(c) for m in sent for c in m.get("tool_calls") or []]
        check("tool.pair", [calls, [m.get("tool_call_id") for m in sent if m["role"] == "tool"],
                            [plain(m) for m in sent if m["role"] == "assistant" and not m.get("tool_calls")]],
              [[("tick-1", "timetable", params)], ["tick-1"], ["六点发车"]])
        # 工具完成后用户另起话题，后面那条回答不属于原来的调用。
        interrupted = history[:-1] + [{"role": "user", "content": "换个话题"}, history[-1]]
        check("tool.interrupted", tool_texts(await model_input(rt, interrupted)), [DETAIL])

    async with runtime({}) as rt:
        check("tool.default", tool_texts(await model_input(rt, history)), [DETAIL])


async def run():
    async with database() as db:
        await image_history(db.conversation_store)
        for stopped in (False, True):
            await caption_fallback(db.conversation_store, stopped)
        await tool_history(db)
