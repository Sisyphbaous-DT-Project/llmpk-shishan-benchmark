"""跨页测试信息、计分调度与上传的边界。全部使用离线样本。"""

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app import Examiner, saved_limits
from assessment import assess, load_suite, schedule
from private import legacy_reports
from manifest import load_manifest, manifest_digest, regression_catalog_digest, validate_report
from options import choices, field_errors, metadata, recommended, validate_workers
from report_upload import process, sanitize_report
from scoring import assemble


class DesktopTests(unittest.TestCase):
    def test_worker_does_not_inherit_desktop_input(self):
        # 父进程保留未关闭的命令管道，与桌面桥的工作条件一致。
        program = """
import sys, threading
from pathlib import Path
import execute
folder = Path(sys.argv[1])
execute.HERE = folder
threading.Thread(target=sys.stdin.buffer.readline).start()
try:
    result = execute.execute(folder, folder / 'sample', 'probe', timeout=5)
    assert result['input']['passed']
    print('complete', flush=True)
except Exception:
    print('failed', flush=True)
    raise
"""
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "sample").mkdir()
            (root / "worker.py").write_text(
                'import sys, json\nfrom pathlib import Path\n'
                'Path(sys.argv[-1]).write_text(json.dumps({"input": {"passed": sys.stdin.read() == ""}}))',
                encoding="utf8")
            with subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", "-c", program, name],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as parent:
                try:
                    self.assertEqual(parent.stdout.readline().strip(), b"complete")
                finally:
                    parent.stdin.close()
                self.assertEqual(parent.wait(timeout=8), 0)

    def test_catalog_and_inputs(self):
        result = choices({
            "models": [{"name": n, "provider": "示例", "effort": v}
                       for n, v in (("Demo Model", "Max"), (" demo  model", "High"))],
            "harnesses": ["Codex", " codex ", "其他"], "efforts": ["Thinking"],
        })
        self.assertEqual(result["models"], [{"name": "Demo Model", "provider": "示例"}])
        self.assertEqual(result["harnesses"], ["Codex"])
        self.assertTrue({"None", "Minimal", "Persistent", "Max"} <= set(result["efforts"]))
        values = dict(provider="示例厂商", model="自定义模型", effort="None", harness="私有工具")
        self.assertEqual(metadata(values), dict(values, gray=False))
        self.assertEqual(metadata(dict(values, notes=" ")), dict(values, gray=False))
        for field in values:
            for bad in ("", "  ", None, "其他（手动输入）"):
                self.assertIn(field, field_errors({**values, field: bad}))
        self.assertIn("notes", field_errors(dict(values, notes="长" * 2001)))

    def test_hardware_and_saved_limits(self):
        self.assertEqual(recommended(2, 800), {"questions": 1, "regressions": 1})
        self.assertLessEqual(sum(recommended(128, 2400).values()), 4)
        normal = recommended(16, 16384)
        self.assertGreater(sum(normal.values()), 4)
        manual = {"questions": 4, "regressions": 1}
        self.assertEqual(saved_limits({"manual": True, "workers": manual}, normal), (manual, True))
        self.assertEqual(saved_limits({"manual": False, "workers": manual}, normal), (normal, False))
        for n in (True, "2", 0, -1, 51):
            with self.assertRaises(ValueError):
                validate_workers(dict(manual, questions=n))

    def test_lend_either_way(self):
        for small in ("q", "r"):
            # 让较长队列的一侧保持忙碌，另一边先结束，必须在总数不变时借到两个名额。
            args = [[label + str(i) for i in range(2 if label == small else 5)] for label in ("q", "r")]
            release = threading.Event()
            seen = []

            def begin(key, active):
                seen.append(active)
                if max(active) == 4:
                    release.set()

            def run(key):
                if not key.startswith(small):
                    self.assertTrue(release.wait(4))
                return key

            def finish(key, future):
                self.assertEqual(future.result(), key)

            schedule(*args, {"questions": 2, "regressions": 2}, run, begin, finish, lambda: False)
            self.assertIn((2, 2), seen)
            self.assertIn((0, 4) if small == "q" else (4, 0), seen)
            self.assertEqual(max(sum(pair) for pair in seen), 4)
            self.assertEqual(len(seen), 7)

    def test_cancel_after_last_check(self):
        questions, guards = load_suite()
        all_labels = {q["entry"]: q["labels"] for q in questions.values()} | guards
        observed = []

        def simulate(work, source, group, **options):
            return {key: {"passed": True} for key in all_labels[group]}

        def observe(kind, **fields):
            if kind == "observation":
                observed.append(fields["name"])

        with patch("assessment.execute", simulate):
            report = assess(None, None, {"questions": 2, "regressions": 2}, observe,
                            lambda: len(observed) == len(all_labels))
        self.assertEqual(len(observed), len(all_labels))
        self.assertFalse(report["complete"] or report["accepted"])
        self.assertIsNone(report["summary"]["score_100"])

    def test_legacy_separate_and_repeatable(self):
        with tempfile.TemporaryDirectory() as directory:
            old = Path(directory) / "V2" / "reports"
            new = Path(directory) / "V3" / "reports"
            old.mkdir(parents=True)
            record = {"format": 2, "benchmark_version": "2.0.0", "created_at": "2026-10-01T00:00:00+00:00",
                      "manifest_sha256": legacy_reports.catalog()["manifest"], "complete": False,
                      "summary": {"total_cases": 34, "maximum": 84, "points": 0, "passed": 0},
                      "regression": {"status": "cancelled"}, "cases": []}
            raw = json.dumps(record).encode()
            (old / "first.json").write_bytes(raw)
            (old / "bad.json").write_bytes(b"invalid")
            result = legacy_reports.migrate(old.parent, new)
            self.assertEqual((result["imported"], result["skipped"], result["incomplete"]), (1, 1, 1))
            self.assertEqual(legacy_reports.migrate(old, new)["duplicates"], 1)
            self.assertFalse(list(new.glob("*.json")))
            self.assertEqual(next((new / "legacy").glob("*.json")).read_bytes(), raw)
            self.assertEqual((old / "first.json").read_bytes(), raw)
            events = []
            ui = Examiner(lambda kind, **data: events.append((kind, data)), offline=True)
            ui.open_report(old / "first.json")
            self.assertIsNone(ui.active)
            ui.handle({"type": "show_legacy"})
            self.assertEqual(events[-1][0], "report")
            self.assertTrue(events[-1][1]["history"])
            self.assertEqual(len(ui.active["cases"]), 34)
            self.assertEqual(ui.active["regression"]["total_tests"], 228)
            other = old / "second.json"
            other.write_text(json.dumps({**record, "model": "另一个模型"}), encoding="utf8")
            ui.open_report(other)
            self.assertNotEqual(ui.active["model"], ui.legacy_active["model"])
            ui.running = True
            with self.assertRaises(ValueError):
                ui.handle({"type": "show_legacy"})

    def test_report_and_upload(self):
        questions, guards = load_suite()
        observed = {k: {label: {"passed": True} for label in c["labels"]} for k, c in questions.items()}
        observed.update({k: {label: {"passed": True} for label in g} for k, g in guards.items()})
        observed["001"]["fallback.card"] = {"passed": False}
        report = dict(assemble(questions, guards, observed), format=2, complete=True, preview=False,
                      benchmark_version="3.0.0", grading_revision="3.0.0", model="示例",
                      provider="本机", effort="Persistent", harness="自建", notes="两行\n备注", gray=True,
                      snapshot_sha256="a" * 64, manifest_sha256=manifest_digest(load_manifest()),
                      regression_catalog_sha256=regression_catalog_digest())
        report["cases"][0]["detail"] = "不上传的错误现场"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "run.json"
            validate_report(report, load_manifest())
            clean = sanitize_report(report, root)
            self.assertEqual(clean["notes"], report["notes"])
            network_path = r"\\example-server\archive\run.txt，/home/qa/session/log；https://docs.invalid/demo"
            masked = sanitize_report(dict(report, notes=network_path), root)
            self.assertEqual(masked["notes"], "<path>，<path>；https://docs.invalid/demo")
            self.assertNotIn("detail", clean["cases"][0])
            with patch("report_upload.post", return_value=(201, {"id": 12})) as post:
                path.write_text(json.dumps(report), encoding="utf8")
                self.assertEqual(process(path, root, {"endpoint": "mock"})[0], "uploaded")
                for bad in (dict(complete=False), dict(preview=True), dict(provider=""), dict(harness=None),
                            dict(summary={}), dict(effort="")):
                    path.write_text(json.dumps({**report, **bad}), encoding="utf8")
                    self.assertIn(process(path, root, {"endpoint": "mock"})[0], {"skipped", "incomplete"})
                self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
