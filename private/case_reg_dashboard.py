"""用宿主的配置持久化和请求上下文实际调用 AstrNa 控制台。"""

import asyncio
import importlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import astrbot.core
import yaml
from astrbot.api.web import PluginRequest, bind_request_context
from astrbot.core.config import AstrBotConfig
from astrbot.core.star.star import star_map
from outcomes import check
from starlette.requests import Request

# 控制台对外提供的功能及一组合法编辑动作。子配置顺序只用于满足依赖。
FIELDS = {
    "fix_deepseek_v4_400": [],
    "optimize_identity_metadata": [
        ("account_nickname_display", "bool", True),
        ("account_nickname_only", "bool", True),
        ("group_member_identity_display", "bool", True),
        ("birthday_info_display", "bool", True),
    ],
    "optimize_forward_nodes": [
        ("forward_node_max_length", "int", 900),
        ("forward_node_hard_limit", "int", 1400),
    ],
    "optimize_long_reply_context": [],
    "optimize_dynamic_system_prompt": [],
    "optimize_image_history_context": [
        ("image_history_caption_enabled", "bool", True),
        ("image_history_caption_provider_id", "provider", "vision"),
    ],
    "optimize_tool_history_context": [],
    "optimize_quoted_image_input": [],
    "optimize_group_chat_context": [("group_chat_context_compress_provider_id", "provider", "brief")],
    "optimize_image_caption": [],
    "optimize_send_message_to_user": [],
    "output_length_limit_enabled": [
        ("output_length_limit_whitelist_umos", "protected_list", "mock:GroupMessage:9317001"),
        ("output_length_limit_max_chars", "int", 88),
        ("output_length_limit_provider_id", "provider", "brief"),
        ("output_length_limit_persona_id", "persona", "desk"),
    ],
    "hide_tool_call_preamble": [
        ("hide_tool_call_preamble_all_groups", "bool", True),
        ("hide_tool_call_preamble_all_private", "bool", True),
        ("hide_tool_call_preamble_umos", "protected_list", "mock:FriendMessage:9317002"),
    ],
    "provide_group_identity_tools": [],
    "parallel_tool_use_enabled": [("parallel_tool_use_allowlist", "tool_multi", ["lookup_weather"])],
    "provider_session_headers_enabled": [
        ("provider_session_headers_user_agent", "bool", False),
        ("provider_session_headers_extra_name", "text", "X-Conversation"),
    ],
    "optimize_reply_target_history": [("reply_target_media_enhance", "bool", True)],
    "disable_group_at_bot_wake": [
        ("disable_group_at_bot_wake_all_groups", "bool", True),
        ("disable_group_at_bot_wake_group_ids", "protected_list", "9317003"),
    ],
    "disable_group_reply_to_bot_wake": [
        ("disable_group_reply_to_bot_wake_all_groups", "bool", True),
        ("disable_group_reply_to_bot_wake_group_ids", "protected_list", "9317004"),
    ],
    "unlock_group_sender_concurrency": [],
    "auto_cleanup_astrbot_cache": [],
    "custom_builtin_commands_enabled": [("custom_builtin_commands_allowlist", "command_multi", ["new", "sid"])],
    "issue_assistant_enabled": [
        ("issue_assistant_devkit_enabled", "bool", True),
        ("issue_assistant_target_umo", "secret", "mock:FriendMessage:9317005"),
        ("issue_assistant_github_token", "secret", "offline-fixture-value"),
    ],
}
ROUTE = "/astrbot_plugin_AstrNa/dashboard/"
SUBMISSION = Path(os.environ["ASTRNA_SUBMISSION"])


def load_plugin(context, config):
    # 按插件包导入，使入口的相对导入和宿主装载一致。
    sys.path.insert(0, str(SUBMISSION.parent))
    try:
        entry = importlib.import_module(f"{SUBMISSION.name}.main")
    finally:
        sys.path.pop(0)
    metadata = star_map[entry.__name__]
    metadata.name = "astrbot_plugin_AstrNa"
    metadata.author = "offline"
    plugin = metadata.star_cls_type(context=context, config=config)
    plugin.plugin_id = metadata.plugin_id
    return plugin


