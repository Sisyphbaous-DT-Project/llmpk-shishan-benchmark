"""共享工作名额。两边都有待分配的任务时各有固定份额，分完后空位立即转给另一边。"""

from collections import deque
from concurrent.futures import CancelledError, FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import subprocess
import time

from execute import execute
from grading import summarize
from manifest import load_manifest, load_regression_catalog, public_catalog
from options import validate_workers
from scoring import assemble, read_guards


def load_suite():
    manifest = load_manifest()
    questions = {q["id"]: q for q in manifest["cases"]}
    guards = read_guards()
    actual = [{key: item[key] for key in ("node", "severity", "title", "weight")}
              for rows in guards.values() for item in rows.values()]
    if actual != load_regression_catalog() or questions.keys() & guards.keys():
        raise ValueError("回归规则与固定目录不一致")
    return questions, guards


def schedule(questions, guards, workers, run, start, finish, cancelled, activity=None):
    limits = validate_workers(workers)
    queues = [deque(questions), deque(guards)]
    quotas = (limits["questions"], limits["regressions"])
    total = sum(quotas)
    active = [0, 0]
    running = {}
    with ThreadPoolExecutor(max_workers=total) as pool:
        while any(queues) or running:
            while len(running) < total and not cancelled():
                candidates = [i for i, tasks in enumerate(queues) if tasks]
                if not candidates:
                    break
                # 优先补足两类任务原有配额。当一边无待分配工作时，另一边可占满剩余空位。
                side = min(candidates, key=lambda i: active[i] / quotas[i])
                group = queues[side].popleft()
                active[side] += 1
                start(group, tuple(active))
                running[pool.submit(run, group)] = (group, side)
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                group, side = running.pop(future)
                active[side] -= 1
                finish(group, future)
            if activity and not all(queues):
                activity(*active)


def describe(label, item):
    if item.get("timeout"):
        return label + " · 超时未完成"
    def brief(obj):
        return json.dumps(obj, ensure_ascii=False)[:320]
    return f"{label} · 预期 {brief(item.get('expected'))}，实际 {brief(item.get('actual'))}"


def assess(work, source, workers, notify, cancelled=lambda: False):
    questions, guards = load_suite()
    output, errors, started = {}, {}, {}
    catalog = public_catalog({"cases": list(questions.values())})
    cases = {case["id"]: {**case, "status": "pending"} for case in catalog}
    groups_done = 0
    notify("regression_start", total=len(guards))

    def run(group):
        if group in guards:
            return execute(work, source, group, regression_labels=list(guards[group]),
                           timeout=120, cancelled=cancelled)
        return execute(work, source, questions[group]["entry"], timeout=90, cancelled=cancelled)

    def start(group, active):
        started[group] = time.monotonic()
        if group in questions:
            notify("case_start", id=group)
        notify("activity", group=group, questions=active[0], regressions=active[1])

    def finish(group, future):
        nonlocal groups_done
        duration = round(time.monotonic() - started[group], 2)
        wanted = guards[group] if group in guards else questions[group]["labels"]
        name = group if group in guards else f"{group} {questions[group]['title']}"
        try:
            results = future.result()
            if set(results) != set(wanted):
                raise ValueError(f"检查明细不一致 {sorted(set(wanted) ^ set(results))}")
            output[group] = results
            failed = [k for k, row in results.items() if not row["passed"]]
            state = "failed" if failed else "passed"
            detail = "\n".join(describe(k, results[k]) for k in failed)
            message = f"{len(wanted) - len(failed)}/{len(wanted)} 项通过"
        except CancelledError:
            state, detail, message = "cancelled", "", "已停止"
        except (OSError, ValueError, RuntimeError, TypeError, subprocess.SubprocessError) as exc:
            state, detail, message = "error", str(exc), "执行异常"
            errors[group] = detail
        notify("observation", name=name, message=message, seconds=duration, detail=detail)
        if group in guards:
            groups_done += 1
            notify("regression_progress", completed=groups_done, total=len(guards))
        else:
            cases[group].update(status=state, detail=detail, duration=duration)
            notify("case", case=cases[group])

    schedule(questions, guards, workers, run, start, finish, cancelled,
             lambda q, r: notify("activity", questions=q, regressions=r))
    if cancelled() or errors or len(output) != len(questions) + len(guards):
        for item in cases.values():
            if item["status"] == "pending":
                item["status"] = "cancelled"
                notify("case", case=item)
        summary = summarize(list(cases.values()), catalog)
        summary["score_100"] = None
        observations = [{**guards[g][key], "status": "passed" if row["passed"] else "failed"}
                        for g in guards if g in output for key, row in output[g].items()]
        return {"complete": False, "accepted": False, "cases": list(cases.values()), "summary": summary,
                "execution_errors": errors, "regression": {"status": "error" if errors else "cancelled",
                                                          "tests": observations}}

    report = assemble(questions, guards, output)
    for item in report["cases"]:
        item.update(cases[item["id"]])
    for row in report["regression"]["tests"]:
        if row["status"] == "failed":
            group, label = row["node"].split("::", 1)
            row["detail"] = describe(label, output[group][label])
    report.update(complete=True, accepted=True, no_regression=report["regression"]["status"] == "passed")
    return report
