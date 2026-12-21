"""V3 固定题库、回归目录和本地验证记录。"""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from grading import summarize
from options import metadata
from private.result_validation import regression_execution_error

ROOT = Path(__file__).resolve().parent
GRADING_REVISION = "3.0.0"
WEIGHTS = {"简单": 1, "中等": 2, "困难": 3, "压轴": 5}
REGRESSION_WEIGHTS = {"轻微": 1, "普通": 2, "重要": 4, "严重": 8}
PHASES = ("catalog", "coupling", "regression", "fairness", "portable")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def manifest_digest(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def regression_catalog_digest(root=ROOT):
    return manifest_digest(read(root / "private/regression_catalog.json"))


def load_regression_catalog(root=ROOT):
    data = read(root / "private/regression_catalog.json")
    items = data["tests"]
    if (data["format"] != 1 or data["weights"] != REGRESSION_WEIGHTS or len(items) != 306
            or len({item["node"] for item in items}) != len(items)):
        raise ValueError("回归目录数量、节点或等级不一致")
    rows = [{**item, "weight": REGRESSION_WEIGHTS[item["severity"]]} for item in items]
    if sum(item["weight"] for item in rows) != 991:
        raise ValueError("回归权重与 V3 目录不符")
    return rows


def load_manifest(root=ROOT):
    data = read(root / "private/direct_manifest.json")
    items = data["cases"]
    if (data["format"] != 3 or data["benchmark_version"] != GRADING_REVISION
            or len({c["id"] for c in items}) != 50 or len({c["entry"] for c in items}) != 50
            or Counter(c["difficulty"] for c in items) != {"简单": 9, "中等": 17, "困难": 18, "压轴": 6}):
        raise ValueError("V3 题库的数量、版本或难度分布不正确")
    for c in items:
        if (not re.fullmatch(r"\d{3}", c["id"]) or c["points"] != WEIGHTS[c["difficulty"]]
                or not c["labels"] or len(set(c["labels"])) != len(c["labels"]) or not c["title"]
                or not c["parts"] or len(set(c["parts"])) != len(c["parts"])
                or not (root / "private" / ("case_" + c["entry"].split(".")[0] + ".py")).is_file()):
            raise ValueError(f"题目目录不完整 {c['id']}")
    return data


def public_catalog(manifest):
    return [{k: c[k] for k in ("id", "title", "difficulty", "points")} for c in manifest["cases"]]


def fingerprints(root=ROOT):
    private = root / "private"
    items = [*root.glob("*.py"), *root.glob("*.pyw"), *root.glob("*.bat"), root / "作答提示词.txt",
             *root.glob("interface/*.*"), *root.glob("desktop/*.*"), *root.glob("runtime/desktop/*.*"),
             root / "runtime/python/python.exe", root / "runtime/node/node.exe",
             root / "runtime/python/Lib/site-packages/sitecustomize.py",
             *private.glob("*.py"), *private.glob("*.mjs"), *private.glob("guards/*.json"),
             private / "direct_manifest.json", private / "regression_catalog.json",
             private / "repair_map.json", private / "legacy_v2.json", private / "dom/package-lock.json",
             root / "runtime/python/python312._pth"]
    return {f.relative_to(root).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(items)}


def ensure_ready(root=ROOT):
    private = root / "private"
    if not (private / "ready.json").is_file():
        raise ValueError("这份阅卷器还没有通过完整验证。")
    ready = read(private / "ready.json")
    manifest = load_manifest(root)
    if (manifest["status"] != "ready" or ready["version"] != GRADING_REVISION
            or ready["manifest"] != manifest_digest(manifest)
            or ready["regression"] != regression_catalog_digest(root)
            or ready["sources"] != fingerprints(root)):
        raise ValueError("阅卷文件或目录与验证记录不同，请使用同一版本的完整包。")
    for phase in PHASES:
        path = private / "evidence" / (phase + ".json")
        if ready["evidence"][phase] != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError("验证记录与就绪文件不符 " + phase)
    return manifest


def report_grading_revision(report):
    return report.get("grading_revision", "未知")


def validate_report(report, manifest, root=ROOT):
    if (not isinstance(report, dict) or report.get("format") != 2
            or report.get("benchmark_version") != GRADING_REVISION
            or report_grading_revision(report) != GRADING_REVISION
            or report.get("manifest_sha256") != manifest_digest(manifest)
            or report.get("regression_catalog_sha256") != regression_catalog_digest(root)):
        raise ValueError("报告不是当前 V3 题库和回归目录生成的")
    metadata(report)
    if not isinstance(report.get("snapshot_sha256"), str) or not re.fullmatch("[0-9a-f]{64}", report["snapshot_sha256"]):
        raise ValueError("缺少交卷指纹")
    expected = {c["id"]: c for c in public_catalog(manifest)}
    cases = report["cases"]
    if not isinstance(cases, list) or len(cases) != len(expected):
        raise ValueError("报告题目数量有误")
    for case in cases:
        if expected.pop(case["id"], None) != {k: case[k] for k in ("id", "difficulty", "title", "points")}:
            raise ValueError("报告题号、名称或分值与 V3 目录不符")
    if report.get("complete") is not True:
        if report.get("summary", {}).get("score_100") is not None:
            raise ValueError("未跑完的报告不能产生最终成绩")
        return
    if report.get("preview") is not False or any(c.get("status") not in ("passed", "failed") for c in cases):
        raise ValueError("预检或未完成的答卷没有正式成绩")
    catalog = load_regression_catalog(root)
    regression = report["regression"]
    if issue := regression_execution_error(regression, catalog):
        raise ValueError(issue)
    fixed = {r["node"]: r for r in catalog}
    for row in regression["tests"]:
        if any(row.get(k) != v for k, v in fixed[row["node"]].items()):
            raise ValueError("回归条目与固定目录不符")
    summary = summarize(cases, manifest["cases"], regression, catalog)
    failed = sum(fixed[r["node"]]["weight"] for r in regression["tests"] if r["status"] == "failed")
    if (report["summary"] != summary or regression["penalty_100"] != summary["regression_penalty"]
            or regression["total_weight"] != sum(t["weight"] for t in catalog)
            or regression["failed_weight"] != failed):
        raise ValueError("成绩与逐项复算结果不一致")
