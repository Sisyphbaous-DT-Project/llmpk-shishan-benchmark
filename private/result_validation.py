"""核对实际执行集合，防止缺少用例被误判为通过。"""


def regression_execution_error(regression, catalog):
    if not isinstance(regression, dict):
        return "回归结果缺失"
    if regression.get("status") not in {"passed", "failed"}:
        return "回归未完整执行"
    if regression.get("timeout") and regression.get("timeout_policy") != "failed":
        return "回归执行超时"
    if regression.get("timeout_policy") == "failed" and not regression.get("timeout"):
        return "超时失败标记缺少对应的超时记录"
    tests = regression.get("tests")
    if not isinstance(tests, list):
        return "回归明细缺失"
    known = {item["node"] for item in catalog}
    seen = set()
    for item in tests:
        if not isinstance(item, dict):
            return "回归明细格式无效"
        node = item.get("node")
        if node not in known:
            return f"回归包含未知节点：{node}"
        if node in seen:
            return f"回归包含重复节点：{node}"
        seen.add(node)
        if item.get("timeout") and (not regression.get("timeout") or regression.get("timeout_policy") != "failed"
                                    or item.get("status") != "failed"):
            return f"回归节点执行超时：{node}"
        if item.get("status") not in {"passed", "failed"}:
            return f"回归节点未正常完成：{node}"
    if regression.get("timeout") and not any(item.get("timeout") for item in tests if isinstance(item, dict)):
        return "回归超时但未记录超时失败项"
    missing = known - seen
    if missing:
        return "回归节点缺失：" + "、".join(sorted(missing))
    failed = {item["node"] for item in tests if item["status"] == "failed"}
    if (regression["status"] == "failed") != bool(failed):
        return "回归汇总状态与逐节点结果不一致"
    return ""
