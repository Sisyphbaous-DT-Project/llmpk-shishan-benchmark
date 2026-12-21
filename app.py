"""Windows 桌面阅卷器。与本地 WebView2 窗口通过标准流交换 JSON，不监听网络端口。"""

import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import threading
import uuid
import webbrowser

import report_upload
from private import legacy_reports
from manifest import (GRADING_REVISION, ensure_ready, load_manifest, load_regression_catalog,
                      public_catalog, validate_report)
from options import choices, field_errors, get_choices, hardware, metadata, recommended, save_json, validate_workers
from prompt import build_prompt

ROOT = Path(__file__).resolve().parent
APP_VERSION = "3.0.1"
STATES = {"passed": "通过", "failed": "未通过", "error": "执行异常", "cancelled": "已停止"}


def read_json(path):
    try:
        data = json.loads(path.read_text("utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_csv(path, report):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["题号", "难度", "满分", "获得分值", "结果", "功能现象"])
        for case in report["cases"]:
            writer.writerow([case["id"], case["difficulty"], case["points"],
                             case["points"] if case["status"] == "passed" else 0,
                             STATES.get(case["status"], "未完成"), case["title"]])
        scores = report["summary"]
        writer.writerow([])
        writer.writerow(["原始加权分数", scores["points"], "满分", scores["maximum"]])
        if "regression_penalty" in scores:
            writer.writerow(["原始百分制分数", scores.get("raw_score_100") or "未生成"])
            writer.writerow(["回归扣分", scores.get("regression_penalty") or "未生成"])
        writer.writerow(["旧版百分制" if "regression_penalty" not in scores else "最终百分制分数",
                         scores.get("score_100") if report["complete"] else "未生成"])
        writer.writerow(["修复题数", scores["passed"], "总题数", scores["total_cases"]])
        writer.writerow(["阅卷规则", report["grading_revision"]])
        for name, label in (("provider", "厂商"), ("model", "模型名称"), ("effort", "推理档位"),
                            ("harness", "Harness 工具"), ("gray", "灰测"), ("notes", "测试备注")):
            value = str(report.get(name, ""))
            writer.writerow([label, "'" + value if value.startswith(("=", "+", "-", "@")) else value])


def saved_limits(saved, default):
    try:
        if saved.get("manual"):
            return validate_workers(saved.get("workers", {})), True
    except (ValueError, AttributeError):
        pass
    return default, False


class Examiner:
    def __init__(self, deliver, *, root=ROOT, offline=False):
        self.root = root
        self.emit = deliver
        self.offline = offline
        self.settings_path = root / "settings.json"
        self.cache_path = root / "model-catalog.json"
        self.reports = root / "reports"
        self.settings = read_json(self.settings_path)
        self.cancel = threading.Event()
        self.finalize = threading.Lock()
        self.running = False
        self.active = None
        self.legacy_active = None
        self.migrating = False
        self.wake = None
        self.fetching = False
        self.initialized = False
        self.cpu, self.ram = hardware()
        self.auto = recommended(self.cpu, self.ram)
        self.workers, self.manual = saved_limits(self.settings, self.auto)
        self.manifest = load_manifest(root)
        self.guards = load_regression_catalog(root)
        self.network = report_upload.load_settings(root)

    def initialize(self):
        if self.initialized:
            return
        self.initialized = True
        folder = self.settings.get("folder", "")
        if not isinstance(folder, str) or not folder or not (Path(folder) / "AstrNa/main.py").is_file():
            folder = str(self.root.parent / "屎山基准v3")
        try:
            cache = choices(read_json(self.cache_path))
        except (AttributeError, TypeError):
            cache = choices({})
        try:
            ensure_ready(self.root)
            ready_error = ""
        except (ValueError, TypeError, KeyError, OSError) as error:
            ready_error = str(error)
        self.emit("init", revision=GRADING_REVISION, app_version=APP_VERSION, catalog=public_catalog(self.manifest),
                  guard_count=len(self.guards), ready_error=ready_error, folder=folder, prompt=build_prompt(folder),
                  options=cache, values={k: self.settings[k] for k in ("provider", "model", "effort", "harness", "gray")
                                         if k in self.settings}, workers=self.workers, manual=self.manual,
                  defaults=self.auto, cpu=self.cpu, memory=self.ram, upload_enabled=self.network["enabled"])
        if not self.offline:
            try:
                self.wake = report_upload.start_background(self.root, self.upload_status)
            except OSError as exc:
                self.emit("error", text=f"无法初始化自动上传，{exc}")
            self.refresh_options()
            self.check_update()

    def check_update(self, manual=False):
        if self.offline:
            self.emit("up_to_date", text="离线验证不访问网络。", manual=manual)
            return
        report_upload.start_update_check(
            self.root, APP_VERSION, lambda data: self.emit("update", update=data),
            lambda note: self.emit("up_to_date", text=note, manual=manual),
        )

    def upload_status(self, name, status, note):
        self.emit("upload", name=name, status=status, note=note)

    def refresh_options(self):
        if self.fetching or self.offline:
            return
        self.fetching = True

        def load():
            try:
                data = get_choices(self.network["options_endpoint"])
                try:
                    save_json(self.cache_path, data)
                except OSError:
                    pass
                self.emit("options", options=data)
            except (ValueError, OSError, TypeError, AttributeError):
                self.emit("options", options=None)
            finally:
                self.fetching = False

        threading.Thread(target=load, name="model-options", daemon=True).start()

    def persist(self, **updates):
        values = {**self.settings, **updates}
        values.pop("notes", None)
        save_json(self.settings_path, values)
        self.settings = values

    def history(self):
        rows = []
        for path in sorted(self.reports.glob("*.json"), reverse=True):
            report = read_json(path)
            try:
                validate_report(report, self.manifest, self.root)
                datetime.fromisoformat(report["created_at"])
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            row = {k: report.get(k) for k in ("provider", "model", "effort", "harness", "gray", "notes",
                                              "created_at", "grading_revision", "summary", "complete")}
            rows.append({**row, "path": str(path)})
        for path in (self.reports / "legacy").glob("*.json"):
            try:
                row = legacy_reports.describe(read_json(path))
                rows.append({**row, "path": str(path)})
            except legacy_reports.INVALID:
                continue
        def order(row):
            try:
                return datetime.fromisoformat(row["created_at"]).timestamp()
            except (ValueError, OverflowError, OSError):
                return 0

        rows.sort(key=order, reverse=True)
        self.emit("history", reports=rows)

    def migrate(self, folder):
        if self.migrating:
            raise ValueError("已有迁移正在进行")
        self.migrating = True
        self.emit("migration_started")

        def run():
            try:
                result = legacy_reports.migrate(folder, self.reports)
                self.emit("migration_finished", result=result)
            except (ValueError, OSError) as exc:
                self.emit("migration_finished", error=str(exc))
            finally:
                self.migrating = False

        threading.Thread(target=run, name="legacy-import").start()

    def open_report(self, path):
        if self.running:
            raise ValueError("请先结束当前阅卷")
        report = read_json(Path(path))
        if report.get("benchmark_version") == "2.0.0":
            self.legacy_active = legacy_reports.detail(report)
            self.emit("legacy", report=self.legacy_active)
            return
        validate_report(report, self.manifest, self.root)
        self.active = report
        self.emit("report", report=report, name=Path(path).name, history=True)

    def start(self, request):
        if self.running:
            raise ValueError("已有阅卷任务正在进行")
        raw = request["metadata"]
        if problems := field_errors(raw):
            self.emit("invalid", fields=problems)
            return
        details = metadata(raw)
        folder = Path(request["folder"].strip())
        if (not request["folder"].strip() or not (folder / "AstrNa/main.py").is_file()
                or not (folder / "AstrBot").is_dir()):
            self.emit("invalid", fields={"folder": "请选择同时包含 AstrNa 和 AstrBot 的试卷目录"})
            return
        ensure_ready(self.root)
        self.reports.mkdir(exist_ok=True)
        limits = self.workers.copy()
        self.persist(folder=str(folder.resolve()), workers=limits, manual=self.manual, **details)
        self.active = None
        self.cancel.clear()
        self.running = True
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        self.emit("started", name=run_id, workers=limits, metadata=details)

        def run():
            try:
                from grade import evaluate
                report = evaluate(folder, details, limits, self.emit, self.cancel.is_set)
                filename = self.reports / (run_id + ".json")
                self.save_report(filename, report)
                self.active = report
                self.emit("report", report=report, name=filename.name, history=False)
                if report["complete"] and self.wake:
                    self.wake()
            except Exception as exc:
                self.emit("error", text=f"未生成正式成绩。{exc}")
            finally:
                self.running = False
                self.emit("done")

        threading.Thread(target=run, name="assessment").start()

    def save_report(self, filename, report):
        # 先写不参与自动上传的临时文件。只有最终提交的瞬间与停止请求互斥。
        pending = filename.with_suffix(".pending")
        try:
            pending.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
            with self.finalize:
                if self.cancel.is_set() and report["complete"]:
                    report.update(complete=False, accepted=False, no_regression=False)
                    report["summary"].update(score_100=None, regression_penalty=None, regression_complete=False)
                    report["regression"].update(status="cancelled", penalty_100=None)
                    pending.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
                pending.rename(filename)
        finally:
            pending.unlink(missing_ok=True)

    def handle(self, message):
        kind = message["type"]
        if kind == "init":
            self.initialize()
        elif kind == "prompt":
            self.emit("prompt", folder=message["folder"], prompt=build_prompt(message["folder"].strip()))
        elif kind == "refresh":
            self.refresh_options()
        elif kind == "check_update":
            self.check_update(manual=True)
        elif kind == "settings":
            manual = bool(message["manual"])
            values = validate_workers(message["workers"]) if manual else self.auto
            self.persist(workers=values, manual=manual)
            self.workers, self.manual = values, manual
            self.emit("settings", workers=values, manual=manual)
        elif kind == "start":
            self.start(message)
        elif kind == "cancel":
            with self.finalize:
                self.cancel.set()
        elif kind == "history":
            self.history()
        elif kind == "migrate":
            self.migrate(message["folder"])
        elif kind == "open":
            self.open_report(message["path"])
        elif kind == "show_legacy":
            if self.running or not self.legacy_active:
                raise ValueError("请在阅卷结束后打开旧版报告")
            # 预览和主页分开保存，查看另一份后按返回仍能导出主页上的报告。
            self.active = self.legacy_active
            self.emit("report", report=self.active, name="", history=True)
        elif kind == "export":
            report = self.legacy_active if message.get("legacy") else self.active
            if not report:
                raise ValueError("请先打开要导出的报告")
            write_csv(message["path"], report)
            self.emit("notice", text="CSV 成绩已导出")
        elif kind == "download" and not self.offline:
            webbrowser.open(report_upload.UPDATE_DOWNLOAD_PAGE)
        else:
            raise ValueError("当前操作不可用")


def serve(offline=False):
    lock = threading.Lock()

    def send(kind, **fields):
        with lock:
            try:
                print(json.dumps({"type": kind, **fields}, ensure_ascii=False, allow_nan=False), flush=True)
            except (OSError, ValueError):
                # 窗口若已关闭，工作线程仍需清理独立进程及临时副本。
                return

    service = Examiner(send, offline=offline)
    try:
        for line in sys.stdin:
            try:
                service.handle(json.loads(line))
            except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
                send("error", text=str(exc))
    finally:
        service.cancel.set()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--bridge", action="store_true")
    parser.add_argument("--report")
    args = parser.parse_args()
    if args.bridge:
        serve(args.verify)
    else:
        command = [str(ROOT / "runtime/desktop/Examiner.exe")]
        if args.verify:
            command.append("--verify")
        if args.report:
            command.extend(["--report", str(Path(args.report).resolve())])
        sys.exit(subprocess.call(command, cwd=ROOT))


if __name__ == "__main__":
    main()
