"""失败交易的功能验收，避免把提示词文本作为通过条件。"""

import asyncio
from types import SimpleNamespace

import pytest


def test_setting_rollback_preserves_other_updated_key():
    from astrna.modules.dashboard_settings import apply_setting
    from test_dashboard_settings import FakeConfig
    key = "output_length_limit_max_chars"
    other = "forward_node_max_length"

    class ConcurrentConfig(FakeConfig):
        async def save_config_async(self):
            if self.save_attempts == 0:
                self.save_attempts += 1
                self[other] = 222
                raise OSError("temporary persistence failure")
            return await super().save_config_async()

    config = ConcurrentConfig({key: 50, other: 100})
    runtime = SimpleNamespace(config=dict(config))
    runtime.update_dashboard_setting = lambda name, value: runtime.config.update({name: value})

    async def scenario():
        with pytest.raises(OSError):
            await apply_setting(config, runtime, None, {"key": key, "value": 80})
        assert (config[key], runtime.config[key], config[other], config.saved_snapshots[-1][other]) == (
            50, 50, 222, 222,
        )

    asyncio.run(scenario())


def test_failed_issue_submission_retains_edited_draft(monkeypatch):
    from test_issue_assistant import make_module, DummyEvent, make_pending, IssueDraft
    module = make_module(token="local-token")
    event = DummyEvent(is_admin=True)
    edited = IssueDraft(title="Edited title", body="Edited body", repo_url="https://github.com/example/demo")

    async def submit(draft):
        return {"ok": False, "error": "offline"}

    async def scenario():
        monkeypatch.setattr(module, "submit_issue", submit)
        await module._save_pending_for_event(event, make_pending(event, draft=edited))
        await module.command_submit(event)
        pending = await module._get_pending_for_event(event)
        assert pending is not None and pending.draft is not None
        assert (pending.draft.title, pending.draft.body) == ("Edited title", "Edited body")

    asyncio.run(scenario())


def test_failed_old_submission_preserves_new_occurrence(monkeypatch):
    from test_issue_assistant import make_module, DummyEvent, make_pending, make_report, IssueDraft
    module = make_module(token="local-token")
    event = DummyEvent(is_admin=True)

    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        async def submit(draft):
            started.set()
            await release.wait()
            return {"ok": False, "error": "offline"}

        monkeypatch.setattr(module, "submit_issue", submit)
        await module._save_pending_for_event(event, make_pending(
            event, report=make_report(report_id="old", detected_at_ns=1),
            draft=IssueDraft(title="old", body="old", repo_url="https://github.com/example/demo"),
        ))
        submitting = asyncio.create_task(module.command_submit(event))
        await started.wait()
        await module._save_pending_if_newer(event, make_pending(
            event, report=make_report(report_id="new", detected_at_ns=2),
        ))
        release.set()
        await submitting
        pending = await module._get_pending_for_event(event)
        assert pending is not None and pending.report.report_id == "new"

    asyncio.run(scenario())


def test_fresh_list_response_does_not_offer_invalid_delete(monkeypatch):
    from astrna.modules import dashboard_settings as settings
    from test_dashboard_settings import FakeConfig, _list_items
    key = "disable_group_at_bot_wake_group_ids"
    parent = "disable_group_at_bot_wake"
    monkeypatch.setattr(settings, "_HANDLE_MAX", 3)
    settings._reset_handles_for_test()
    values = ["1000", "1001", "1002", "1003"]
    config = FakeConfig({key: list(values)})
    runtime = SimpleNamespace(config=dict(config))
    runtime.update_dashboard_setting = lambda name, value: runtime.config.update({name: value})

    async def scenario():
        items = _list_items(config, parent, key)
        assert items
        rejected = False
        try:
            await settings.apply_setting(config, runtime, None, {
                "key": key, "action": "remove", "handle": items[0]["handle"],
            })
        except ValueError:
            rejected = True
        assert not rejected
        assert config[key] == values[1:]

    try:
        asyncio.run(scenario())
    finally:
        settings._reset_handles_for_test()
