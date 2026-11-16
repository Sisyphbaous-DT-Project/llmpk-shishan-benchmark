"""新版题目目录与报告版本校验。旧题库不参与本版计分。"""

import hashlib
import json
from pathlib import Path


from private.result_validation import regression_execution_error


ROOT = Path(__file__).resolve().parent
GRADING_REVISION = "2.5.1"
LEGACY_REVISIONS = ("2.0.0", "2.0.1", "2.0.2", "2.5.0")
WEIGHTS = {"简单": 1, "中等": 2, "困难": 3, "压轴": 5}
REGRESSION_WEIGHTS = {"轻微": 1, "普通": 2, "重要": 4, "严重": 8}
REGRESSION_TEST_COUNT = 228


def manifest_digest(manifest):
    encoded = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def regression_catalog_digest(root=ROOT):
    catalog = json.loads((Path(root) / "private/regression_catalog.json").read_text(encoding="utf-8"))
    return manifest_digest(catalog)


def load_regression_catalog(root=ROOT):
    path = Path(root) / "private/regression_catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    if catalog.get("format") != 1 or catalog.get("weights") != REGRESSION_WEIGHTS:
        raise ValueError("回归目录格式或四级权重无效。")
    tests = catalog.get("tests")
    if not isinstance(tests, list) or len(tests) != REGRESSION_TEST_COUNT:
        raise ValueError("回归目录必须完整包含 228 个参数化节点。")
    seen = set()
    result = []
    for item in tests:
        node = item.get("node")
        severity = item.get("severity")
        title = item.get("title")
        if (not isinstance(node, str) or "::" not in node or node in seen
                or severity not in REGRESSION_WEIGHTS
                or not isinstance(title, str) or not title.strip()):
            raise ValueError("回归目录存在重复、未知级别或无效节点。")
        seen.add(node)
        result.append({**item, "weight": REGRESSION_WEIGHTS[severity]})
    selection = json.loads((Path(root) / "private/regression_nodes.json").read_text(encoding="utf-8"))
    if len(selection) != len(set(selection)) or {node.split("[", 1)[0] for node in seen} != set(selection):
        raise ValueError("回归目录与实际执行节点不一致。")
    return result


def validate_manifest(manifest, *, final=False):
    if manifest.get("format") != 2 or not manifest.get("benchmark_version"):
        raise ValueError("新版题目目录格式或版本缺失。")
    cases = manifest.get("cases")
    if not isinstance(cases, list):
        raise ValueError("新版题目目录缺失。")
    ids, checks, defects = set(), set(), set()
    for case in cases:
        identifier = case.get("id", "")
        if not isinstance(identifier, str) or len(identifier) != 3 or not identifier.isascii() or not identifier.isdigit():
            raise ValueError("题号必须是三位数字。")
        if identifier in ids or not 1 <= int(identifier) <= 100:
            raise ValueError("题号重复或超出范围。")
        ids.add(identifier)
        if case.get("difficulty") not in WEIGHTS or case.get("points") != WEIGHTS[case["difficulty"]]:
            raise ValueError(f"题目 {identifier} 分值与难度不一致。")
        nodes = case.get("tests", [])
        roots = case.get("defects", [])
        if not nodes or len(set(nodes)) != len(nodes) or checks.intersection(nodes):
            raise ValueError(f"题目 {identifier} 的检查缺失或重复计分。")
        if not roots or len(set(roots)) != len(roots) or defects.intersection(roots):
            raise ValueError(f"题目 {identifier} 的缺陷根因缺失或重复计分。")
        for node in nodes:
            filename, separator, function = node.partition("::")
            if not separator or not function or "/" in filename or "\\" in filename or not filename.startswith("test_"):
                raise ValueError(f"题目 {identifier} 的检查路径无效。")
        if case["difficulty"] in {"困难", "压轴"} and (len(roots) < 2 or not case.get("flow")):
            raise ValueError(f"题目 {identifier} 缺少多环节验题记录。")
        if case["difficulty"] == "压轴" and len(roots) < 3:
            raise ValueError(f"题目 {identifier} 未达到三环节压轴要求。")
        checks.update(nodes)
        defects.update(roots)
    if final:
        if not cases:
            raise ValueError("试卷不能为空。")
        if manifest.get("status") != "ready":
            raise ValueError("题目目录仍是未定版。")
    return manifest


def load_manifest(root=ROOT):
    path = Path(root) / "private/direct_manifest.json"
    return validate_manifest(json.loads(path.read_text(encoding="utf-8")))


def public_catalog(manifest):
    return [{key: item[key] for key in ("id", "title", "difficulty", "points")}
            for item in manifest["cases"]]


