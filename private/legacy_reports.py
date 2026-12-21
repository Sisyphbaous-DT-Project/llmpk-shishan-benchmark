"""只读 V2 和 V2.5 的历史成绩。原始报告单独存放，不经过 V3 计分和上传。"""

from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import tempfile

RULES = ("2.0.0", "2.0.1", "2.0.2", "2.5.0", "2.5.1")
INVALID = (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError)


@lru_cache(maxsize=1)
def catalog():
    data = json.loads(Path(__file__).with_name("legacy_v2.json").read_text("utf8"))
    data["ids"] = {item["id"] for item in data["cases"]}
    data["tests"] = {item["node"]: item for item in data["tests"]}
    return data


def validate(record):
    spec = catalog()
    rule = record.get("grading_revision", "2.0.0")
    if (record.get("format") != 2 or record.get("benchmark_version") != "2.0.0"
            or record.get("manifest_sha256") != spec["manifest"] or rule not in RULES):
        raise ValueError("不是支持的 V2 或 V2.5 报告")
    if rule.startswith("2.5.") and record.get("regression_catalog_sha256") != spec["regression"]:
        raise ValueError("旧版回归目录不匹配")
    datetime.fromisoformat(record["created_at"])
    summary = record["summary"]
    if (type(record["complete"]) is not bool or summary["total_cases"] != 34 or summary["maximum"] != 84
            or type(summary["passed"]) is not int or type(summary["points"]) is not int
            or not isinstance(record.get("model") or "", str)):
        raise ValueError("旧版报告汇总不完整")
    rows = record["cases"]
    seen = {case["id"] for case in rows}
    if (not isinstance(rows, list) or len(seen) != len(rows) or not seen <= spec["ids"]
            or any(c.get("status") not in {"passed", "failed", "pending", "cancelled", "error", "skipped"}
                   for c in rows)):
        raise ValueError("旧版题目存在缺项、重复或未知状态")
    regression = record["regression"]
    tests = regression.get("tests") or []
    if not isinstance(tests, list) or any(not isinstance(r.get("node"), str) for r in tests):
        raise ValueError("旧版回归记录无效")
    if record["complete"]:
        if (record.get("preview") or seen != spec["ids"] or summary.get("score_100") is None
                or any(c["status"] not in {"passed", "failed"} for c in rows)
                or regression.get("status") not in {"passed", "failed"}):
            raise ValueError("旧版正式成绩缺少必要结果")
    return rule


def describe(record):
    rule = validate(record)
    return {"legacy": True, "model": record.get("model") or "未命名模型", "grading_revision": rule,
            "created_at": record["created_at"], "complete": record["complete"],
            "preview": bool(record.get("preview")), "summary": record["summary"]}


def detail(record):
    result = describe(record)
    spec = catalog()
    actual = {row["id"]: row for row in record["cases"]}
    result["cases"] = [{**item, "status": actual.get(item["id"], {}).get("status", "cancelled"),
                        "duration": actual.get(item["id"], {}).get("duration"),
                        "detail": str(actual.get(item["id"], {}).get("detail") or "")} for item in spec["cases"]]
    old = record["regression"]
    tests = []
    for row in old.get("tests") or []:
        known = spec["tests"].get(row["node"], {})
        severity = known.get("severity", "")
        tests.append({"node": row["node"], "title": known.get("title", row["node"]),
                      "severity": severity, "weight": spec["weights"].get(severity), "status": row.get("status"),
                      "timeout": bool(row.get("timeout")), "detail": str(row.get("detail") or "")})
    result["regression"] = {"status": old.get("status", "not_run"), "tests": tests,
                            "total_tests": len(spec["tests"]), "failed_weight": old.get("failed_weight"),
                            "total_weight": old.get("total_weight"), "penalty_100": old.get("penalty_100")}
    result["no_regression"] = old.get("status") == "passed"
    return result


def migrate(folder, reports):
    folder = Path(folder).resolve()
    source = folder if folder.name.lower() == "reports" else folder / "reports"
    if not source.is_dir():
        raise ValueError("没有找到 reports 文件夹，请选择旧版阅卷器的根目录。")
    if source.resolve() == reports.resolve():
        raise ValueError("请选择旧版阅卷器，不能选择当前目录。")
    destination = reports / "legacy"
    destination.mkdir(parents=True, exist_ok=True)
    stats = dict(imported=0, duplicates=0, skipped=0, incomplete=0, problems=[])
    for file in sorted(source.glob("*.json")):
        try:
            if not file.is_file() or file.is_symlink():
                raise ValueError("不是独立报告文件")
            raw = file.read_bytes()
            record = json.loads(raw.decode("utf-8-sig"))
            validate(record)
            # 按内容归档。同名不同次成绩都保留，相同报告改名再选也不会重复导入。
            digest = hashlib.sha256(raw).hexdigest()
            path = destination / (digest + ".json")
            if path.exists():
                if path.read_bytes() != raw:
                    raise ValueError("已有归档与原报告不一致，请检查该文件")
                stats["duplicates"] += 1
                continue
            out = tempfile.NamedTemporaryFile(dir=destination, delete=False)
            pending = Path(out.name)
            try:
                with out:
                    out.write(raw)
                pending.rename(path)
            finally:
                pending.unlink(missing_ok=True)
            stats["imported"] += 1
            stats["incomplete"] += int(not record["complete"])
        except INVALID as exc:
            stats["skipped"] += 1
            if len(stats["problems"]) < 6:
                stats["problems"].append(f"{file.name}  ·  {str(exc)[:130]}")
    return stats