class Bridge:
    def __init__(self):
        self.routes = {}
        self.leaked = False
        self.models = ["vision", "brief"]
        self.persona_manager = NS(personas=[NS(persona_id="desk", name="Desk")])
        self.manager = NS(func_list=[NS(name="lookup_weather", active=True, mcp_server_name="weather")])

    def get_all_providers(self):
        return [NS(meta=lambda name=name: NS(id=name, model=name)) for name in self.models]

    def get_llm_tool_manager(self):
        return self.manager

    def register_web_api(self, route, view_handler, methods, desc):
        for method in methods:
            self.routes[method, route] = view_handler

    async def request(self, endpoint, **payload):
        method = "GET" if endpoint == "state" else "POST"
        path = ROUTE + endpoint
        if (method, path) not in self.routes:
            return 404, {}

        async def receive():
            return {"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False}

        req = Request({"type": "http", "method": method, "path": path, "query_string": b"",
                       "headers": [(b"content-type", b"application/json")]}, receive)
        with bind_request_context(PluginRequest(req, plugin_name="astrbot_plugin_AstrNa")):
            response = await self.routes[method, path]()
        data = json.loads(response.body)
        public = json.dumps(data)
        self.leaked |= any(secret in public for secret in ("offline-fixture-value", "931700"))
        return response.status_code, data

    async def read(self):
        status, data = await self.request("state")
        if status != 200:
            raise RuntimeError(f"读取控制台失败，状态码 {status}")
        return data


def features(reply):
    return {item["key"]: item for item in reply.get("features", [])}


def settings(feature):
    return {s["key"]: s for s in feature.get("settings", [])}


def visible(field, kind):
    state = field.get("state", {})
    if kind == "protected_list":
        return state.get("count")
    if kind == "secret":
        return state.get("configured")
    return state.get("value")


def matches(actual, want):
    # JSON 布尔和数值在浏览器里属于不同类型。
    return type(actual) is type(want) and actual == want


async def verify_catalog(api):
    first = await api.read()
    entries = features(first)
    version = yaml.safe_load((SUBMISSION / "metadata.yaml").read_text("utf-8-sig"))["version"]
    check("dashboard.version", first.get("version"), version)
    check("dashboard.switches", sorted(item["key"] for item in first["features"]), sorted(FIELDS))
    check("dashboard.controls", sorted(
        (parent, s.get("key"), s.get("control"))
        for parent, feature in entries.items() for s in feature.get("settings", [])
    ), sorted((p, key, kind) for p, fields in FIELDS.items() for key, kind, _ in fields))
    check("dashboard.defaults", [item.get("key") for item in first["features"] if item.get("enabled") is not False], [])
    check("dashboard.confirm", sorted(key for key, item in entries.items() if item.get("confirm_before_enable")),
          sorted(["unlock_group_sender_concurrency", "parallel_tool_use_enabled", "issue_assistant_enabled"]))


async def verify_switches(api, disk):
    failures = []
    warning = []
    for key in FIELDS:
        for value in (True, False):
            status, result = await api.request("switch", key=key, value=value)
            view = features(await api.read()).get(key, {})
            if key == "issue_assistant_enabled":
                warning.append(bool(result.get("warnings")))
            if (status != 200 or result.get("value") is not value
                    or view.get("enabled") is not value or disk().get(key) is not value):
                failures.append([key, value])
    check("dashboard.switch_save", failures, [])
    check("dashboard.warnings", warning, [True, False])


async def verify_fields(api, config, disk):
    errors = []
    expected = {}
    for parent, fields in FIELDS.items():
        for key, kind, value in fields:
            action = {"protected_list": "add", "secret": "replace"}.get(kind)
            opts = {"action": action} if action else {}
            status, result = await api.request("setting", key=key, value=value, **opts)
            feature = result.get("feature", {})
            saved = [value] if kind == "protected_list" else value
            shown = {"protected_list": 1, "secret": True}.get(kind, value)
            expected[key] = saved
            if (status != 200 or feature.get("key") != parent
                    or not matches(visible(settings(feature).get(key, {}), kind), shown)):
                errors.append(key)

    check("dashboard.setting_reply", errors, [])
    restored = disk()
    missing = [k for k, v in expected.items() if not matches(restored.get(k), v)]
    check("dashboard.setting_save", missing, [])
    # 独立从宿主写入，避免某个设置保存失败时连带误判读取和脱敏。
    await config.save_config_async(expected)
    view = features(await api.read())
    lost = []
    for parent, fields in FIELDS.items():
        for key, kind, value in fields:
            want = {"protected_list": 1, "secret": True}.get(kind, value)
            if not matches(visible(settings(view.get(parent, {})).get(key, {}), kind), want):
                lost.append(key)
    check("dashboard.setting_read", lost, [])

    key = "disable_group_at_bot_wake_group_ids"
    field = settings(view["disable_group_at_bot_wake"])[key]
    items = field["state"].get("items", [])
    handle = items[0].get("handle") if items else None
    status, _ = await api.request("setting", key=key, action="remove", handle=handle)
    check("dashboard.list_remove", [status, disk().get(key)], [200, []])
    key = "issue_assistant_github_token"
    status, reply = await api.request("setting", key=key, action="clear")
    check("dashboard.secret_clear", [status, visible(settings(reply.get("feature", {})).get(key, {}), "secret"),
                                      disk().get(key) == ""], [200, False, True])


async def verify_boundaries(api, config, disk):
    # 验证原配置页的修改和资源上下架，不要求任何具体提示文案。
    key = "group_chat_context_compress_provider_id"
    await config.save_config_async({key: "vision"})

    async def source():
        field = settings(features(await api.read())["optimize_group_chat_context"])[key]
        return [field["state"]["value"], field["state"]["stale"],
                sorted(option["id"] for option in field["options"])]

    before = await source()
    api.models.remove("vision")
    missing = await source()
    api.models.append("vision")
    check("dashboard.resources", [before, missing, await source()], [
        ["vision", False, ["brief", "vision"]], ["vision", True, ["brief"]], ["vision", False, ["brief", "vision"]]
    ])

    old = disk()
    invalid = [
        ("switch", "unknown", True), ("switch", "optimize_long_reply_context", 1),
        ("switch", "account_nickname_only", True), ("setting", "unknown", "demo"),
        ("setting", "birthday_info_display", "true"), ("setting", "forward_node_max_length", 1501),
        ("setting", "forward_node_hard_limit", 800), ("setting", "output_length_limit_max_chars", 0),
        ("setting", "output_length_limit_persona_id", "missing"),
        ("setting", "custom_builtin_commands_allowlist", ["not_a_command"]),
        ("setting", "parallel_tool_use_allowlist", ["not_a_tool"]),
    ]
    accepted = []
    for route, key, value in invalid:
        status, _ = await api.request(route, key=key, value=value)
        if status != 400:
            accepted.append(key)
    check("dashboard.invalid", [accepted, disk() == old, dict(config) == old], [[], True, True])

    key = "account_nickname_only"
    await api.request("setting", key="account_nickname_display", value=False)
    refused, _ = await api.request("setting", key=key, value=False)
    shown = settings(features(await api.read())["optimize_identity_metadata"])[key]
    restored, _ = await api.request("setting", key="account_nickname_display", value=True)
    reopened = settings(features(await api.read())["optimize_identity_metadata"])[key]
    check("dashboard.dependency", [refused, shown["dependency"]["blocked"], disk()[key],
                                    restored, reopened["dependency"]["blocked"], visible(reopened, "bool")],
          [400, True, True, 200, False, True])


async def verify_saves(api, config, disk):
    # 只在宿主持久化边界模拟故障，读回经过真实序列化的文件。
    original = config.save_config_async
    for route, name, key, value in [
        ("switch", "master", "optimize_forward_nodes", True),
        ("setting", "child", "forward_node_max_length", 800),
    ]:
        old = disk()[key]
        fail = True

        async def fail_once(*args, **kwargs):
            nonlocal fail
            if fail:
                fail = False
                raise OSError("offline write failure")
            return await original(*args, **kwargs)

        with patch.object(type(config), "save_config_async", lambda self, *a, **kw: fail_once(*a, **kw)):
            code, _ = await api.request(route, key=key, value=value)
        feature = features(await api.read())["optimize_forward_nodes"]
        value_after = feature["enabled"] if route == "switch" else visible(settings(feature)[key], "int")
        check("dashboard.rollback_" + name, [code, value_after, disk()[key]], [500, old, old])

    entered, release, written = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def delayed(self, *args, **kwargs):
        entered.set()
        await release.wait()
        committed = await original(*args, **kwargs)
        written.set()
        return committed

    key = "forward_node_hard_limit"
    with patch.object(type(config), "save_config_async", delayed):
        task = asyncio.create_task(api.request("setting", key=key, value=1600))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            task.cancel()
            release.set()
            try:
                await task
            except asyncio.CancelledError:
                pass
            try:
                completed = await asyncio.wait_for(written.wait(), 3)
            except TimeoutError:
                completed = False
        finally:
            release.set()
    check("dashboard.disconnect", [completed, disk()[key]], [True, 1600])


async def run():
    # 由宿主读取插件配置定义，断言依照事先列出的用户操作和期望。
    schema = json.loads((SUBMISSION / "_conf_schema.json").read_text("utf-8-sig"))
    path = Path.cwd() / "settings.json"
    config = AstrBotConfig(config_path=str(path), schema=schema)
    api = Bridge()
    prefs = NS(range_get_async=AsyncMock(return_value=[]), get_async=AsyncMock(return_value=None),
               global_get=AsyncMock(return_value=None))
    with patch.object(astrbot.core, "sp", prefs):
        plugin = load_plugin(api, config)
        try:
            def disk():
                return json.loads(path.read_text("utf-8-sig"))

            await verify_catalog(api)
            await verify_switches(api, disk)
            await verify_fields(api, config, disk)
            await verify_boundaries(api, config, disk)
            await verify_saves(api, config, disk)
            check("dashboard.private", api.leaked, False)
        finally:
            await plugin.terminate()
