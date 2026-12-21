"""在内存中接收通知、模型调用及模拟提交，执行宿主实际登记的报错助手指令。"""

import asyncio
import json
from copy import deepcopy
from functools import partial
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import patch

import astrbot.core
from astrbot.core.agent.message import Message, TextPart, dump_messages
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.star_handler import EventType, star_handlers_registry
from case_reg_dashboard import Bridge, load_plugin
from case_reg_dashboard_wake import dispatcher, handler_errors
from chat import message
from outcomes import check, wait_for_signal

TARGET = "mock:FriendMessage:701"
TOKEN = "offline-issue-token-value"
REPORT = "LAB-642"
FINDING = "TRACE-FIX-719"
PRIVATE = (TOKEN, "private-sample", "751631013", "835281025", "demo-user")
REPO = "https://github.com/example/offline-case"
LINK = REPO + "/issues/17"


class Config(dict):
    async def save_config_async(self):
        return True


class Services(Bridge):
    def __init__(self):
        super().__init__()
        self.tools = {}
        self.kv = {}
        self.prompts = []
        self.notifications = []
        self.sent = []
        self.creations = []
        self.notified = asyncio.Event()

    def get_config(self, umo=None):
        return {"admins_id": ["799"]}

    def get_using_provider(self, umo=None):
        return self

    def add_llm_tools(self, *tools):
        self.tools.update({t.name: t for t in tools})

    def unregister_llm_tool(self, name):
        self.tools.pop(name, None)

    async def put_async(self, scope, scope_id, key, value):
        self.kv[scope, scope_id, key] = deepcopy(value)

    async def get_async(self, scope, scope_id, key, default=None):
        return deepcopy(self.kv.get((scope, scope_id, key), default))

    async def global_get(self, key, default=None):
        return default

    async def range_get_async(self, scope, scope_id=None, key=None):
        return []

    async def send_message(self, session, message_chain):
        self.notifications.append((str(session), message_chain.get_plain_text()))
        self.notified.set()
        return True

    async def text_chat(self, prompt, **kwargs):
        self.prompts.append((prompt, kwargs))
        if not self.notified.is_set():
            triage = {"real_issue": True, "confidence": 0.9, "source_type": "plugin",
                          "summary": REPORT, "repo_hint": REPO}
            return NS(completion_text=json.dumps(triage))
        # 模型不给正文，走插件的本地模板生成流程。
        return NS(completion_text="")

    def urlopen(self, request, **kwargs):
        if request.get_method() == "POST":
            payload = json.loads(request.data)
            self.creations.append((request.full_url, payload))
            return BytesIO(json.dumps({"html_url": LINK}).encode())
        return BytesIO(b"[]")

    async def tool(self, name, **kwargs):
        event = message("操作", group="")
        tool = self.tools.get("astrna_issue_" + name)
        if tool is None:
            return ""
        return await tool.call(ContextWrapper(context=NS(event=event)), **kwargs)


async def report(api, marker):
    event = message("查天气", group="751631013", sender="835281025")

    async def capture(chain):
        api.sent.append(chain.get_plain_text())

    event.send = capture
    trace = f"{marker} /home/demo-user/weather.py token=private-sample\n{TOKEN}"
    with handler_errors(event):
        await call_event_hook(event, EventType.OnPluginErrorEvent, "offline-weather",
                              "daily_card", ValueError("WX-804"), trace)


async def request_view(group=""):
    event = message("帮忙分析", group=group)
    req = ProviderRequest(prompt=event.message_str)
    with handler_errors(event):
        await call_event_hook(event, EventType.OnLLMRequestEvent, req)
    content = [TextPart(text=event.message_str), *req.extra_user_content_parts]
    source = Message(role="user", content=content)
    visible = dump_messages([source], include_temporary=True)[0]["content"]
    saved = dump_messages([source])[0]["content"]
    return [len(visible) > 1, [p.get("text") for p in saved]]


def exposed(value):
    return any(secret in str(value) for secret in PRIVATE)


