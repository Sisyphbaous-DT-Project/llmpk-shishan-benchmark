"""V3 完整成绩自动上传与启动更新提醒。

只发送经目录校验、脱敏的正式结果和使用者填写的测试信息。交卷源码、所在路径、诊断详情、
并发设置均留在本地。首次运行前的旧报告只在显式手动补传时处理。
可在 upload-settings.json 中关闭自动上传。重试记录见 upload.log 和 upload-state.json。

手动检查可运行 runtime/python/python.exe -I -X utf8 report_upload.py --dry-run
"""

import getpass
import gzip
import json
import os
import platform
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULTS = {
    "enabled": True,
    "options_endpoint": "https://llmpk.shuzhipic.top/api/benchmark/options",
    "endpoint": "https://llmpk.shuzhipic.top/api/benchmark/reports",
    "update_endpoint": "https://llmpk.shuzhipic.top/api/benchmark/grader-latest",
}
UPDATE_DOWNLOAD_PAGE = "https://llmpk.shuzhipic.top"
SETTINGS_FILE, STATE_FILE, LOG_FILE = "upload-settings.json", "upload-state.json", "upload.log"
POLL_SECONDS = 20       # 多久看一次有没有新报告
TIMEOUT = 25
UPDATE_TIMEOUT = 5
MAX_ATTEMPTS = 20       # 同一份报告连续失败这么多次后，本次运行不再重试（重启阅卷器会再试）
TERMINAL = {"uploaded", "duplicate", "skipped", "rejected"}

# 盘符路径：C:\ 或 C:/（不含 https:// 这样的网址，也不含 ...s://img 这样被截断的网址）
_DRIVE = r"(?<![A-Za-z0-9.])[A-Za-z]:(?:\\|/(?!/))"
_DRIVE_PATH = re.compile(r"(?:file:/{2,3})?(" + _DRIVE + r"[^\s\"'<>|*?]*)")
_LABELLED = re.compile(r"<(home|grader|submission)>((?:[\\/][^\s\"'<>|*?:]*)?)")
# 备注可能来自网络共享或 WSL。允许路径中带空格，保留同一行后续独立的说明。
_LOCAL_SHARE = re.compile(
    r"(?<![:/A-Za-z0-9])(?:file://)?(?:[\\/]{2,}[^\\/\s\"'<>]+[\\/]+|/(?:home|Users|root|mnt/[a-z]/Users)/)"
    r"[^,;，。；\r\n\"'<>|]*", re.I,
)
_MARKERS = (("/private/tests/", "private/tests/"), ("/astrna/", "AstrNa/"), ("/astrbot/", "AstrBot/"),
            ("/site-packages/", "site-packages/"))


# ---------------------------------------------------------------- 脱敏
def _fix_path(match):
    raw = match.group(1)
    head, sep, tail = raw[2:].partition(":")           # Windows 路径除盘符外不含冒号，后面的是「:行号」之类
    suffix = sep + tail
    path = re.sub(r"[\\/]+", "/", raw[:2] + head)
    stripped = path.rstrip(".,;)]}")
    suffix = path[len(stripped):] + suffix
    path = stripped
    lowered = path.lower()
    for marker, keep in _MARKERS:
        index = lowered.find(marker)
        if index >= 0:
            return keep + path[index + len(marker):] + suffix
    base = path.rstrip("/").rsplit("/", 1)[-1]
    return ("<path>/" + base if base and ":" not in base else "<path>") + suffix


def _fix_labelled(match):
    """已知本机路径换成占位符后，后面跟着的子路径也要整理：只保留对阅读日志有用的部分。"""
    label, rest = match.group(1), match.group(2)
    path = re.sub(r"[\\/]+", "/", rest)
    lowered = path.lower()
    for marker, keep in _MARKERS:
        index = lowered.find(marker)
        if index >= 0:
            return keep + path[index + len(marker):]
    if label == "grader":
        return path.lstrip("/")
    base = path.rstrip("/").rsplit("/", 1)[-1]
    return f"<{label}>/{base}" if base else f"<{label}>"


