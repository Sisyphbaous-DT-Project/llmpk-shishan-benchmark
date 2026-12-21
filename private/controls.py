"""作者验证用的局部修复对照。只对已编制的空白卷施加前向修复。"""

import difflib
import re
import shutil
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from execute import execute
from scoring import load
from sources import HERE, files, tree_digest


def changes(blank, reference, questions):
    before, after = dict(files(blank)), dict(files(reference))
    mapping = load(HERE / "repair_map.json")
    if before.keys() != after.keys():
        raise ValueError("原卷和独立底稿文件范围不同")
    patches = {}
    parts = defaultdict(set)
    for path, source in before.items():
        a, b = source.read_bytes(), after[path].read_bytes()
        if a == b:
            continue
        rows = list(difflib.unified_diff(a.decode().splitlines(True), b.decode().splitlines(True), n=1))
        offsets = mapping[path]
        hunks = []
        for line in rows[2:]:
            if line.startswith("@@ "):
                match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)", line)
                start, count, coordinate = match.groups()
                key, part = offsets[coordinate].split(".")
                parts[key].add(part)
                hunks.append((int(start) - 1, int(count or 1), (key, part), []))
            elif line[0] in " +":
                hunks[-1][3].append(line[1:])
        if len(hunks) != len(offsets):
            raise ValueError("修复映射未覆盖全部区块 " + path)
        patches[path] = a.decode().splitlines(True), hunks
    if set(patches) != set(mapping) or parts != {i: set(v["parts"]) for i, v in questions.items()}:
        raise ValueError("修复区块和题目目录不符")
    return patches


def repaired(blank, dest, patches, selected):
    shutil.copytree(blank, dest)
    for path, (original, hunks) in patches.items():
        chosen = [hunk for hunk in hunks if hunk[2] in selected]
        if not chosen:
            continue
        lines = original.copy()
        for offset, count, _, replacement in reversed(chosen):
            lines[offset:offset + count] = replacement
        (dest / path).write_bytes("".join(lines).encode())
    return dest


def combinations(work, blank, reference, questions, workers, notify=print):
    patches = changes(blank, reference, questions)
    parts = {(i, part) for i, q in questions.items() for part in q["parts"]}
    if tree_digest(repaired(blank, work / "restored", patches, parts)) != tree_digest(reference):
        raise ValueError("全量修复未精确还原底稿")
    jobs = []
    for i, case in questions.items():
        keys = [(i, item) for item in case["parts"]]
        for mask in range(1 << len(keys)):
            applied = {key for idx, key in enumerate(keys) if mask & (1 << idx)}
            jobs.append((i, mask, applied, len(applied) == len(keys)))
        # 其他题全部修好，仅留本题时仍要能扣到该题。
        jobs.append((i, "others", parts.difference(keys), False))

    def trial(job):
        i, mask, applied, expected = job
        question = questions[i]
        with tempfile.TemporaryDirectory(dir=work, prefix="trial-") as src:
            target = repaired(blank, Path(src) / "AstrNa", patches, applied) if applied else blank
            checks = execute(work, target, question["entry"])
        if set(checks) != set(question["labels"]):
            raise ValueError(f"实际检查不完整 {i} {mask}")
        failures = sorted(label for label, row in checks.items() if not row["passed"])
        return {"id": i, "mask": mask, "failed_checks": failures, "valid": bool(failures) != expected}

    rows = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, row in enumerate(pool.map(trial, jobs), 1):
            rows.append(row)
            if index % 10 == 0 or index == len(jobs) or not row["valid"]:
                notify(f"局部与跨题对照 {index}/{len(jobs)}  异常 {sum(not r['valid'] for r in rows)}")
    errors = [row for row in rows if not row["valid"]]
    if errors:
        raise ValueError(f"组合对照未通过 {errors[:10]}")
    return rows
