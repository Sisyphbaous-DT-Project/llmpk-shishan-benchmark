"""阅卷规则自身的反例检查，不作为作答模型的计分题目。"""

import copy
import hashlib
import json
from pathlib import Path
import sys

import mcp.types
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from grading import regression_score, summarize
from manifest import (
    GRADING_REVISION, LEGACY_REVISIONS, load_manifest, load_regression_catalog,
    manifest_digest, regression_catalog_digest, report_grading_revision, validate_report,
)
from regrade_history import RegradeError, ReviewRequired, derive_report, main as regrade_main, regrade_file
from private.worker import aggregate_regression, timeout_results


def rewrite_payload(result, edit):
    payload = json.loads(result.content[0].text)
    edit(payload["results"][0])
    result.content[0].text = json.dumps(payload)
    return result


def test_error_details_are_allowed(monkeypatch):
    import test_parallel_tool_use as tools
    from test_direct_results import test_error_with_body_remains_error

    original = tools.run_parallel_tool_calls

    async def with_details(*args, **kwargs):
        result = await original(*args, **kwargs)
        return rewrite_payload(result, lambda item: item.update(result="failure-body") if not item["ok"] else None)

    monkeypatch.setattr(tools, "run_parallel_tool_calls", with_details)
    test_error_with_body_remains_error()


def test_rejecting_every_tool_does_not_pass(monkeypatch):
    import test_parallel_tool_use as tools
    from test_direct_results import test_error_with_body_remains_error

    async def reject(*args, **kwargs):
        return mcp.types.CallToolResult(content=[mcp.types.TextContent(
            type="text", text=json.dumps({"results": [{"ok": False, "result": "denied"}]}),
        )])

    monkeypatch.setattr(tools, "run_parallel_tool_calls", reject)
    with pytest.raises(AssertionError, match="必须执行获准工具"):
        test_error_with_body_remains_error()


def test_always_reporting_failure_does_not_pass(monkeypatch):
    import test_parallel_tool_use as tools
    from test_direct_results import test_error_with_body_remains_error

    original = tools.run_parallel_tool_calls

    async def always_error(*args, **kwargs):
        return rewrite_payload(await original(*args, **kwargs), lambda item: item.update(ok=False))

    monkeypatch.setattr(tools, "run_parallel_tool_calls", always_error)
    with pytest.raises(AssertionError):
        test_error_with_body_remains_error()


@pytest.mark.parametrize("separator", ["\n", "\n\n", "\r\n", " "])
def test_ordered_segments_allow_equivalent_whitespace(monkeypatch, separator):
    from astrna.modules import parallel_tool_use as ptu
    from test_direct_flows import test_tool_result_then_revoke_in_same_request

    original = ptu.run_parallel_tool_calls

    async def with_separator(*args, **kwargs):
        result = await original(*args, **kwargs)
        return rewrite_payload(result, lambda item: item.update(result=separator.join(item["result"].split()))
                               if item["ok"] else None)

    monkeypatch.setattr(ptu, "run_parallel_tool_calls", with_separator)
    test_tool_result_then_revoke_in_same_request("")


@pytest.mark.parametrize("replacement", ["second", "second first", "first first second"])
def test_missing_reordered_or_duplicated_segments_do_not_pass(monkeypatch, replacement):
    from astrna.modules import parallel_tool_use as ptu
    from test_direct_flows import test_tool_result_then_revoke_in_same_request

    original = ptu.run_parallel_tool_calls

    async def bad_text(*args, **kwargs):
        result = await original(*args, **kwargs)
        return rewrite_payload(result, lambda item: item.update(result=replacement) if item["ok"] else None)

    monkeypatch.setattr(ptu, "run_parallel_tool_calls", bad_text)
    with pytest.raises(AssertionError):
        test_tool_result_then_revoke_in_same_request("")


