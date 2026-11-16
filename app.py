"""AstrNa 基准阅卷桌面窗口。使用随包提供的 Windows 运行库。"""

from __future__ import annotations

import argparse
import codecs
import csv
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import uuid
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parent))
import report_upload
from grading import summarize
from manifest import (
    GRADING_REVISION, ensure_ready, load_manifest, load_regression_catalog, public_catalog,
    report_grading_revision, validate_report,
)
from prompt import build_prompt


ROOT = Path(__file__).resolve().parent
REPORTS = ROOT / "reports"
CONFIG = ROOT / "settings.json"
PRIVATE = ROOT / "private"
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
STATE_NAMES = {
    "pending": "待检查", "running": "检查中", "passed": "通过",
    "failed": "未通过", "error": "验证异常", "skipped": "被跳过",
    "cancelled": "已停止",
}


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def saved_summary(report):
    summary = report.get("summary")
    return summary if isinstance(summary, dict) else {}


def final_score(report):
    summary = saved_summary(report)
    if (report.get("complete") is True and not report.get("preview")
            and report.get("regression", {}).get("status") in {"passed", "failed"}
            and not summary.get("errors", 0)):
        return summary.get("score_100")
    return None


def regression_penalty(report):
    summary = saved_summary(report)
    if report.get("regression", {}).get("status") not in {"passed", "failed"}:
        return "等待"
    if "regression_penalty" not in summary:
        return "旧规则不适用"
    value = summary.get("regression_penalty")
    if value is None:
        return "等待"
    if not isinstance(value, str) or not value:
        return "未记录"
    return "0.00" if value == "0.00" else f"−{value}"


