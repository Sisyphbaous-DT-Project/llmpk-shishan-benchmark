"""小型计分反例，不读答卷，也不计入任何成绩。"""

import json
import tempfile
import unittest
from pathlib import Path

from execute import timed_out, validate_observation
from outcomes import equivalent
from scoring import WEIGHTS, assemble


class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.questions = {str(i): {"difficulty": "简单", "title": f"演示 {i}", "labels": ["a", "b"]}
                          for i in range(32)}
        levels = ["轻微", "轻微", "普通", "重要", "严重", "严重", "严重"]
        checks = {str(i): {"node": f"group::{i}", "weight": WEIGHTS[name], "severity": name}
                  for i, name in enumerate(levels)}
        self.guards = {"group": checks}
        self.results = {k: {"a": {"passed": True}, "b": {"passed": k == "0"}} for k in self.questions}
        self.results["group"] = {k: {"passed": True} for k in checks}

    def summary(self):
        return assemble(self.questions, self.guards, self.results)["summary"]

    def test_round_separately_then_subtract(self):
        self.results["group"]["2"]["passed"] = False
        scores = self.summary()
        self.assertEqual((scores["points"], scores["raw_score_100"], scores["regression_penalty"],
                          scores["score_100"]), (1, "3.13", "6.25", "-3.12"))

    def test_all_severities(self):
        self.assertEqual(WEIGHTS, {"轻微": 1, "普通": 2, "重要": 4, "严重": 8})
        for k, percent in zip(("0", "2", "3", "4"), ("3.13", "6.25", "12.50", "25.00"), strict=True):
            self.results["group"][k]["passed"] = False
            self.assertEqual(self.summary()["regression_penalty"], percent)
            self.results["group"][k]["passed"] = True
        for item in self.results["group"].values():
            item["passed"] = False
        self.assertEqual(self.summary()["score_100"], "-96.87")

    def test_missing_and_unconfirmed(self):
        original = self.results["group"]["0"]
        for item in ({"passed": None}, {"passed": "skipped"}, {"passed": True, "timeout": True}):
            self.results["group"]["0"] = item
            with self.assertRaises(ValueError):
                self.summary()
        self.results["group"]["0"] = original
        self.results["1"].pop("b")
        with self.assertRaises(ValueError):
            self.summary()
        self.results["1"]["b"] = {"passed": True}
        self.results["group"].pop("0")
        with self.assertRaises(ValueError):
            self.summary()

    def test_timeout(self):
        labels = list(self.results["group"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.jsonl"
            entries = [json.dumps([key, {"passed": key != "0"}]) + "\n" for key in labels]
            path.write_text("".join(entries[:4]) + "[", encoding="utf-8")
            self.results["group"] = timed_out(labels, path)
            self.assertEqual(self.summary()["regression_penalty"], "78.13")
            path.write_text("".join(entries), encoding="utf-8")
            self.results["group"] = timed_out(labels, path)
            self.assertEqual(self.summary()["regression_penalty"], "28.13")
            path.write_text(entries[0] * 2, encoding="utf-8")
            with self.assertRaises(ValueError):
                timed_out(labels, path)

    def test_invalid_outcome(self):
        for item in ({"passed": False, "timeout": True}, {"passed": True, "skipped": True},
                     {"passed": 1}, {"passed": None}, {"passed": True, "error": "failed"}):
            with self.assertRaises(ValueError):
                validate_observation(item)
        self.results["group"]["unknown"] = {"passed": True}
        with self.assertRaises(ValueError):
            self.summary()

    def test_semantics(self):
        self.assertTrue(equivalent({"a": [1, 2], "b": 0.0}, {"b": 0, "a": (1.0, 2)}))
        self.assertFalse(equivalent({"value": 0}, {"value": False}))
        self.assertFalse(equivalent(["a", "b"], ["b", "a"]))


def run():
    tests = unittest.defaultTestLoader.loadTestsFromTestCase(ScoringTests)
    result = unittest.TextTestRunner(verbosity=1).run(tests)
    if not result.wasSuccessful():
        raise RuntimeError("计分自测失败")