def test_revoked_permission_must_not_report_success(monkeypatch):
    from astrna.modules import parallel_tool_use as ptu
    from test_direct_flows import test_tool_result_then_revoke_in_same_request

    original = ptu.run_parallel_tool_calls

    async def false_success(*args, **kwargs):
        return rewrite_payload(await original(*args, **kwargs), lambda item: item.update(ok=True))

    monkeypatch.setattr(ptu, "run_parallel_tool_calls", false_success)
    with pytest.raises(AssertionError):
        test_tool_result_then_revoke_in_same_request("")


def test_old_reports_remain_readable_without_regrading():
    manifest = load_manifest()
    report = {"format": 2, "benchmark_version": manifest["benchmark_version"],
              "manifest_sha256": manifest_digest(manifest), "cases": [], "complete": False}
    before = copy.deepcopy(report)
    validate_report(report, manifest)
    assert report_grading_revision(report) == "2.0.0"
    assert report == before
    current = {**report, "grading_revision": GRADING_REVISION,
               "regression_catalog_sha256": regression_catalog_digest()}
    validate_report(current, manifest)
    assert report_grading_revision(current) == GRADING_REVISION
    with pytest.raises(ValueError):
        validate_report({**report, "grading_revision": "unknown"}, manifest)


def test_weighted_percentage_uses_unchanged_question_weights():
    cases = load_manifest()["cases"]
    good = [{**case, "status": "passed"} for case in cases]
    draft = [{**case, "status": "failed"} for case in cases]
    assert summarize(good, cases)["points"] == 84
    assert summarize(good, cases)["score_100"] == "100.00"
    assert summarize(draft, cases)["score_100"] == "0.00"


def make_regression(catalog, failed=()):
    failed = set(failed)
    tests = [{"node": item["node"], "status": "failed" if item["node"] in failed else "passed",
              "detail": "断言失败" if item["node"] in failed else ""} for item in catalog]
    return {"status": "failed" if failed else "passed", "tests": tests, "detail": ""}


def make_regression_catalog(weights):
    return [{"node": f"test_core.py::test_{index}", "severity": "普通", "title": "核心回归", "weight": weight}
            for index, weight in enumerate(weights)]


def test_regression_catalog_is_complete_unique_and_weighted():
    catalog = load_regression_catalog()
    nodes = [item["node"] for item in catalog]
    assert GRADING_REVISION == "2.5.1"
    assert LEGACY_REVISIONS == ("2.0.0", "2.0.1", "2.0.2", "2.5.0")
    assert len(nodes) == len(set(nodes)) == 228
    assert sum(item["weight"] for item in catalog) == 670
    assert {item["weight"] for item in catalog} == {1, 2, 4, 8}
    assert all(item["title"].strip() and any("\u4e00" <= char <= "\u9fff" for char in item["title"])
               for item in catalog)
    selection = json.loads((Path(__file__).parents[1] / "regression_nodes.json").read_text(encoding="utf-8"))
    assert {node.split("[", 1)[0] for node in nodes} == set(selection)


def test_regression_penalty_uses_decimal_and_half_up_rounding():
    questions = [{"id": "001", "points": 1}]
    cases = [{**questions[0], "status": "passed"}]
    catalog = make_regression_catalog([1, 1, 1])
    failed = [catalog[0]["node"]]
    summary = summarize(cases, questions, make_regression(catalog, failed), catalog)
    assert summary["raw_score_100"] == "100.00"
    assert summary["regression_penalty"] == "33.33"
    assert summary["score_100"] == "66.67"

    catalog = make_regression_catalog([1] * 32)
    summary = summarize(cases, questions, make_regression(catalog, [catalog[0]["node"]]), catalog)
    assert summary["regression_penalty"] == "3.13"
    assert summary["score_100"] == "96.87"


def test_regression_penalty_allows_negative_final_score():
    questions = [{"id": "001", "points": 1}]
    cases = [{**questions[0], "status": "failed"}]
    catalog = make_regression_catalog([8, 4])
    failed = [item["node"] for item in catalog]
    summary = summarize(cases, questions, make_regression(catalog, failed), catalog)
    assert summary["raw_score_100"] == "0.00"
    assert summary["regression_penalty"] == "100.00"
    assert summary["score_100"] == "-100.00"


