"""使用宿主插件管理器，回放普通时间提醒插件的禁用、启用和热重载。"""

import os
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock

os.environ["ASTRBOT_RELOAD"] = "0"

from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star import star_manager as sm
from astrbot.core.star.plugin_service import PluginServiceRegistry
from astrbot.core.star.star_handler import EventType
from astrna.modules.dashboard_catalog import apply_switch
from chat import message, runtime
from outcomes import check

NAME = "clock_demo"
SWITCH = "optimize_dynamic_system_prompt"
PLUGIN = '''from astrbot.api.star import Star
from astrbot.api.event import filter


class ClockPlugin(Star):
    def __init__(self, context):
        self.context = context
        context.installed += 1
        self.generation = context.installed

    @filter.on_llm_request()
    async def apply_clock(self, event, req):
        value = event.get_extra("clock")
        self.context.calls.append((self.generation, value))
        req.system_prompt += f"\\nClock {self.generation} value {value}"
'''


class Settings(dict):
    async def save_config_async(self):
        return True

    async def global_get(self, key, default=None):
        return self.get(key, default)

    async def global_put(self, key, value):
        self[key] = value


class Context:
    def __init__(self):
        self.service = PluginServiceRegistry()
        self.installed = 0
        self.calls = []

    def get_registered_star(self, name):
        return next((s for s in sm.star_registry if s.name == name), None)

    def get_all_stars(self):
        return list(sm.star_registry)


async def install_demo(source=PLUGIN):
    plugin = Path.cwd() / "data" / "plugins" / NAME
    plugin.mkdir(parents=True)
    (plugin / "metadata.yaml").write_text(
        f"name: {NAME}\nauthor: Local\nversion: 1.0.0\ndesc: Clock fixture\n", encoding="utf-8"
    )
    (plugin / "main.py").write_text(source, encoding="utf-8")
    for key, path in (("data", plugin.parent.parent), ("data.plugins", plugin.parent)):
        package = ModuleType(key)
        package.__path__ = [str(path)]
        sys.modules[key] = package
    sys.modules["data"].plugins = sys.modules["data.plugins"]
    sm.sp = Settings(inactivated_plugins=[])
    sm.global_settings = AsyncMock(return_value={})
    sm.legacy_setting = AsyncMock(return_value=[])
    sm.sync_command_configs = AsyncMock()
    context = Context()
    mgr = sm.PluginManager(context, {})
    mgr.plugin_store_path = str(plugin.parent)
    mgr.reserved_plugin_path = str(Path.cwd() / "reserved")
    success, error = await mgr.load(specified_dir_name=NAME)
    if not success:
        raise RuntimeError(error)
    return context, mgr


async def run():
    context, mgr = await install_demo()
    config = Settings({SWITCH: True})
    async with runtime(config, context) as rt:
        async def ask(index):
            event = message("报时")
            event.set_extra("clock", f"T{index:03}")
            req = ProviderRequest(prompt="报时", system_prompt="BASE")
            try:
                await rt.sanitize_request(event, req)
                await call_event_hook(event, EventType.OnLLMRequestEvent, req)
            finally:
                rt.end_request_activity(event)
            parts = [part.get("text", "") if isinstance(part, dict) else part.text
                     for part in req.extra_user_content_parts or []]
            return req.system_prompt, "".join(parts)

        async def stage(name, times, move):
            for i in times:
                system, temporary = await ask(i)
            marker = f"T{i:03}"
            total = system + temporary
            observed, expected = [total.count("BASE"), total.count(marker)], [1, 1]
            if move is not None:
                observed.append(marker in temporary)
                expected.append(move)
            check(name, observed, expected)

        await stage("initial", range(1, 5), True)
        await mgr.turn_off_plugin(NAME)
        check("disabled", await ask(5), ("BASE", ""))
        await mgr.turn_on_plugin(NAME)
        await stage("enabled", [6], None)
        success, error = await mgr.reload(NAME)
        if not success:
            raise RuntimeError(error)
        await stage("reloaded", range(7, 12), True)
        await apply_switch(config, rt, SWITCH, False)
        await stage("switch-off", [12], False)
        await apply_switch(config, rt, SWITCH, True)
        await stage("switch-on", range(13, 18), True)
    expected = [(1, i) for i in range(1, 5)] + [(2, 6)] + [(3, i) for i in range(7, 18)]
    check("instances", context.calls, [(instance, f"T{i:03}") for instance, i in expected])
