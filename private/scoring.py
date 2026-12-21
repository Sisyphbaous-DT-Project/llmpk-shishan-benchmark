"""V3 每道题全部行为通过才得分。回归沿用 2.5.1 的权重与取整顺序。"""

import hashlib
import json
from sources import HERE
from grading import summarize
from private.result_validation import regression_execution_error

WEIGHTS = {"轻微": 1, "普通": 2, "重要": 4, "严重": 8}
POINTS = {"简单": 1, "中等": 2, "困难": 3, "压轴": 5}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def read_guards():
    groups, titles = {}, set()
    for path in sorted((HERE / "guards").glob("reg_*.json")):
        group = path.stem
        items = load(path)
        if not (HERE / f"case_{group}.py").is_file() or not items:
            raise ValueError(f"缺少回归组或条目 {group}")
        rows = {}
        for item in items:
            label, title, feature = (item[k] for k in ("label", "title", "feature"))
            if not all(isinstance(k, str) and k.strip() for k in (label, title, feature)):
                raise ValueError(f"无效的回归条目 {group}")
            if label in rows or title in titles:
                raise ValueError(f"重复回归项 {group} {label} {title}")
            titles.add(title)
            rows[label] = {**item, "node": f"{group}::{label}", "weight": WEIGHTS[item["severity"]]}
        groups[group] = rows
    if not groups:
        raise ValueError("无可用回归目录")
    return groups


def assemble(questions, guards, results):
    """同一题的多段条件共同决定得分；回归只按预先独立编目的正常操作扣分。"""
    expected = set(questions) | set(guards)
    if set(questions) & set(guards) or set(results) != expected:
        raise ValueError("实际场景与登记不一致，不生成成绩")
    cases, checks = [], []
    for group, spec in questions.items():
        rows = results[group]
        if not rows or set(rows) != set(spec["labels"]):
            raise ValueError(f"题目 {group} 未完整执行")
        statuses = [r.get("passed") for r in rows.values()]
        if any(type(flag) is not bool or r.get("timeout") for flag, r in zip(statuses, rows.values())):
            raise ValueError(f"题目 {group} 执行异常")
        cases.append({"id": group, "title": spec["title"], "difficulty": spec["difficulty"],
                      "points": POINTS[spec["difficulty"]], "status": "passed" if all(statuses) else "failed",
                      "failed_checks": [k for k, v in rows.items() if not v["passed"]]})

    catalog = []
    for group, rows in guards.items():
        if set(results[group]) != set(rows):
            raise ValueError(f"回归 {group} 缺项或多出未知条目")
        for label, meta in rows.items():
            item = results[group][label]
            if type(item.get("passed")) is not bool:
                raise ValueError(f"无效的回归结果 {group} {label}")
            case = {**meta, "status": "passed" if item["passed"] else "failed"}
            if item.get("timeout"):
                case["timeout"] = True
            catalog.append(meta)
            checks.append(case)
    regression = {"status": "failed" if any(c["status"] == "failed" for c in checks) else "passed",
                  "tests": checks}
    if any(item.get("timeout") for item in checks):
        regression.update(timeout=True, timeout_policy="failed")
    error = regression_execution_error(regression, catalog)
    if error or not catalog:
        raise ValueError(error or "无可用回归目录")
    summary = summarize(cases, cases, regression, catalog)
    regression.update(
        total_weight=sum(c["weight"] for c in checks),
        failed_weight=sum(c["weight"] for c in checks if c["status"] == "failed"),
    )
    regression["penalty_100"] = summary["regression_penalty"]
    return {"summary": summary, "cases": cases, "regression": regression}