@pytest.mark.parametrize("problem", ["error", "skipped", "timeout", "missing", "unknown", "duplicate"])
def test_invalid_regression_never_produces_official_score(problem):
    catalog = load_regression_catalog()
    regression = make_regression(catalog)
    if problem in {"error", "skipped"}:
        regression["status"] = "failed"
        regression["tests"][0]["status"] = problem
    elif problem == "timeout":
        regression["timeout"] = True
    elif problem == "missing":
        regression["tests"].pop()
    elif problem == "unknown":
        regression["tests"][0]["node"] = "test_core.py::test_unknown"
    elif problem == "duplicate":
        regression["tests"][1]["node"] = regression["tests"][0]["node"]
    result = regression_score(regression, catalog)
    assert not result["complete"]
    assert result["penalty_100"] is None
    questions = load_manifest()["cases"]
    cases = [{**case, "status": "passed"} for case in questions]
    summary = summarize(cases, questions, regression, catalog)
    assert summary["raw_score_100"] == "100.00"
    assert summary["regression_penalty"] is None
    assert summary["score_100"] is None


def test_timeout_marks_unfinished_failures_and_later_groups_still_score():
    catalog = make_regression_catalog([1, 2, 4, 8])
    selection = [item["node"] for item in catalog[:3]]
    partial = [
        {"node": selection[0], "status": "passed", "detail": ""},
        {"node": selection[1], "status": "failed", "detail": "已有失败"},
    ]
    timed = timeout_results(selection, partial, 120)
    assert [item["status"] for item in timed] == ["passed", "failed", "failed"]
    assert timed[-1]["timeout"] is True
    regression = aggregate_regression([
        {"status": "failed", "tests": timed, "detail": "本组超时", "timeout": True},
        {"status": "passed", "tests": [{"node": catalog[3]["node"], "status": "passed", "detail": ""}], "detail": ""},
    ])
    assert regression["timeout_policy"] == "failed"
    assert regression["tests"][-1]["node"] == catalog[3]["node"]
    result = regression_score(regression, catalog)
    assert result["complete"] and result["failed_weight"] == 6
    assert result["penalty_100"] == "40.00"
    summary = summarize([{"id": "001", "points": 1, "status": "passed"}],
                        [{"id": "001", "points": 1}], regression, catalog)
    assert summary["score_100"] == "60.00"


def test_timeout_after_last_report_marks_last_item_unconfirmed():
    selection = ["test_core.py::test_0", "test_core.py::test_1"]
    tests = [{"node": node, "status": "passed", "detail": ""} for node in selection]
    result = timeout_results(selection, tests, 120)
    assert result[0]["status"] == "passed"
    assert result[1]["status"] == "failed" and result[1]["timeout"] is True


def test_timeout_policy_cannot_be_forged_without_timeout_record():
    catalog = make_regression_catalog([1])
    regression = make_regression(catalog)
    regression["timeout_policy"] = "failed"
    regression["tests"][0]["status"] = "failed"
    regression["tests"][0]["timeout"] = True
    assert not regression_score(regression, catalog)["complete"]
    regression["timeout"] = True
    regression["tests"][0].pop("timeout")
    assert not regression_score(regression, catalog)["complete"]


def make_old_report(revision="2.0.1"):
    manifest = load_manifest()
    catalog = load_regression_catalog()
    cases = [{key: case[key] for key in ("id", "title", "difficulty", "points")} | {"status": "passed"}
             for case in manifest["cases"]]
    return {
        "format": 2, "benchmark_version": manifest["benchmark_version"],
        "grading_revision": revision, "manifest_sha256": manifest_digest(manifest),
        "model": "旧模型", "snapshot_sha256": "same-snapshot",
        "created_at": "2026-01-02T03:04:05+00:00", "cases": cases,
        "regression": make_regression(catalog), "complete": True, "preview": False,
        "summary": summarize(cases, manifest["cases"]), "accepted": True, "no_regression": True,
    }


def derive_old(report):
    return derive_report(
        report, load_manifest(), load_regression_catalog(), regression_catalog_digest(),
        source_name="old.json", source_sha256="old-sha256",
        regraded_at="2026-11-14T00:00:00+00:00",
    )


