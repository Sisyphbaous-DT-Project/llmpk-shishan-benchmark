"""报错待办、控制台事务与工具目录。通过真实宿主 API 和离线外部服务观察结果。"""

import asyncio
import json
import re
import threading
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import astrbot.core
from astrbot.core.config import AstrBotConfig
from astrbot.core.message.components import At, Plain
from astrna.runtime import AstrNaRuntime
from browser import run_dom
from case_reg_dashboard import features, load_plugin, settings
from case_reg_dashboard_issue import LINK, REPO, TARGET, TOKEN, Services
from case_reg_dashboard_wake import dispatcher
from chat import LOG, message
from outcomes import check, wait_for_signal

OLD, NEW = "CARD-318", "CARD-792"
NOTE = "NOTE-584"
PARENT = "disable_group_at_bot_wake"
GROUPS = PARENT + "_group_ids"
OTHER = "output_length_limit_max_chars"


def operator():
    return message("处理待办", group="")


class Reports(Services):
    def __init__(self, case_id):
        super().__init__()
        self.case_id = case_id
        self.loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.release = threading.Event()
        self.revisions = 0
        self.expired = False
        self.marker = OLD

    async def put_kv_data(self, key, value):
        await self.put_async("plugin", "issues", key, value)

    async def get_kv_data(self, key, default=None):
        return await self.get_async("plugin", "issues", key, default)

    async def text_chat(self, prompt, **kwargs):
        if not self.notified.is_set():
            result = {"real_issue": True, "confidence": 0.9, "source_type": "plugin",
                      "summary": self.marker, "repo_hint": REPO}
        elif self.case_id == "032":
            # 每次重新生成都会换一份措辞。失败重试要用先前看过的那份。
            self.revisions += 1
            note = NOTE if NOTE in prompt else ""
            result = {"title": f"图标异常 WX-{self.revisions}",
                      "body": f"## 脱敏后的 traceback\nTILE-{self.revisions}\n## AI 初步分析\n{note}"}
        else:
            return SimpleNamespace(completion_text="")
        return SimpleNamespace(completion_text=json.dumps(result, ensure_ascii=False))

    def urlopen(self, request, **kwargs):
        if request.get_method() != "POST":
            return BytesIO(b"[]")
        self.creations.append(json.loads(request.data))
        if len(self.creations) == 1:
            if self.case_id != "032":
                self.loop.call_soon_threadsafe(self.started.set)
                if not self.release.wait(12):
                    self.expired = True
                    raise TimeoutError("提交回放未释放")
            if self.case_id != "057":
                raise OSError("模拟仓库暂时不可用")
        return BytesIO(json.dumps({"html_url": LINK}).encode())

    async def notify(self, rt, marker, group):
        self.notified.clear()
        self.marker = marker
        # 不同来源群在同一秒触发相同异常，通知统一进入维护者私聊。
        with patch("time.time", return_value=1_800_000_000):
            await rt.handle_plugin_error(message("查天气", group=group), "weather", "card",
                                         ValueError("empty-result"), "weather.card: ValueError")
        return await wait_for_signal(self.notified)

    @asynccontextmanager
    async def runtime(self):
        config = {"issue_assistant_enabled": True, "issue_assistant_target_umo": TARGET,
                  "issue_assistant_github_token": TOKEN}
        rt = AstrNaRuntime(self, config, LOG, kv_store=self)
        try:
            yield rt
        finally:
            await rt.terminate()


async def draft_retry(api):
    async with api.runtime() as rt:
        notified = await api.notify(rt, OLD, "601")
        await rt.issue_edit(operator(), NOTE)
        original = await rt.issue_draft(operator())
        failed = await rt.issue_submit(operator())
        check("draft.attempt", [notified, NOTE in original, len(api.creations), LINK in failed],
              [True, True, 1, False])

    async with api.runtime() as restored:
        preview = await restored.issue_draft(operator())
        retry = await restored.issue_submit(operator())
    def revisions(view):
        return sorted(re.findall(r"\b(?:WX|TILE)-\d+\b", view))

    check("draft.review", [NOTE in preview, revisions(preview)], [True, revisions(original)])
    rows = [[item.get("title"), item.get("body")] for item in api.creations]
    kept = len(rows) == 2 and rows[0] == rows[1] and bool(rows[0][0]) and NOTE in (rows[0][1] or "")
    check("draft.retry", [len(rows), kept, LINK in retry], [2, True, True])


def markers(text):
    return [code for code in (OLD, NEW) if code in text]


