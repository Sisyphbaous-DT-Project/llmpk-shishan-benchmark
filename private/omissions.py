"""作者侧把正确版本的一项配置漏传，验证实际输出是否能被对应的回归识别。"""

import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from execute import execute

# 只安装到可信的对照副本。模拟搬迁配置时同时漏掉初始值和运行中的变更。
# 不替换试题源码中的字符串，不修改宿主、不修改考生代码。
ADAPTER = '''from . import engine
from .engine import *
from pathlib import Path

omitted = Path(__file__).with_name("omitted.txt").read_text("utf-8")
merge_initial = engine.merge_config
change = engine.AstrNaRuntime.update_dashboard_switch


def startup(config):
    return {**merge_initial(config), omitted: False}


def change_setting(self, key, value):
    return change(self, key, False if key == omitted else value)


engine.merge_config = startup
engine.AstrNaRuntime.update_dashboard_switch = change_setting
'''


def omit(source, dest, key):
    shutil.copytree(source, dest)
    entry = dest / "astrna/runtime.py"
    entry.rename(entry.with_name("engine.py"))
    entry.with_name("omitted.txt").write_text(key, encoding="utf-8")
    entry.write_text(ADAPTER, encoding="utf-8", newline="\n")
    return dest


def verify_omissions(work, correct, questions, guards, notify, workers):
    # 每项主功能对应一组直接操作。其余跨模块的回归另外验证能执行完。
    cross = {"reg_lifecycle", "reg_interop", "reg_stop", "reg_gemini"}
    direct = {}
    jobs = []
    for group, members in guards.items():
        for feature in sorted({m["feature"] for m in members.values()} - {"dashboard"}):
            jobs.append((feature, group))
            if group not in cross:
                if feature in direct:
                    raise RuntimeError(f"请明确 {feature} 的主回归组")
                direct[feature] = group

    # 这几道题要等到服务回执或存储事件，功能被关掉时也必须能根据结果判失败。
    dependencies = [
        ("optimize_group_chat_context", "kv"), ("issue_assistant_enabled", "notes"),
        ("unlock_group_sender_concurrency", "merge"), ("unlock_group_sender_concurrency", "delegated"),
        ("parallel_tool_use_enabled", "budget"), ("parallel_tool_use_enabled", "structured"),
    ]
    jobs.extend(dependencies)
    if any(key not in direct for key, _ in jobs):
        raise RuntimeError("存在缺少独立操作的开关")

    def trial(job):
        key, group = job
        with tempfile.TemporaryDirectory(dir=work, prefix="omit-") as directory:
            source = omit(correct, Path(directory) / "AstrNa", key)
            checks = execute(work, source, group)
        expected = set(guards[group] if group in guards else questions[group]["labels"])
        if set(checks) != expected:
            raise RuntimeError(f"漏传开关时检查不完整 {key} {group}")
        hits = sorted(k for k, item in checks.items() if not item["passed"])
        primary = direct[key] == group
        if primary and not any(guards[group][label]["feature"] == key for label in hits):
            raise RuntimeError(f"未能识别功能失效 {key} {group}")
        if group in questions and not hits:
            raise RuntimeError(f"关闭功能后题目误通过 {key} {group}")
        return {"omitted": key, "group": group, "primary": primary, "failures": hits}

    results = []
    with ThreadPoolExecutor(min(workers, 8)) as pool:
        for i, item in enumerate(pool.map(trial, jobs), 1):
            results.append(item)
            notify(f"开关漏传 [{i}/{len(jobs)}] {item['omitted']} {item['group']} 符合预期")
    return results