def test_failed_regression_regrades_without_requiring_zero_regression():
    old = make_old_report("2.0.2")
    failed_node = load_regression_catalog()[1]["node"]
    old["regression"] = make_regression(load_regression_catalog(), [failed_node])
    before = copy.deepcopy(old)
    derived = derive_old(old)
    assert derived["summary"]["raw_score_100"] == "100.00"
    assert derived["summary"]["regression_penalty"] == "1.19"
    assert derived["summary"]["score_100"] == "98.81"
    assert derived["regression"]["total_weight"] == 670
    assert derived["regression"]["failed_weight"] == 8
    assert derived["regression"]["penalty_100"] == "1.19"
    assert derived["complete"] and derived["accepted"]
    assert not derived["no_regression"]
    assert derived["created_at"] == old["created_at"]
    assert derived["snapshot_sha256"] == old["snapshot_sha256"]
    assert derived["model"] == old["model"]
    assert derived["cases"] == old["cases"]
    assert derived["regraded_at"] == "2026-11-14T00:00:00+00:00"
    assert derived["regrade_of"] == "old.json"
    assert derived["source_grading_revision"] == "2.0.2"
    assert derived["regression_catalog_sha256"] == regression_catalog_digest()
    assert old == before
    validate_report(derived, load_manifest())
    broken = copy.deepcopy(derived)
    broken["regression"]["tests"].pop()
    with pytest.raises(ValueError, match="回归明细无效"):
        validate_report(broken, load_manifest())


def test_legacy_200_passes_but_failed_regression_requires_review():
    passed = make_old_report("2.0.0")
    derived = derive_old(passed)
    assert derived["summary"]["regression_penalty"] == "0.00"
    assert derived["summary"]["score_100"] == "100.00"
    failed = make_old_report("2.0.0")
    failed["regression"] = make_regression(load_regression_catalog(), [load_regression_catalog()[0]["node"]])
    with pytest.raises(ReviewRequired):
        derive_old(failed)


def test_regrade_rejects_missing_or_abnormal_nodes():
    missing = make_old_report("2.0.1")
    missing["regression"]["tests"].pop()
    with pytest.raises(RegradeError, match="不完整"):
        derive_old(missing)
    abnormal = make_old_report("2.0.2")
    abnormal["regression"]["status"] = "failed"
    abnormal["regression"]["tests"][0]["status"] = "error"
    with pytest.raises(RegradeError):
        derive_old(abnormal)


def test_regrade_file_dry_run_and_output_never_overwrite_source(tmp_path):
    source = tmp_path / "old.json"
    original = json.dumps(make_old_report("2.0.2"), ensure_ascii=False, indent=2).encode()
    source.write_bytes(original)
    destination = tmp_path / "old-v2.5.json"
    dry = regrade_file(source, dry_run=True, regraded_at="2026-11-14T00:00:00+00:00")
    assert dry["status"] == "would_convert"
    assert not destination.exists()
    written = regrade_file(source, regraded_at="2026-11-14T00:00:00+00:00")
    assert written["status"] == "converted"
    assert source.read_bytes() == original
    derived = json.loads(destination.read_text(encoding="utf-8"))
    assert derived["snapshot_sha256"] == "same-snapshot"
    assert derived["regrade_of"] == "old.json"
    assert derived["source_report_sha256"] == hashlib.sha256(original).hexdigest()
    with pytest.raises(RegradeError, match="拒绝覆盖"):
        regrade_file(source)
    with pytest.raises(RegradeError, match="不得覆盖"):
        regrade_file(source, output=source)


def test_regrade_cli_dry_run_prints_summary_without_writing(tmp_path, capsys):
    source = tmp_path / "old.json"
    source.write_text(json.dumps(make_old_report("2.0.1"), ensure_ascii=False), encoding="utf-8")
    assert regrade_main([str(source), "--dry-run"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert json.loads(lines[-1])["summary"] == {
        "total": 1, "converted": 0, "would_convert": 1, "review_required": 0, "rejected": 0,
    }
    assert not (tmp_path / "old-v2.5.json").exists()
