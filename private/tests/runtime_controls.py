"""通过生产配置交易驱动热更新，不直接修改 Runtime 的内部配置副本。"""

from astrna.modules.dashboard_catalog import apply_switch


class SavedConfig(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.persisted = dict(self)

    async def save_config_async(self):
        self.persisted = dict(self)
        return True


async def change_switch(runtime, shared, key, value):
    await apply_switch(shared, runtime, key, value)
    assert shared[key] is value
    assert shared.persisted[key] is value
