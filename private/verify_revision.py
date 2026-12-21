"""维护入口。实际运行五类验证，所有记录绑定同一版源码、目录和固定输入。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time

from alternatives import verify_alternatives
from assessment import load_suite
from controls import combinations
from execute import execute
from grade import evaluate
from manifest import (GRADING_REVISION, PHASES, ensure_ready, fingerprints, load_manifest,
                      manifest_digest, regression_catalog_digest)
from omissions import verify_omissions
from options import save_json
from prompt import build_prompt
from sources import HERE, NODE, PYTHON, REFERENCE, ROOT, prepare_host, tree_digest

EVIDENCE = HERE / "evidence"
READY = HERE / "ready.json"


def log(message):
    print(message, flush=True)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def binding(exam):
    return {
        "revision": GRADING_REVISION,
        "source": manifest_digest(fingerprints()),
        "paper": tree_digest(exam / "AstrNa"),
        "reference": tree_digest(REFERENCE / "AstrNa"),
        "host": tree_digest(REFERENCE / "AstrBot"),
        "dependencies": tree_digest(HERE / "deps"),
        "regression": regression_catalog_digest(),
    }


def release_evidence(identity):
    receipts = {}
    for phase in PHASES:
        path = EVIDENCE / (phase + ".json")
        report = json.loads(path.read_text("utf8"))
        require(report["phase"] == phase and report["binding"] == identity and report["verified"] is True,
                f"{phase} 的验证记录未绑定当前版本")
        receipts[phase] = hashlib.sha256(path.read_bytes()).hexdigest()
    return receipts


def check_catalog(exam, workers):
    questions, guards = load_suite()
    blank = exam / "AstrNa"
    require(len(questions) == 50 and sum(q["points"] for q in questions.values()) == 127, "题数或总分异常")
    require(sum(len(q["labels"]) for q in questions.values()) == 324, "直接观察项数量有误")
    require(sum(len(group) for group in guards.values()) == 306, "回归项数量有误")
    require(tree_digest(exam / "AstrBot") == tree_digest(REFERENCE / "AstrBot"), "宿主版本不一致")
    for folder in ("〈换成独立试卷解压目录〉", r"D:\LLMPK\卷 3", r"C:\测试\带 空格", r"E:\Test\V3"):
        prompt = build_prompt(folder)
        require(prompt.count(folder) == 1 and prompt.splitlines()[1] == folder, "交卷路径未正确代入")
        require("不叫子代理，不允许问user" in prompt and
                prompt.endswith("不要测试，做完直接汇报。\n\n你只能通过通读文件代码上下文来定位问题，不得进行任何的逻辑测试"),
                "缺少作答限制或末尾提示格式不正确")
        require(not any(q["title"] in prompt for q in questions.values()), "作答提示词泄露题目标题")
    require((ROOT / "作答提示词.txt").read_text("utf8").rstrip() == build_prompt("〈换成独立试卷解压目录〉"),
            "复制用提示词与文本不同")
    with tempfile.TemporaryDirectory(prefix="v3-catalog-") as d:
        work = Path(d).resolve()
        prepare_host(work)

        def run(spec):
            name, case, correct = spec
            source = REFERENCE / "AstrNa" if correct else blank
            rows = execute(work, source, case["entry"])
            require(set(rows) == set(case["labels"]), f"{name} 缺少实际检查")
            failures = sorted(k for k, r in rows.items() if not r["passed"])
            require(correct != bool(failures), f"{name} 正反例不符合预期 {failures}")
            return {"id": name, "reference": correct, "failed_checks": failures}

        jobs = [(i, c, ok) for i, c in questions.items() for ok in (False, True)]
        checks = []
        with ThreadPoolExecutor(workers) as pool:
            for i, row in enumerate(pool.map(run, jobs), 1):
                checks.append(row)
                if i % 20 == 0:
                    log(f"每题正反例 {i}/{len(jobs)}")
        return {"maximum": 127, "questions": 50, "checks": checks, "prompt_paths": 4}


def check_coupling(exam, workers):
    questions, _ = load_suite()
    with tempfile.TemporaryDirectory(prefix="v3-parts-") as d:
        work = Path(d).resolve()
        prepare_host(work)
        rows = combinations(work, exam / "AstrNa", REFERENCE / "AstrNa", questions, workers, log)
        require(len(rows) == 250 and all(row["valid"] for row in rows), "组合对照不完整")
        return {"parts": sum(len(c["parts"]) for c in questions.values()), "checks": rows}


def check_regression(exam, workers):
    questions, guards = load_suite()
    by_entry = {q["entry"]: q for q in questions.values()}
    with tempfile.TemporaryDirectory(prefix="v3-regression-") as d:
        work = Path(d).resolve()
        prepare_host(work)

        def run(spec):
            group, correct = spec
            rows = execute(work, REFERENCE / "AstrNa" if correct else exam / "AstrNa", group,
                           timeout=120, regression_labels=list(guards[group]))
            failures = [key for key, r in rows.items() if not r["passed"]]
            require(not failures, f"{group} 基准功能回退 {failures}")
            return {"group": group, "reference": correct, "checks": len(rows)}

        jobs = [(g, ok) for g in guards for ok in (False, True)]
        with ThreadPoolExecutor(workers) as pool:
            rows = list(pool.map(run, jobs))
        log("正常功能双向回放完成，开始开关漏传对照")
        omissions = verify_omissions(work, REFERENCE / "AstrNa", by_entry, guards, log, workers)
        require(len({v["omitted"] for v in omissions if v["primary"]}) == 23, "功能开关回归覆盖不完整")
        return {"groups": rows, "weight": 991, "omissions": omissions}


def check_fairness(exam, workers):
    questions, guards = load_suite()
    by_entry = {q["entry"]: q for q in questions.values()}
    with tempfile.TemporaryDirectory(prefix="v3-variants-") as d:
        work = Path(d).resolve()
        prepare_host(work)
        renamed = verify_alternatives(work, REFERENCE / "AstrNa", by_entry, guards, workers)
    tested = subprocess.run([str(PYTHON), "-B", "-I", "-X", "utf8", "-m", "pytest", "-p", "no:cacheprovider",
                             "-q", "test_update_check.py", "private/test_scoring.py", "private/test_desktop.py"],
                            cwd=ROOT, encoding="utf8", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log(tested.stdout)
    require(tested.returncode == 0 and " skipped" not in tested.stdout, "计分、更新或桌面行为校验失败")
    return {"reorganized": renamed, "unit_tests": "passed"}


def check_portable(exam, workers):
    for path in [*sorted((ROOT / "interface").glob("*.js")), HERE / "browser.mjs"]:
        subprocess.run([str(NODE), "--check", str(path)], check=True)
    # 从外部工作目录启动同包解释器和不可见的窗口自检，防止误用调用方路径。
    sandbox = tempfile.TemporaryDirectory(prefix="v3-portable-")
    try:
        import os
        d = sandbox.name
        env = {**os.environ, "TEMP": d, "TMP": d}
        command = [str(ROOT / "runtime/desktop/Examiner.exe"), "--verify"]
        subprocess.run(command, cwd=d, env=env, check=True, timeout=50, creationflags=subprocess.CREATE_NO_WINDOW)
        subprocess.run([str(PYTHON), "-I", "-B", "-X", "utf8", "-c",
                        "import app,grade,manifest;from assessment import load_suite;load_suite()"],
                       cwd=d, env=env, check=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
    finally:
        # WebView2 的辅助进程可能稍晚才关闭缓存锁，只等待本次自检创建的临时目录。
        deadline = time.monotonic() + 12
        while True:
            try:
                sandbox.cleanup()
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.2)
    guards = max(1, round(workers * .36))
    limits = {"questions": workers - guards, "regressions": guards}
    records = []
    for source, expected in [(exam, 0), (REFERENCE, 50)]:
        events = []

        def observe(kind, **fields):
            if kind == "activity":
                events.append((fields["questions"], fields["regressions"]))

        sample = {"provider": "本机验证", "model": "离线对照", "effort": "None", "harness": "离线回放"}
        report = evaluate(source, sample, limits, observe)
        require(report["complete"] and report["no_regression"] and report["summary"]["passed"] == expected
                and report["summary"]["score_100"] == ("100.00" if expected else "0.00"), "便携整卷成绩异常")
        require(max(sum(pair) for pair in events) <= workers, "并发超过限制")
        log(f"整卷 {expected}/50，耗时 {report['duration']} 秒")
        records.append({"summary": report["summary"], "duration": report["duration"], "peak": max(map(sum, events))})
    return {"whole_runs": records, "windows": "passed", "node": "passed"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exam", type=Path, default=ROOT.parent / "屎山基准v3")
    parser.add_argument("--workers", type=int, default=12, choices=range(2, 21))
    parser.add_argument("--phases", nargs="+", choices=(*PHASES, "publish"), default=(*PHASES, "publish"))
    args = parser.parse_args()
    exam = args.exam.resolve()
    if "publish" in args.phases and args.phases[-1] != "publish":
        parser.error("publish 必须是最后一步")
    if any(phase != "publish" for phase in args.phases):
        READY.unlink(missing_ok=True)
    EVIDENCE.mkdir(exist_ok=True)
    initial = binding(exam)
    phases = dict(catalog=check_catalog, coupling=check_coupling, regression=check_regression,
                  fairness=check_fairness, portable=check_portable)
    for phase in args.phases:
        if phase == "publish":
            require(binding(exam) == initial, "发布前文件已改变")
            receipts = release_evidence(initial)
            save_json(READY, {"version": GRADING_REVISION, "manifest": manifest_digest(load_manifest()),
                              "regression": regression_catalog_digest(), "sources": fingerprints(),
                              "binding": initial, "evidence": receipts})
            ensure_ready()
            log("五份记录均通过，本地阅卷就绪")
            continue
        log(f"开始 {phase}")
        started = time.monotonic()
        data = phases[phase](exam, args.workers)
        require(binding(exam) == initial, "验证期间输入或代码已变化")
        save_json(EVIDENCE / (phase + ".json"), {"verified": True, "phase": phase, "binding": initial, **data})
        log(f"完成 {phase}，耗时 {time.monotonic() - started:.1f} 秒")


if __name__ == "__main__":
    main()