def _forms(path):
    path = Path(path)
    text = str(path)
    return sorted({text, path.as_posix(), text.replace("\\", "\\\\"), "file:///" + path.as_posix()}, key=len, reverse=True)


def make_scrubber(root, submission=""):
    """返回 scrub(text)：先精确替换已知的本机路径（能处理路径里带空格的情况），再统一处理其余盘符路径。"""
    replacements = []
    for path, label in ((submission, "<submission>"), (root, "<grader>"), (Path.home(), "<home>")):
        if path and len(str(path)) > 3:
            replacements.extend((re.compile(re.escape(form), re.I), label) for form in _forms(path))

    def scrub(text):
        text = _LOCAL_SHARE.sub("<path>", text)
        for pattern, label in replacements:
            text = pattern.sub(label, text)
        text = _LABELLED.sub(_fix_labelled, text)
        text = _DRIVE_PATH.sub(_fix_path, text)
        return re.sub(r"pytest-of-[^\\/\s]+", "pytest-of-<user>", text)      # pytest 临时目录名里带着用户名
    return scrub


def _walk(value, scrub):
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [_walk(item, scrub) for item in value]
    if isinstance(value, dict):
        return {key: _walk(item, scrub) for key, item in value.items()}
    return value


def sanitize_report(report, root):
    """只传递判分和后台展示用的字段，过滤插件生成的错误、长文本和文件路径。"""
    scrub = make_scrubber(root, report.get("submission") or "")
    keys = ("format", "complete", "accepted", "preview", "no_regression", "created_at", "grading_revision",
            "benchmark_version", "manifest_sha256", "regression_catalog_sha256", "snapshot_sha256",
            "duration", "model", "provider", "effort", "harness", "gray", "notes", "summary")
    clean = {key: report[key] for key in keys if key in report}
    clean["submission"] = "<submission>"
    clean["cases"] = [{k: c[k] for k in ("id", "difficulty", "points", "title", "status", "duration", "failed_checks")
                       if k in c} for c in report["cases"]]
    regression = report["regression"]
    clean["regression"] = {k: regression[k] for k in ("status", "total_weight", "failed_weight",
                                                       "penalty_100", "timeout", "timeout_policy") if k in regression}
    clean["regression"]["tests"] = [
        {k: r[k] for k in ("node", "severity", "weight", "title", "status", "timeout") if k in r}
        for r in regression["tests"]
    ]
    return _walk(clean, scrub)


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)


def local_tokens():
    names = {getpass.getuser(), Path.home().name, os.environ.get("USERNAME", ""), os.environ.get("COMPUTERNAME", ""),
             platform.node()}
    return {name for name in names if len(name) >= 3}


def find_leaks(report):
    """脱敏后的自检：还残留盘符路径、用户目录或带用户名/电脑名的路径，就返回问题清单。"""
    problems = []
    tokens = local_tokens()
    for text in _strings(report):
        if _LOCAL_SHARE.search(text):
            problems.append("共享目录或个人路径")
        if re.search(_DRIVE, text):
            problems.append("盘符路径")
        if re.search(r"[\\/]Users[\\/]", text, re.I):
            problems.append("用户目录")
        for token in tokens:
            if re.search(r"(?<![A-Za-z0-9_])" + re.escape(token) + r"[\\/]|[\\/]" + re.escape(token) + r"(?![A-Za-z0-9_])", text, re.I):
                problems.append("用户名或电脑名路径")
    return sorted(set(problems))