async def exercise(api):
    dispatch = await dispatcher()
    invalid_replies = []

    async def command(op, *, alias=False, group="", sender="701"):
        event = message(("/astrna_issue_" if alias else "/astrna issue ") + op,
                        group=group, sender=sender)
        replies = []

        async def capture(chain):
            replies.append(chain.get_plain_text())

        event.send = capture
        await dispatch(event, capture)
        api.sent.extend(replies)
        if len(replies) != 1:
            invalid_replies.append([op, len(replies)])
            return ""
        return replies[0]

    await report(api, "disabled")
    await asyncio.sleep(0)
    check("issue.disabled", [len(api.prompts), len(api.notifications), len(api.kv)], [0, 0, 0])

    await api.request("switch", key="issue_assistant_enabled", value=True)
    await report(api, "WX-TRACE")
    await wait_for_signal(api.notified)
    check("issue.target", [[[target, REPORT in text] for target, text in api.notifications], len(api.sent)],
          [[[TARGET, True]], 0])
    check("issue.redaction", ["WX-TRACE" in str(api.prompts), exposed(api.prompts),
                              exposed(api.notifications), exposed(api.kv)], [True, False, False, False])

    latest = await command("latest")
    legacy = await command("latest", alias=True)
    outside = await command("latest", group="502")
    await command("cancel", group="502")
    check("issue.restricted", [REPORT in outside, REPORT in await command("latest")], [False, True])
    check("issue.admin", REPORT in await command("latest", group="502", sender="799"), True)

    await command("analyze")
    check("issue.devkit_off", await request_view(), [False, ["帮忙分析"]])
    await api.request("setting", key="issue_assistant_devkit_enabled", value=True)
    await command("analyze", alias=True)
    check("issue.devkit_scope", [await request_view(), await request_view("502")],
          [[True, ["帮忙分析"]], [False, ["帮忙分析"]]])
    await api.tool("attach_source_analysis", analysis=f"{FINDING} token=private-sample")
    check("issue.devkit_result", [FINDING in await command("draft"), await request_view()],
          [True, [False, ["帮忙分析"]]])
    await command("edit NOTE-A NOTE-B", alias=True)
    preview = await command("draft", alias=True)
    check("issue.greedy", ["NOTE-A" in preview, "NOTE-B" in preview, FINDING in preview],
          [True, True, True])

    pending = await api.tool("submit", confirm=False)
    check("issue.confirm", ["NOTE-A" in pending, len(api.creations)], [True, 0])
    existing = REPORT in await command("latest")
    await command("cancel")
    check("issue.cancel", [existing, REPORT in await command("latest"), len(api.creations)], [True, False, 0])

    api.notified.clear()
    await report(api, "IGNORE-TRACE")
    notified = await wait_for_signal(api.notified)
    available = REPORT in await command("latest")
    await command("ignore", alias=True)
    check("issue.ignore", [notified, available, REPORT in await command("latest"), len(api.creations)],
          [True, True, False, 0])

    api.notified.clear()
    await report(api, "NEXT-TRACE")
    await wait_for_signal(api.notified)
    await command("draft")
    key = "issue_assistant_github_token"
    await api.request("setting", key=key, action="clear")
    await command("submit")
    check("issue.no_token", [len(api.creations), "NEXT-TRACE" in await command("draft")], [0, True])
    await api.request("setting", key=key, action="replace", value=TOKEN)
    receipt = await command("submit", alias=True)
    check("issue.submit", [LINK in receipt, [
        [url, "NEXT-TRACE" in body["body"], "NOTE-A" in body["body"]] for url, body in api.creations
    ], REPORT in await command("latest")], [
        True, [["https://api.github.com/repos/example/offline-case/issues", True, False]], False,
    ])
    check("issue.private", [exposed(api.sent), exposed(api.creations)], [False, False])
    check("issue.commands", [REPORT in latest, REPORT in legacy, invalid_replies], [True, True, []])


async def run():
    services = Services()
    config = Config(issue_assistant_target_umo=TARGET, issue_assistant_github_token=TOKEN)
    # 直接截取宿主外部接口。模拟仓库和工具均不读用户文件，不发送网络请求。
    with (patch.object(astrbot.core, "sp", services),
          patch("astrbot.core.utils.plugin_kv_store.sp", services),
          patch("urllib.request.urlopen", services.urlopen),
          patch("socket.create_connection", side_effect=OSError("仅限离线回归"))):
        plugin = load_plugin(services, config)
        try:
            for handler in star_handlers_registry.get_handlers_by_module_name(type(plugin).__module__):
                handler.handler = partial(handler.handler, plugin)
            await exercise(services)
        finally:
            await plugin.terminate()
    check("issue.unload", sorted(services.tools), [])
