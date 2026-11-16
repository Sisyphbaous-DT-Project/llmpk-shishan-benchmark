"""成绩换算与报告聚合，不依赖界面或测试执行器。"""

from decimal import Decimal, ROUND_HALF_UP

from private.result_validation import regression_execution_error


TWO_PLACES = Decimal("0.01")


def format_score(value: Decimal) -> str:
    return format(value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP), ".2f")


def normalized_score(points: int, maximum: int) -> str:
    if isinstance(points, bool) or not isinstance(points, int):
        raise ValueError("分值必须是整数")
    if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum <= 0 or not 0 <= points <= maximum:
        raise ValueError("分值超出范围")
    return format_score(Decimal(points) * Decimal(100) / Decimal(maximum))


def regression_score(regression: dict, catalog: list[dict]) -> dict:
    error = regression_execution_error(regression, catalog)
    weights = {item["node"]: item["weight"] for item in catalog}
    total_weight = sum(weights.values())
    tests = regression.get("tests", []) if isinstance(regression, dict) else []
    failed_weight = sum(
        weights[item["node"]] for item in tests
        if isinstance(item, dict) and item.get("status") == "failed" and item.get("node") in weights
    )
    penalty = None
    if not error:
        penalty = format_score(Decimal(100) * Decimal(failed_weight) / Decimal(total_weight))
    return {
        "complete": not error,
        "error": error,
        "total_weight": total_weight,
        "failed_weight": failed_weight,
        "penalty_100": penalty,
    }


def summarize(cases: list[dict], catalog: list[dict] | None = None,
              regression: dict | None = None, regression_catalog: list[dict] | None = None) -> dict:
    catalog = cases if catalog is None else catalog
    fixed = {case["id"]: case for case in catalog}
    if len(fixed) != len(catalog):
        raise ValueError("题目目录存在重复题号")
    statuses = {}
    for case in cases:
        if case["id"] not in fixed or case["id"] in statuses:
            raise ValueError("报告存在重复或未知题号")
        statuses[case["id"]] = case.get("status", "pending")
    maximum = sum(case["points"] for case in catalog)
    passed = [identifier for identifier, status in statuses.items() if status == "passed"]
    points = sum(fixed[identifier]["points"] for identifier in passed)
    raw_value = Decimal(points) * Decimal(100) / Decimal(maximum) if maximum else Decimal(0)
    raw_score = format_score(raw_value)
    summary = {
        "passed": len(passed),
        "total_cases": len(catalog),
        "points": points,
        "maximum": maximum,
        "raw_score_100": raw_score,
        "regression_penalty": None,
        "score_100": raw_score,
        "completed": sum(status in {"passed", "failed", "error", "skipped"} for status in statuses.values()),
        "errors": sum(status in {"error", "skipped"} for status in statuses.values()),
    }
    if regression is None:
        return summary
    if regression_catalog is None:
        raise ValueError("回归计分缺少目录")
    result = regression_score(regression, regression_catalog)
    summary["regression_complete"] = result["complete"]
    summary["regression_penalty"] = result["penalty_100"]
    summary["score_100"] = None
    if result["complete"]:
        summary["score_100"] = format_score(Decimal(raw_score) - Decimal(result["penalty_100"]))
    return summary