# ---------------------------------------------------------------- 上传
def post(endpoint, report):
    """gzip 压缩后 POST，先直连、失败再走系统代理。返回 (HTTP 状态码, 响应 JSON)；网络不通抛 ConnectionError。"""
    body = gzip.compress(json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6)
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip", "User-Agent": "AstrNaBenchUploader/1"}
    last = None
    for opener in (urllib.request.build_opener(urllib.request.ProxyHandler({})), urllib.request.build_opener()):
        try:
            request = urllib.request.Request(endpoint, data=body, method="POST", headers=headers)
            with opener.open(request, timeout=TIMEOUT) as response:
                return response.status, json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as error:
            try:
                payload = json.loads(error.read().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                payload = {}
            return error.code, payload
        except (urllib.error.URLError, OSError, ValueError) as error:
            last = error
    raise ConnectionError(str(last))


def load_settings(root):
    try:
        data = json.loads((Path(root) / SETTINGS_FILE).read_text(encoding="utf-8"))
        return {**DEFAULTS, **{key: data[key] for key in DEFAULTS if key in data}}
    except (OSError, ValueError, TypeError):
        return dict(DEFAULTS)


def load_state(root):
    path = Path(root) / STATE_FILE
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(state.get("files"), dict) and isinstance(state.get("since"), (int, float)):
            return state
    except (OSError, ValueError, AttributeError):
        pass
    return {"since": time.time(), "files": {}}


def save_state(root, state):
    path = Path(root) / STATE_FILE
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(path)


def log(root, name, status, note=""):
    path = Path(root) / LOG_FILE
    try:
        if path.exists() and path.stat().st_size > 300_000:
            path.replace(path.with_suffix(".old"))
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')}\t{name}\t{status}\t{note}\n")
    except OSError:
        pass


def process(path, root, settings, dry_run=False):
    """处理一份报告，返回 (状态, 说明)。状态：uploaded / duplicate / skipped / rejected 是终态，
    incomplete / retry 表示以后还会再看。"""
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "incomplete", "报告还没写完或无法读取"
    if not isinstance(report, dict) or report.get("complete") is not True:
        return "incomplete", "测试没有完整跑完"
    from manifest import load_manifest, validate_report
    try:
        validate_report(report, load_manifest())
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        return "skipped", f"本地报告校验未通过 {exc}"
    clean = sanitize_report(report, root)
    problems = find_leaks(clean)
    if problems:
        return "skipped", "脱敏后仍含本机信息（" + "、".join(problems) + "），没有上传"
    if dry_run:
        return "dry-run", f"{report['model']} · {len(json.dumps(clean, ensure_ascii=False)) // 1024} KB（未上传）"
    try:
        status, payload = post(settings["endpoint"], clean)
    except ConnectionError as error:
        return "retry", f"网络不通：{error}"
    if status in (200, 201):
        return ("duplicate" if payload.get("duplicate") else "uploaded"), f"服务器编号 {payload.get('id')}"
    if status == 429 or status >= 500:
        return "retry", f"服务器暂时不可用（{status}）"
    return "rejected", f"服务器拒收（{status}）：{payload.get('error', '')}"


# ---------------------------------------------------------------- 启动更新检查
def numeric_version(version):
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", version):
        raise ValueError("版本号必须由数字段组成")
    return tuple(int(part) for part in version.split("."))


def is_newer_version(latest, current):
    latest_parts, current_parts = numeric_version(latest), numeric_version(current)
    width = max(len(latest_parts), len(current_parts))
    latest_parts += (0,) * (width - len(latest_parts))
    current_parts += (0,) * (width - len(current_parts))
    return latest_parts > current_parts


def validate_update_response(payload):
    if not isinstance(payload, dict):
        raise ValueError("更新响应不是 JSON 对象")
    values = {}
    for key in ("latest_version", "download_page", "message"):
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"更新响应缺少有效的 {key}")
        values[key] = value.strip()
    numeric_version(values["latest_version"])
    values["download_page"] = UPDATE_DOWNLOAD_PAGE
    return values


def newer_update(payload, current_version):
    update = validate_update_response(payload)
    return update if is_newer_version(update["latest_version"], current_version) else None


def fetch_update(endpoint, current_version):
    request = urllib.request.Request(
        endpoint, method="GET",
        headers={"Accept": "application/json", "User-Agent": "AstrNaBenchUpdate/1"},
    )
    with urllib.request.urlopen(request, timeout=UPDATE_TIMEOUT) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return newer_update(payload, current_version)


