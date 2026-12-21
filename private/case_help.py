"""用固定宿主真实 /help 入口，交替查看不同语言与会话配置下的帮助。"""

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot.builtin_stars.builtin_commands.commands import help as host
from astrbot.builtin_stars.builtin_commands.i18n import translate
from chat import message, runtime
from outcomes import check

CORE = "astrbot.builtin_stars.builtin_commands.main"


def entry(name, effective, enabled=True, module=CORE):
    return {"reserved": True, "enabled": enabled, "module_path": module, "handler_name": name,
                "effective_command": effective, "original_command": name, "description": "原始描述"}


async def run():
    rows = [
        entry("new_conv", "fresh"), entry("sandbox", "room"),
        entry("stop", "halt", enabled=False), entry("reset", "wipe"),
        entry("new_conv", "shadow", module="other.main"),
    ]

    def config(umo):
        kind = "sandbox" if umo.endswith(":501") else "none"
        return {"provider_settings": {"computer_use_runtime": kind}}

    async def language(umo):
        return "en-US" if umo.endswith(":501") else "zh-CN"

    ctx = SimpleNamespace(get_config=config, get_locale=language)
    settings = {"custom_builtin_commands_enabled": True,
                "custom_builtin_commands_allowlist": ["new", "sandbox", "stop", "help"]}
    command = host.HelpCommand(ctx)

    async def read(group):
        event = message("/help", group=group)
        try:
            await command.help(event)
        except TypeError as error:
            # 对旧版本，入口的不兼容须能与夹具初始化异常区别开。
            return {"exception": type(error).__name__}
        result = event.get_result()
        text = result.get_plain_text() if result else ""
        return {
            "names": sorted(re.findall(r"(?m)^\s*/([\w-]+)", text)),
            "translated": translate("command.new_conv", await language(event.unified_msg_origin)) in text,
        }

    with (patch.object(host.command_management, "list_commands", AsyncMock(return_value=rows)),
          patch.object(host, "get_dashboard_version", AsyncMock(return_value="offline")),
          patch.object(command, "_query_astrbot_notice", AsyncMock(return_value=""))):
        async with runtime(settings, ctx):
            for i, group in enumerate(("501", "502", "501")):
                expected = ["fresh", "room"] if group == "501" else ["fresh"]
                check(f"help.{i}", await read(group), {"names": expected, "translated": True})
        check("unloaded", await read("502"), {"names": ["fresh", "shadow", "wipe"], "translated": True})