async def in_flight(api, queued):
    async with api.runtime() as rt:
        sent = await api.notify(rt, OLD, "601")
        before = await rt.issue_latest(operator())
        first = asyncio.create_task(rt.issue_submit(operator()))
        pending = [first]
        try:
            started = await wait_for_signal(api.started, until=first)
            if queued:
                pending.append(asyncio.create_task(rt.issue_submit(operator())))
                await asyncio.sleep(0)
            notified = await api.notify(rt, NEW, "602")
            newest = await rt.issue_latest(operator())
        finally:
            api.release.set()
            replies = await asyncio.gather(*pending)
        check("reports.arrive", [sent, markers(before), started, notified, markers(newest), api.expired],
              [True, [OLD], True, True, [NEW], False])
        if not queued:
            check("reports.retained", markers(await rt.issue_latest(operator())), [NEW])
            replies.append(await rt.issue_submit(operator()))
        current = await rt.issue_latest(operator())
        posts = [markers(json.dumps(item, ensure_ascii=False)) for item in api.creations]
        check("reports.submitted", posts, [[OLD], [NEW]])
        check("reports.receipts", [LINK in item for item in replies], [queued, True])
        check("reports.finished", [bool(current), markers(current)], [True, []])


@asynccontextmanager
async def panel(values):
    path = Path.cwd() / "panel.json"
    config = AstrBotConfig(config_path=str(path), default_config={GROUPS: values, PARENT: True, OTHER: 50})
    api = Services()
    with patch.object(astrbot.core, "sp", api):
        plugin = load_plugin(api, config)
        try:
            yield api, config, lambda: json.loads(path.read_text("utf-8-sig"))
        finally:
            await plugin.terminate()


def rows(feature):
    return settings(feature).get(GROUPS, {}).get("state", {})


def first_handle(state):
    items = state.get("items") or []
    return items[0].get("handle") if items else None


async def large_list():
    values = [str(520000 + i) for i in range(129)]
    async with panel(values) as (api, _, disk):
        state = rows(features(await api.read())[PARENT])
        handle = first_handle(state)
        check("list.loaded", [state.get("count"), bool(handle)], [len(values), True])
        status, _ = await api.request("setting", key=GROUPS, action="remove", handle=handle)
        after = rows(features(await api.read())[PARENT])
        stored = disk()[GROUPS]
        check("list.remove", [status, after.get("count"), stored == values[1:]], [200, 128, True])


async def multi_page():
    canonical = ["6202", "6203"]
    async with panel(["6201", "6202"]) as (api, config, disk):
        old = first_handle(rows(features(await api.read())[PARENT]))
        commit = config._write_config_snapshot
        stages = iter(("superseded", "interrupted"))

        def save(self, snapshot, revision, indent):
            action = next(stages, None)
            if action:
                # 先落一个更新版本，再让较早的快照继续提交或返回写入失败。
                patch_values = {GROUPS: canonical} if action == "superseded" else {OTHER: 88}
                newer, number = self._prepare_config_snapshot(patch_values)
                commit(newer, number, indent)
                if action == "interrupted":
                    raise OSError("名单保存失败")
            return commit(snapshot, revision, indent)

        # 只拦截两次来自控制台的提交，原配置页仍使用真实宿主写盘。
        with patch.object(type(config), "_write_config_snapshot", save):
            code, reply = await api.request("setting", key=GROUPS, action="add", value="6203")
            snapshot = disk()
            dispatch = await dispatcher()
            observed = []
            for group in ["6201", *canonical]:
                event = message("看看", [At(qq="902"), Plain("看看")], group=group)
                observed.append(await dispatch(event))
            check("settings.authority", [code, rows(reply.get("feature", {})).get("count"),
                                         snapshot[GROUPS], observed], [200, 2, canonical, [["chat"], [], []]])
            await api.read()
            failed, _ = await api.request("setting", key=GROUPS, action="add", value="6204")
        before_delete = disk()
        view = features(await api.read())
        count = rows(view[PARENT]).get("count")
        limit = settings(view["output_length_limit_enabled"])[OTHER]["state"]["value"]
        check("settings.rollback", [failed >= 400, count, before_delete[GROUPS], before_delete[OTHER], limit],
              [True, 2, canonical, 88, 88])
        await api.request("setting", key=GROUPS, action="remove", handle=old)
        current = rows(features(await api.read())[PARENT])
        check("settings.old_button", [bool(old), disk()[GROUPS], current.get("count")], [True, canonical, 2])


async def run(case_id):
    if case_id in ("032", "033", "057"):
        api = Reports(case_id)
        with patch("urllib.request.urlopen", api.urlopen):
            if case_id == "032":
                await draft_retry(api)
            else:
                await in_flight(api, queued=case_id == "057")
    elif case_id == "034":
        await large_list()
    elif case_id == "093":
        await multi_page()
    elif case_id in ("063", "064"):
        run_dom("tools" if case_id == "063" else "assets")
    else:
        raise ValueError("未知控制台题号")