def start_update_check(root, current_version, notify, finished=None):
    endpoint = load_settings(root)["update_endpoint"]

    def check():
        try:
            update = fetch_update(endpoint, current_version)
        except (ValueError, OSError, TypeError):
            if finished:
                finished("暂时无法检查更新，稍后可重试。")
            return
        if update is not None:
            notify(update)
        elif finished:
            finished("当前已是最新版本，启动时会自动检查更新。")

    threading.Thread(target=check, name="update-check", daemon=True).start()


# ---------------------------------------------------------------- 后台线程与手动补传
def scan_once(root, state, memory, notify=None):
    """看一遍 reports/，上传新生成的完整报告。memory 只放在内存里：已看过的修改时间、重试次数。"""
    settings = load_settings(root)
    if not settings["enabled"]:
        return
    reports = Path(root) / "reports"
    if not reports.is_dir():
        return
    now, changed = time.time(), False
    for path in sorted(reports.glob("*.json"), reverse=True):
        name = path.name
        if state["files"].get(name, {}).get("status") in TERMINAL:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime < state["since"]:
            continue
        seen = memory.setdefault(name, {"mtime": 0, "attempts": 0, "next": 0})
        if seen["mtime"] == mtime and (seen["attempts"] == 0 or now < seen["next"] or seen["attempts"] >= MAX_ATTEMPTS):
            continue                       # 内容没变、已经看过（未完成的报告要等它再次被写入）
        status, note = process(path, root, settings)
        if notify and status != "incomplete":
            notify(name, status, note)
        seen["mtime"] = mtime
        if status in TERMINAL:
            state["files"][name] = {"status": status, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "note": note}
            changed = True
            log(root, name, status, note)
        elif status == "retry":
            seen["attempts"] += 1
            seen["next"] = now + min(600, 30 * seen["attempts"])
            log(root, name, status, f"第 {seen['attempts']} 次，{note}")
    if changed:
        save_state(root, state)


def start_background(root, notify=None):
    root = Path(root)
    state = load_state(root)
    if not (root / STATE_FILE).exists():
        save_state(root, state)
    wake = threading.Event()

    def loop():
        memory = {}
        while True:
            wake.clear()
            try:
                scan_once(root, state, memory, notify)
            except Exception as error:
                log(root, "-", "error", repr(error))
                if notify:
                    notify("-", "retry", "自动上传遇到异常，请查看 upload.log")
            wake.wait(POLL_SECONDS)
    threading.Thread(target=loop, name="report-upload", daemon=True).start()
    return wake.set


def backfill(root, dry_run=False):
    """手动补传 reports/ 里已有的全部历史报告（只传完整且有模型名的），并把结果记入状态，之后后台线程不会重复处理。"""
    root = Path(root)
    state = load_state(root)
    settings = load_settings(root)
    counts = {}
    for path in sorted((root / "reports").glob("*.json")):
        if state["files"].get(path.name, {}).get("status") in TERMINAL:
            counts["已处理过"] = counts.get("已处理过", 0) + 1
            continue
        for attempt in range(3):
            status, note = process(path, root, settings, dry_run)
            if status != "retry":
                break
            time.sleep(5 * (attempt + 1))
        counts[status] = counts.get(status, 0) + 1
        print(f"{path.name:44} {status:10} {note}", flush=True)
        if not dry_run and status in TERMINAL:
            state["files"][path.name] = {"status": status, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "note": note}
            log(root, path.name, status, note)
    if not dry_run:
        save_state(root, state)
    print("汇总：", counts, flush=True)
    return counts


if __name__ == "__main__":
    args = sys.argv[1:]
    base = Path(args[args.index("--root") + 1]) if "--root" in args else Path(__file__).resolve().parent
    if "--backfill" in args or "--dry-run" in args:
        backfill(base, dry_run="--dry-run" in args)
    else:
        print(__doc__)