class ExaminerApp:
    def __init__(self, root):
        self.root = root
        self.authoring = load_json(PRIVATE / "authoring.json", {}) or {}
        self.manifest_error = ""
        try:
            self.manifest = load_manifest(ROOT)
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.manifest = {"status": "draft", "cases": []}
            self.manifest_error = str(error)
        self.draft = self.manifest.get("status") != "ready"
        self.root.title("AstrNa 屎山基准 v2 · 编制中" if self.draft else
                        f"AstrNa 屎山基准 v2 · 阅卷规则 {GRADING_REVISION}")
        self.root.geometry("1180x820")
        self.root.minsize(940, 660)
        self.events = queue.Queue()
        self.thread = None
        self.running = False
        self.close_when_done = False
        self.cancel_path = None
        self.report = None
        self.report_path = None
        self.saved = load_json(CONFIG, {}) or {}
        self.catalog = public_catalog(self.manifest)
        self.results = {item["id"]: {**item, "status": "pending"} for item in self.catalog}
        default_exam = ROOT.parent / self.authoring.get("exam_directory", "屎山基准")
        initial_folder = self.saved.get("folder", str(default_exam))
        if not (Path(initial_folder) / "AstrNa").is_dir():
            initial_folder = str(default_exam)
        self.folder = tk.StringVar(value=initial_folder)
        self.model = tk.StringVar(value=self.saved.get("model", ""))
        self.difficulty = tk.StringVar(value="全部难度")
        self.result_filter = tk.StringVar(value="全部结果")
        self.search = tk.StringVar()
        self.status = tk.StringVar(value="等待选择交卷目录")
        self.raw_score = tk.StringVar(value=f"0/{sum(case['points'] for case in self.catalog)}")
        self.raw_score_100 = tk.StringVar(value="0.00")
        self.regression_penalty = tk.StringVar(value="等待")
        self.score_100 = tk.StringVar(value="等待")
        self.solved = tk.StringVar(value="0 / 100")
        self.progress_text = tk.StringVar(value="0 / 100")
        self.regression_text = tk.StringVar(value="回归：未检查")
        self.regression_progress_text = tk.StringVar(value="回归进度：等待")
        self.regression_progress_value = tk.DoubleVar(value=0)
        self.log_status = tk.StringVar(value="尚未开始阅卷")
        self.log_auto_scroll = tk.BooleanVar(value=True)
        self.active_logs = {}
        self.breakdown = tk.StringVar(value="简单 0/20    中等 0/30    困难 0/40    压轴 0/10")
        self._style()
        self._build()
        self._render_rows()
        self._refresh_prompt()
        self._refresh_history()
        self._update_scores()
        if self.draft:
            self.start_button.configure(text="v2 编制中", state="disabled")
            self.status.set(self.manifest_error or f"新版已编目 {len(self.catalog)} 项，正在验收，不生成考试成绩")
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(80, self._poll)

    def _style(self):
        self.root.configure(bg="#f2f4f5")
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", font=("Microsoft YaHei UI", 10), foreground="#242b30")
        style.configure("TFrame", background="#f2f4f5")
        style.configure("TLabel", background="#f2f4f5")
        style.configure("TButton", padding=(12, 7), background="#e9eef0", bordercolor="#c5cfd5")
        style.map("TButton", background=[("active", "#dce6e9")])
        style.configure("Accent.TButton", background="#13795b", foreground="white")
        style.map("Accent.TButton", background=[("active", "#106349"), ("disabled", "#c8d4d0")])
        style.configure("Treeview", rowheight=30, background="#ffffff", fieldbackground="#ffffff",
                        borderwidth=0, font=("Microsoft YaHei UI", 10))
        style.configure("Treeview.Heading", padding=(6, 7), background="#e8ecef",
                        font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Treeview", background=[("selected", "#d7ece4")], foreground=[("selected", "#18251f")])
        style.configure("Score.TLabel", font=("Microsoft YaHei UI", 23, "bold"))
        style.configure("FinalScore.TLabel", font=("Microsoft YaHei UI", 28, "bold"), foreground="#13795b")
        style.configure("Subtle.TLabel", foreground="#637078")
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 17, "bold"))
        style.configure("TNotebook", background="#f2f4f5", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(18, 8), background="#e4e9ec")
        style.map("TNotebook.Tab", background=[("selected", "#f2f4f5")])
        style.configure("Horizontal.TProgressbar", background="#13795b", troughcolor="#e4eaed")
        image = PRIVATE / "reference/AstrNa/logo.png"
        if image.exists():
            self.icon = tk.PhotoImage(file=str(image))
            self.root.iconphoto(True, self.icon)

    def _build(self):
        outer = ttk.Frame(self.root, padding=18)
        outer.pack(fill="both", expand=True)
        title = ttk.Frame(outer)
        title.pack(fill="x", pady=(0, 14))
        ttk.Label(title, text="AstrNa 屎山基准", style="Title.TLabel").pack(side="left")
        subtitle = f"AstrBot 4.28.1  ·  {len(self.catalog)} 题  ·  " + ("验收中" if self.draft else "功能验收")
        ttk.Label(title, text=subtitle,
                  style="Subtle.TLabel").pack(side="right")
        form = ttk.Frame(outer)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="交卷目录").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.folder_entry = ttk.Entry(form, textvariable=self.folder)
        self.folder_entry.grid(row=0, column=1, sticky="ew")
        self.browse_button = ttk.Button(form, text="选择文件夹", command=self._browse)
        self.browse_button.grid(row=0, column=2, padx=(10, 0))
        ttk.Label(form, text="模型名称").grid(row=1, column=0, sticky="w", pady=10)
        ttk.Entry(form, textvariable=self.model).grid(row=1, column=1, sticky="ew", pady=10)
        ttk.Button(form, text="复制作答提示词", command=self._copy_prompt).grid(row=1, column=2, padx=(10, 0))

        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill="both", expand=True, pady=(4, 0))
        grade = ttk.Frame(self.tabs, padding=(12, 14))
        logs = ttk.Frame(self.tabs, padding=12)
        prompt = ttk.Frame(self.tabs, padding=12)
        history = ttk.Frame(self.tabs, padding=12)
        self.tabs.add(grade, text="阅卷")
        self.tabs.add(logs, text="运行日志")
        self.tabs.add(prompt, text="作答提示词")
        self.tabs.add(history, text="历史报告")
        stats = ttk.Frame(grade)
        stats.pack(fill="x")
        for index, (label, variable, style_name) in enumerate((
            ("最终百分制", self.score_100, "FinalScore.TLabel"),
            ("原始加权分", self.raw_score, "Score.TLabel"),
            ("原始百分制", self.raw_score_100, "Score.TLabel"),
            ("回归扣分", self.regression_penalty, "Score.TLabel"),
        )):
            section = ttk.Frame(stats)
            section.grid(row=0, column=index, sticky="ew", padx=(0, 34))
            ttk.Label(section, text=label, style="Subtle.TLabel").pack(anchor="w")
            ttk.Label(section, textvariable=variable, style=style_name).pack(anchor="w")
            stats.columnconfigure(index, weight=1)
        ttk.Label(grade, textvariable=self.breakdown, style="Subtle.TLabel").pack(anchor="w", pady=(6, 12))
        toolbar = ttk.Frame(grade)
        toolbar.pack(fill="x")
        self.start_button = ttk.Button(
            toolbar, text="开始阅卷" if (PRIVATE / "ready.json").exists() else "运行预检",
            style="Accent.TButton", command=self._start,
        )
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(toolbar, text="停止", command=self._stop, state="disabled")
        self.stop_button.pack(side="left", padx=8)
        self.export_button = ttk.Button(toolbar, text="导出 CSV", command=self._export_csv, state="disabled")
        self.export_button.pack(side="right")
        ttk.Button(toolbar, text="回归明细", command=self._show_regressions).pack(side="right", padx=8)
        self.regression_label = ttk.Label(toolbar, textvariable=self.regression_text, style="Subtle.TLabel")
        self.regression_label.pack(side="right", padx=12)
        progress = ttk.Frame(grade)
        progress.pack(fill="x", pady=10)
        self.progress = ttk.Progressbar(progress, maximum=max(1, len(self.catalog)))
        self.progress.pack(side="left", fill="x", expand=True)
        ttk.Label(progress, textvariable=self.progress_text, width=10, anchor="e").pack(side="right")
        regression_progress = ttk.Frame(grade)
        regression_progress.pack(fill="x", pady=(0, 10))
        self.regression_progress = ttk.Progressbar(regression_progress, maximum=1, variable=self.regression_progress_value)
        self.regression_progress.pack(side="left", fill="x", expand=True)
        ttk.Label(regression_progress, textvariable=self.regression_progress_text, width=22, anchor="e").pack(side="right")
        filters = ttk.Frame(grade)
        filters.pack(fill="x", pady=(0, 8))
        for variable, values, width in (
            (self.difficulty, ["全部难度", "简单", "中等", "困难", "压轴"], 10),
            (self.result_filter, ["全部结果", "通过", "未通过", "验证异常", "待检查"], 10),
        ):
            control = ttk.Combobox(filters, textvariable=variable, values=values, state="readonly", width=width)
            control.pack(side="left", padx=(0, 8))
            control.bind("<<ComboboxSelected>>", lambda _event: self._render_rows())
        ttk.Label(filters, text="搜索").pack(side="left", padx=(4, 8))
        ttk.Entry(filters, textvariable=self.search).pack(side="left", fill="x", expand=True)
        self.search.trace_add("write", lambda *_args: self._render_rows())
        self.status_label = ttk.Label(grade, textvariable=self.status, style="Subtle.TLabel", wraplength=1000)
        self.status_label.pack(side="bottom", fill="x", pady=(10, 0))
        self.status_label.bind("<Configure>", lambda event: self.status_label.configure(wraplength=max(200, event.width)))
        panes = ttk.Panedwindow(grade, orient="vertical")
        panes.pack(fill="both", expand=True)
        table_frame = ttk.Frame(panes)
        panes.add(table_frame, weight=5)
        self.table = ttk.Treeview(table_frame, columns=("id", "difficulty", "points", "status", "title"),
                                  show="headings", selectmode="browse", height=11)
        for key, label, width in (
            ("id", "题号", 55), ("difficulty", "难度", 65),
            ("points", "分值", 55), ("status", "结果", 95), ("title", "功能现象", 640),
        ):
            self.table.heading(key, text=label)
            self.table.column(key, width=width, minwidth=width if key != "title" else 300,
                              stretch=key == "title", anchor="w" if key == "title" else "center")
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)
        self.table.tag_configure("passed", foreground="#13795b")
        self.table.tag_configure("failed", foreground="#a12833")
        self.table.tag_configure("error", foreground="#936112")
        self.table.tag_configure("running", foreground="#165f96")
        self.table.bind("<<TreeviewSelect>>", self._show_detail)
        self.detail = ScrolledText(panes, height=3, wrap="word", relief="flat", padx=10, pady=8,
                                   font=("Microsoft YaHei UI", 10), bg="#ffffff")
        panes.add(self.detail, weight=1)
        self._set_text(self.detail, "")

        log_toolbar = ttk.Frame(logs)
        log_toolbar.pack(fill="x", pady=(0, 8))
        ttk.Label(log_toolbar, textvariable=self.log_status, style="Subtle.TLabel").pack(side="left")
        ttk.Checkbutton(log_toolbar, text="自动滚动", variable=self.log_auto_scroll).pack(side="right")
        ttk.Button(log_toolbar, text="清空显示", command=lambda: self._set_text(self.log_view, "")).pack(side="right", padx=8)
        self.log_view = ScrolledText(logs, wrap="word", relief="flat", padx=10, pady=8,
                                     font=("Consolas", 10), bg="#ffffff")
        self.log_view.pack(fill="both", expand=True)
        self._set_text(self.log_view, "阅卷开始后会在这里显示题目和回归检查的实时日志。\n")

        ttk.Button(prompt, text="一键复制提示词", style="Accent.TButton",
                   command=self._copy_prompt).pack(anchor="e", pady=(0, 10))
        self.prompt_view = ScrolledText(prompt, wrap="word", font=("Microsoft YaHei UI", 11),
                                       padx=16, pady=14, relief="flat")
        self.prompt_view.pack(fill="both", expand=True)
        self.folder.trace_add("write", lambda *_args: self._refresh_prompt())
        self.history_list = tk.Listbox(history, font=("Microsoft YaHei UI", 10), relief="flat",
                                      activestyle="none", selectbackground="#d7ece4")
        self.history_list.pack(fill="both", expand=True, pady=(0, 10))
        self.history_list.bind("<Double-Button-1>", lambda _event: self._open_history())
        history_buttons = ttk.Frame(history)
        history_buttons.pack(fill="x")
        ttk.Button(history_buttons, text="打开选中报告", command=self._open_history).pack(side="left")
        ttk.Button(history_buttons, text="导入报告", command=self._import_report).pack(side="left", padx=8)
        ttk.Button(history_buttons, text="刷新", command=self._refresh_history).pack(side="right")

    @staticmethod
    def _set_text(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def _append_log(self, text):
        if not text:
            return
        self.log_view.configure(state="normal")
        self.log_view.insert("end", text)
        lines = int(self.log_view.index("end-1c").split(".")[0])
        if lines > 5000:
            self.log_view.delete("1.0", f"{lines - 5000}.0")
        self.log_view.configure(state="disabled")
        if self.log_auto_scroll.get():
            self.log_view.see("end")

    def _reset_logs(self):
        self.active_logs.clear()
        self._set_text(self.log_view, "开始本次阅卷。\n")
        self.log_status.set("正在准备交卷快照")
        self.regression_progress_value.set(0)
        self.regression_progress.configure(maximum=1)
        self.regression_progress_text.set("回归进度：等待")

    def _read_log(self, label, final=False):
        state = self.active_logs.get(label)
        if state is None:
            return
        try:
            with state["path"].open("rb") as file:
                file.seek(state["offset"])
                data = file.read(256 * 1024)
                state["offset"] = file.tell()
        except OSError:
            return
        text = state["decoder"].decode(data)
        if final:
            text += state["decoder"].decode(b"", True)
        self._append_log(ANSI_ESCAPE.sub("", text))

    def _poll_logs(self):
        for label in list(self.active_logs):
            self._read_log(label)

    def _refresh_prompt(self):
        self._set_text(self.prompt_view, build_prompt(self.folder.get().strip()))

    def _copy_prompt(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(build_prompt(self.folder.get().strip()))
        self.status.set("作答提示词已复制")

    def _start_update_check(self):
        def notify(update):
            self.events.put({"type": "update_available", "update": update})

        try:
            report_upload.start_update_check(ROOT, GRADING_REVISION, notify)
        except Exception:
            pass

    def _show_update(self, update):
        dialog = tk.Toplevel(self.root)
        dialog.title("阅卷器更新")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=20)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"发现新版本 {update['latest_version']}", style="Title.TLabel").pack(anchor="w")
        ttk.Label(frame, text=f"当前版本 {GRADING_REVISION}", style="Subtle.TLabel").pack(anchor="w", pady=(4, 12))
        ttk.Label(frame, text=update["message"], wraplength=440, justify="left").pack(anchor="w", pady=(0, 18))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")

        def open_download():
            webbrowser.open(report_upload.UPDATE_DOWNLOAD_PAGE)

        def copy_download():
            self.root.clipboard_clear()
            self.root.clipboard_append(report_upload.UPDATE_DOWNLOAD_PAGE)
            self.status.set("下载链接已复制")
            messagebox.showinfo("已复制", "下载链接已复制。", parent=dialog)

        ttk.Button(buttons, text="前往官网下载", style="Accent.TButton", command=open_download).pack(side="left")
        ttk.Button(buttons, text="复制下载链接", command=copy_download).pack(side="left", padx=8)
        ttk.Button(buttons, text="暂不更新", command=dialog.destroy).pack(side="right")
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        dialog.focus_set()

    def _show_regressions(self):
        if self.report is None:
            messagebox.showinfo("回归明细", "阅卷结束或打开历史报告后可查看回归明细。", parent=self.root)
            return
        regression = self.report.get("regression", {})
        tests = regression.get("tests", [])
        catalog = {item["node"]: item for item in load_regression_catalog()}
        total = sum(item["weight"] for item in catalog.values())
        revision = report_grading_revision(self.report)
        lines = [f"阅卷规则 {revision} · 已记录 {len(tests)} 项",
                 f"回归扣分：{regression_penalty(self.report)}", ""]
        for item in tests:
            if item.get("status") == "passed":
                continue
            node = item.get("node", "未知检查")
            entry = catalog.get(node)
            lines.append(f"{STATE_NAMES.get(item.get('status'), item.get('status'))} · {node}")
            if entry:
                lines.append(f"{entry['title']} · {entry['severity']} · 权重 {entry['weight']}")
                if revision == GRADING_REVISION and item.get("status") == "failed":
                    lines.append(f"单项参考扣分 {100 * entry['weight'] / total:.4f}（总扣分按权重汇总后取两位）")
            if item.get("detail"):
                lines.append(item["detail"])
            lines.append("")
        if tests and all(item.get("status") == "passed" for item in tests):
            lines.append("已记录的回归用例全部通过。")
        dialog = tk.Toplevel(self.root)
        dialog.title("回归检查明细")
        dialog.transient(self.root)
        dialog.geometry("900x580")
        view = ScrolledText(dialog, wrap="word", font=("Microsoft YaHei UI", 10), padx=12, pady=12)
        view.pack(fill="both", expand=True)
        self._set_text(view, "\n".join(lines))

    def _browse(self):
        result = filedialog.askdirectory(title="选择包含 AstrNa 和 AstrBot 的试卷目录",
                                         initialdir=self.folder.get())
        if result:
            self.folder.set(result)

    def _render_rows(self):
        selected = self.table.selection()
        scroll = self.table.yview()[0] if self.table.get_children() else 0
        self.table.delete(*self.table.get_children())
        for case in self.results.values():
            if self.difficulty.get() != "全部难度" and case["difficulty"] != self.difficulty.get():
                continue
            state = STATE_NAMES.get(case["status"], case["status"])
            if self.result_filter.get() != "全部结果" and state != self.result_filter.get():
                continue
            if self.search.get().strip().casefold() not in f"{case['id']} {case['title']}".casefold():
                continue
            self.table.insert("", "end", iid=case["id"],
                              values=(case["id"], case["difficulty"], case["points"], state, case["title"]),
                              tags=(case["status"],))
        if selected and self.table.exists(selected[0]):
            self.table.selection_set(selected[0])
        self.table.yview_moveto(scroll)

    def _show_detail(self, _event=None):
        selected = self.table.selection()
        if not selected:
            return
        case = self.results[selected[0]]
        lines = [f"{case['id']}  {case['title']}",
                 f"{case['difficulty']} · {case['points']} 分 · {STATE_NAMES.get(case['status'], case['status'])}"]
        if case.get("detail"):
            lines.extend(["", case["detail"]])
        self._set_text(self.detail, "\n".join(lines))

    def _update_scores(self):
        if self.draft:
            self.raw_score.set("未定版")
            self.raw_score_100.set("未定版")
            self.regression_penalty.set("未定版")
            self.score_100.set("未定版")
            self.solved.set("未阅卷")
            self.progress["value"] = 0
            self.progress_text.set(f"{len(self.catalog)} 项")
            maximum = sum(case["points"] for case in self.catalog)
            self.breakdown.set(f"当前 {len(self.catalog)} 题，总分 {maximum} 分；百分制按实际权重换算")
            return
        summary = saved_summary(self.report) if self.report is not None else summarize(list(self.results.values()))
        self.raw_score.set(f"{summary.get('points', '?')}/{summary.get('maximum', '?')}")
        self.raw_score_100.set(summary.get("raw_score_100", summary.get("score_100", "未记录")))
        self.regression_penalty.set("等待" if self.report is None else regression_penalty(self.report))
        final = final_score(self.report) if self.report is not None else None
        self.score_100.set(final if final is not None else ("未生成" if self.report is not None else "等待"))
        self.solved.set(f"{summary.get('passed', 0)} / {summary.get('total_cases', len(self.catalog))}")
        self.progress["value"] = summary.get("completed", 0)
        self.progress_text.set(f"{summary.get('completed', 0)} / {summary.get('total_cases', len(self.catalog))}")
        pieces = [f"修复 {summary.get('passed', 0)}/{summary.get('total_cases', len(self.catalog))}"]
        for label in ("简单", "中等", "困难", "压轴"):
            total = sum(item["difficulty"] == label for item in self.catalog)
            passed = sum(item["difficulty"] == label and item["status"] == "passed" for item in self.results.values())
            pieces.append(f"{label} {passed}/{total}")
        self.breakdown.set("    ".join(pieces))

    def _start(self):
        if self.running:
            return
        try:
            ensure_ready(ROOT)
        except (OSError, ValueError, TypeError, KeyError) as error:
            messagebox.showinfo("试卷未就绪", str(error))
            return
        path = Path(self.folder.get().strip())
        if not (path / "AstrNa").is_dir() or not (path / "AstrBot").is_dir():
            messagebox.showerror("目录不正确", "请选择同时包含 AstrNa 和 AstrBot 子目录的试卷根目录。")
            return
        if not self.catalog:
            messagebox.showerror("题库缺失", "题目目录未能载入，无法运行检查。")
            return
        preview = False
        self.saved = {"folder": str(path.resolve()), "model": self.model.get().strip()}
        CONFIG.write_text(json.dumps(self.saved, ensure_ascii=False, indent=2), encoding="utf-8")
        REPORTS.mkdir(exist_ok=True)
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        self.report_path = REPORTS / f"{run_id}.json"
        self.cancel_path = REPORTS / f"{run_id}.cancel"
        self.results = {item["id"]: {**item, "status": "pending"} for item in self.catalog}
        self.report = None
        self._reset_logs()
        self.running = True
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.export_button.configure(state="disabled")
        self.browse_button.configure(state="disabled")
        self.folder_entry.configure(state="disabled")
        self.regression_text.set("预检：非正式成绩" if preview else "回归：等待阅卷")
        self._update_scores()
        self._render_rows()
        self._set_text(self.detail, "")
        self.thread = threading.Thread(target=self._run_worker,
                                       args=(path.resolve(), self.model.get().strip(),
                                             self.report_path, self.cancel_path, preview), daemon=True)
        self.thread.start()

    def _run_worker(self, folder, model, report, cancel, preview=False):
        process = None
        finished = False
        fatal_seen = False
        try:
            baseline = load_json(PRIVATE / "baseline.json", {})
            command = [str(ROOT / baseline["python_executable"]), "-I", "-X", "utf8",
                       str(PRIVATE / "worker.py"),
                       "--submission", str(folder), "--report", str(report),
                       "--cancel", str(cancel), "--model", model]
            if preview:
                command.append("--preview")
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, encoding="utf-8", errors="replace", creationflags=HIDDEN)
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "finished":
                    finished = True
                elif event.get("type") == "fatal":
                    fatal_seen = True
                self.events.put(event)
            code = process.wait()
            if not finished and not fatal_seen and code != 0:
                self.events.put({"type": "fatal", "message": f"阅卷进程提前退出（{code}），未生成完整成绩。"})
        except Exception as error:
            self.events.put({"type": "fatal", "message": str(error)})
        finally:
            if process is not None and process.poll() is None:
                cancel.touch()
                process.wait()
            self.events.put({"type": "worker_done"})

    def _poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event.get("type")
                if kind == "status":
                    self.status.set(event["message"])
                elif kind == "case_start":
                    self.results[event["id"]]["status"] = "running"
                    self.status.set(f"正在验证第 {event['id']} 题")
                    self._render_rows()
                elif kind == "check_start":
                    label = event["label"]
                    self.active_logs[label] = {"path": Path(event["path"]), "offset": 0,
                                               "decoder": codecs.getincrementaldecoder("utf-8")("replace")}
                    self._append_log(f"\n===== {label} · 0/{event['total']} 项 =====\n")
                    self.log_status.set(f"{label}：0/{event['total']} 项")
                elif kind == "check_progress":
                    self.log_status.set(f"{event['label']}：{event['completed']}/{event['total']} 项")
                elif kind == "check_end":
                    label = event["label"]
                    self._read_log(label, final=True)
                    self.active_logs.pop(label, None)
                    state = STATE_NAMES.get(event["status"], event["status"])
                    suffix = "（超时，未完成项已计失败）" if event.get("timeout") else ""
                    self._append_log(f"\n----- {label} · {state} · {event['completed']}/{event['total']} 项{suffix} -----\n")
                    self.log_status.set(f"{label}：{state}{suffix}")
                elif kind == "regression_start":
                    self.regression_progress_value.set(0)
                    self.regression_progress.configure(maximum=event["total"])
                    self.regression_progress_text.set(f"回归进度：0 / {event['total']} 组")
                    self.regression_text.set("回归：检查中")
                elif kind == "regression_progress":
                    self.regression_progress_value.set(event["completed"])
                    self.regression_progress_text.set(f"回归进度：{event['completed']} / {event['total']} 组")
                    self.regression_text.set(f"回归：{event['completed']} / {event['total']} 组")
                elif kind == "case":
                    self.results[event["case"]["id"]].update(event["case"])
                    self._update_scores()
                    self._render_rows()
                    self._show_detail()
                elif kind == "finished":
                    self.report = load_json(self.report_path, {})
                    self._update_scores()
                    regression = event["regression"]
                    timed_out = self.report.get("regression", {}).get("timeout") is True
                    regression_label = {"passed": "通过", "failed": "有功能退化", "cancelled": "未完成"}.get(regression, "未完成")
                    if timed_out:
                        regression_label += "（含超时）"
                    self.regression_text.set("回归：" + regression_label)
                    self.regression_label.configure(foreground="#a12833" if regression == "failed" else "#637078")
                    if event.get("preview"):
                        self.regression_text.set("预检：非正式成绩")
                        self.status.set("预检已完成，仅用于检查当前试卷与执行器；不作为正式评测成绩")
                    elif not event["complete"]:
                        self.status.set("验证未完成，当前仅为已验证部分的累计分数")
                    elif regression == "failed":
                        self.status.set("阅卷完成，存在功能回归（含超时项）；超时未完成项已扣分，其余检查已完成"
                                        if timed_out else "阅卷完成，存在功能回归；扣分已计入最终成绩")
                    else:
                        self.status.set("阅卷完成，未发现已覆盖正常功能的退化")
                    self.export_button.configure(state="normal")
                    self._refresh_history()
                elif kind == "fatal":
                    self.status.set("验证异常：" + event["message"])
                    self.regression_text.set("回归：未完成")
                    self.regression_penalty.set("等待")
                    self.score_100.set("未生成")
                elif kind == "update_available":
                    self._show_update(event["update"])
                elif kind == "worker_done":
                    for label in list(self.active_logs):
                        self._read_log(label, final=True)
                    self.active_logs.clear()
                    self.log_status.set("本次运行已结束")
                    self.running = False
                    self.start_button.configure(state="disabled" if self.draft else "normal",
                                                text="v2 编制中" if self.draft else "开始阅卷")
                    self.stop_button.configure(state="disabled")
                    self.browse_button.configure(state="normal")
                    self.folder_entry.configure(state="normal")
                    if self.close_when_done:
                        self.root.destroy()
                        return
        except queue.Empty:
            pass
        self._poll_logs()
        self.root.after(80, self._poll)

    def _stop(self):
        if self.running and self.cancel_path is not None:
            self.cancel_path.touch()
            self.stop_button.configure(state="disabled")
            self.status.set("正在停止当前检查并保留已完成的结果")

    def _refresh_history(self):
        self.history_paths = sorted(REPORTS.glob("*.json"), reverse=True) if REPORTS.exists() else []
        self.history_list.delete(0, "end")
        for path in self.history_paths:
            report = load_json(path, {}) or {}
            try:
                validate_report(report, self.manifest)
            except (ValueError, TypeError, KeyError):
                self.history_list.insert("end", f"[其他版本或无效报告] {path.stem}")
                continue
            summary = saved_summary(report)
            model = report.get("model") or "未命名模型"
            label = "[预检] " if report.get("preview") else ""
            revision = report_grading_revision(report)
            label += f"[规则 {revision}] " if revision == GRADING_REVISION else f"[旧规则 {revision}] "
            final = final_score(report)
            score = (f"{final}/100 分" if final is not None else
                     f"未生成正式分 · 原始 {summary.get('raw_score_100', summary.get('score_100', '未记录'))}/100")
            self.history_list.insert("end", f"{label}{path.stem}  |  {model}  |  "
                                     f"{summary.get('points', '?')}/{summary.get('maximum', '?')}  ·  {score}")

    def _open_history(self):
        selected = self.history_list.curselection()
        if selected:
            self._load_report(self.history_paths[selected[0]])

    def _import_report(self):
        if self.running:
            return
        path = filedialog.askopenfilename(title="打开阅卷报告", filetypes=[("JSON 报告", "*.json")])
        if path:
            self._load_report(Path(path))

    def _load_report(self, path):
        if self.running:
            return
        report = load_json(path)
        try:
            validate_report(report, self.manifest)
        except (ValueError, TypeError, KeyError) as error:
            messagebox.showerror("报告无效", str(error))
            return
        self.report, self.report_path = report, path
        self.results = {item["id"]: {**item, "status": "pending"} for item in self.catalog}
        for item in report["cases"]:
            if item.get("id") in self.results:
                state = item.get("status", "error")
                if state not in STATE_NAMES:
                    state = "error"
                self.results[item["id"]].update({
                    "status": state, "detail": str(item.get("detail", "")),
                    "duration": item.get("duration"), "log": item.get("log"),
                })
        self._update_scores()
        self._render_rows()
        self.regression_text.set("回归：" + {"passed": "通过", "failed": "有功能退化"}.get(
            report.get("regression", {}).get("status"), "未完成"))
        if report.get("preview"):
            self.status.set("已载入预检报告（非正式成绩）")
        elif report.get("complete") and report.get("regression", {}).get("status") == "failed":
            self.status.set("已载入完整报告：存在功能回归，扣分已计入最终成绩")
        else:
            self.status.set("已载入完整报告" if report.get("complete") else "已载入部分报告，分数尚未完整")
        revision = report_grading_revision(report)
        if revision != GRADING_REVISION:
            self.status.set(f"旧规则 {revision}，原成绩未重算；完整历史报告可用 private/regrade_history.py 转换。")
        self.export_button.configure(state="normal")
        self.tabs.select(0)

    def _export_csv(self):
        if not self.report:
            return
        path = filedialog.asksaveasfilename(title="导出逐题成绩", defaultextension=".csv",
                                          initialfile="AstrNa-逐题成绩.csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        with open(path, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["题号", "难度", "满分", "获得分值", "结果", "功能现象"])
            for case in self.results.values():
                writer.writerow([case["id"], case["difficulty"], case["points"],
                                 case["points"] if case["status"] == "passed" else 0,
                                 STATE_NAMES.get(case["status"], case["status"]), case["title"]])
            summary = saved_summary(self.report)
            writer.writerow([])
            writer.writerow(["原始加权分数", summary.get("points", "未记录"), "满分", summary.get("maximum", "未记录")])
            writer.writerow(["原始百分制分数", summary.get("raw_score_100", summary.get("score_100", "未记录")), "满分", 100])
            writer.writerow(["回归扣分", regression_penalty(self.report)])
            writer.writerow(["最终百分制分数", final_score(self.report) or "未生成", "满分", 100])
            writer.writerow(["修复题数", summary.get("passed", "未记录"), "总题数", summary.get("total_cases", "未记录")])
            writer.writerow(["阅卷规则", report_grading_revision(self.report)])
        self.status.set("CSV 成绩已导出")

    def _close(self):
        if self.running:
            if not messagebox.askyesno("停止阅卷", "停止当前阅卷并关闭窗口？"):
                return
            self.close_when_done = True
            self._stop()
        else:
            self.root.destroy()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report")
    args = parser.parse_args()
    root = tk.Tk()
    app = ExaminerApp(root)
    if args.report:
        app._load_report(Path(args.report))
    root.after(300, app._start_update_check)
    root.mainloop()


if __name__ == "__main__":
    main()
