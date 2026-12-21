"""读取真实设置目录，检查依赖、冲突、重新载入和恢复提交。"""

from types import SimpleNamespace

from astrna.modules.dashboard_settings import apply_setting, build_feature_settings
from browser import run_dom
from chat import runtime
from outcomes import check

PARENT = "optimize_image_history_context"
KEY = "image_history_caption_provider_id"


class Config(dict):
    def __init__(self, value, enabled):
        super().__init__({PARENT: False, KEY: value, "image_history_caption_enabled": enabled})
        self.writes = []

    async def save_config_async(self):
        self.writes.append(self[KEY])
        return True


async def run():
    models = [SimpleNamespace(meta=lambda key=k: SimpleNamespace(id=key, model="vision"))
              for k in ("alpha", "bravo", "charlie")]
    context = SimpleNamespace(get_all_providers=lambda: models)

    def field(config):
        return next(x for x in build_feature_settings(config, PARENT, context) if x["key"] == KEY)

    payload = {"key": KEY, "value": "bravo"}
    locked, opened, edited = Config("alpha", False), Config("alpha", True), Config("charlie", True)
    ui = {"locked": field(locked), "opened": field(opened), "edited": field(edited)}
    for case, config, expected in [("blocked", locked, []), ("allowed", opened, ["bravo"])]:
        async with runtime(config, context) as rt:
            rejected = False
            try:
                result = await apply_setting(config, rt, context, dict(payload))
            except ValueError:
                rejected = True
            check("server." + case, [rejected, config.writes, config[KEY]],
                  [case == "blocked", expected, "alpha" if not expected else "bravo"])
            if case == "allowed" and not rejected:
                ui["reply"] = result
    if "reply" in ui:
        run_dom("select", ui)