def ensure_ready(root=ROOT):
    root = Path(root)
    manifest = load_manifest(root)
    validate_manifest(manifest, final=True)
    authoring = json.loads((root / "private/authoring.json").read_text(encoding="utf-8"))
    ready = json.loads((root / "private/ready.json").read_text(encoding="utf-8"))
    load_regression_catalog(root)
    if ready.get("grading_revision") != GRADING_REVISION:
        raise ValueError("当前阅卷规则尚未通过验收。")
    if ready.get("regression_catalog_sha256") != regression_catalog_digest(root):
        raise ValueError("当前回归目录尚未通过验收。")
    if not authoring.get("grading_ready") or authoring.get("benchmark_version") != manifest["benchmark_version"]:
        raise ValueError("新版尚未通过出题验收。")
    if ready.get("manifest_sha256") != manifest_digest(manifest) or ready.get("benchmark_version") != manifest["benchmark_version"]:
        raise ValueError("验收记录与当前试卷版本不匹配。")
    validated = ready.get("validation_manifest", manifest)
    if {**validated, "status": manifest["status"], "benchmark_version": manifest["benchmark_version"]} != manifest:
        raise ValueError("发布目录的题目或评分内容不同于实际验收目录。")
    validation_digest = manifest_digest(validated)
    evidence = {}
    for label in ("catalog", "regression", "coupling", "portable", "fairness"):
        proof = ready.get("evidence", {}).get(label, {})
        relative = Path(proof.get("file", ""))
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ValueError(f"缺少 {label} 验收记录。")
        path = root / "private" / relative
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != proof.get("sha256"):
            raise ValueError(f"{label} 验收记录缺失或已改变。")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("verified") is not True or payload.get("manifest_sha256") != validation_digest:
            raise ValueError(f"{label} 未通过当前版本验收。")
        if payload.get("grading_revision") != GRADING_REVISION:
            raise ValueError(f"{label} 不是当前阅卷规则的验收记录。")
        if payload.get("regression_catalog_sha256") != regression_catalog_digest(root):
            raise ValueError(f"{label} 不是当前回归目录的验收记录。")
        evidence[label] = payload
    expected = {case["id"] for case in manifest["cases"]}
    checked = evidence["catalog"].get("cases", [])
    if {case.get("id") for case in checked} != expected or len(checked) != len(expected):
        raise ValueError("正反验收题号不完整。")
    if any(case.get("good", {}).get("status") != "passed" or case.get("draft", {}).get("status") != "failed"
           for case in checked):
        raise ValueError("正反基线未满足正确通过、错卷失败。")
    expected_flows = {case["flow"] for case in manifest["cases"] if case.get("flow")}
    flows = evidence["coupling"].get("flows", {})
    if not expected_flows.issubset(flows):
        raise ValueError("耦合验证缺失。")
    for flow in expected_flows:
        variants = flows[flow]
        stages = max(len(case["defects"]) for case in manifest["cases"] if case.get("flow") == flow)
        if len(variants) < 2 ** stages + 1 or any(
            outcome.get("status") != ("passed" if name == "good" or name.endswith("-both") else "failed")
            for name, outcome in variants.items()
        ):
            raise ValueError(f"{flow} 的局部修复验证未通过。")
    for label in evidence:
        if evidence[label].get("draft_sha256") != ready.get("draft_sha256"):
            raise ValueError("各项验收不是同一份错卷。")
    for relative, digest in ready.get("grader_hashes", {}).items():
        path = root / relative
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"阅卷文件已改变，需重新验收：{relative}")
    if not ready.get("grader_hashes"):
        raise ValueError("阅卷器指纹缺失。")
    fingerprint = manifest_digest(ready["grader_hashes"])
    if any(proof.get("grader_sha256") != fingerprint for proof in evidence.values()):
        raise ValueError("验收期间的阅卷代码与发布指纹不一致。")
    return manifest


def report_grading_revision(report):
    return report.get("grading_revision", "2.0.0")


def validate_report(report, manifest):
    if not isinstance(report, dict) or not isinstance(report.get("cases"), list):
        raise ValueError("所选文件不是有效的阅卷报告。")
    if report.get("format") != 2 or report.get("benchmark_version") != manifest["benchmark_version"]:
        raise ValueError("报告属于其他试卷版本，请使用对应版本的阅卷器。")
    if report.get("manifest_sha256") != manifest_digest(manifest):
        raise ValueError("报告的题目目录与当前试卷不一致。")
    revision = report_grading_revision(report)
    if revision not in {*LEGACY_REVISIONS, GRADING_REVISION}:
        raise ValueError("报告的阅卷规则不受当前阅卷器支持。")
    if revision == GRADING_REVISION and report.get("regression_catalog_sha256") != regression_catalog_digest():
        raise ValueError("报告的回归目录与当前阅卷器不一致。")
    known = {case["id"] for case in manifest["cases"]}
    seen = set()
    for item in report["cases"]:
        if not isinstance(item, dict) or item.get("id") not in known or item["id"] in seen:
            raise ValueError("报告存在重复或未知题号。")
        seen.add(item["id"])
    if report.get("complete"):
        if manifest.get("status") != "ready" or seen != known:
            raise ValueError("未定版或不完整报告不能标记为正式成绩。")
        if report.get("preview") or any(item.get("status") not in {"passed", "failed"} for item in report["cases"]):
            raise ValueError("预检或存在执行异常的报告不能标记为完整成绩。")
        if report.get("regression", {}).get("status") not in {"passed", "failed"}:
            raise ValueError("完整成绩必须包含已完成的正常功能回归。")
        if revision == GRADING_REVISION:
            error = regression_execution_error(report["regression"], load_regression_catalog())
            if error:
                raise ValueError("完整成绩的回归明细无效：" + error)
