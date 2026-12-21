"""仅在作者正确底稿的临时副本上演练兼容重构，不访问作答方代码。"""

import re
import shutil
from concurrent.futures import ThreadPoolExecutor

from execute import execute


def reorganize(source, target):
    shutil.copytree(source, target)
    names = {
        "runtime": "engine",
        "dashboard_settings": "panel_config",
        "dashboard_catalog": "panel_fields",
        "auto_cache_cleanup": "sweep",
    }
    # 保留所有功能，移动四个 Python 文件和对应的相对导入，旧文件路径不留占位。
    imports = re.compile(r"(?m)^([ \t]*from \.[\w.]*?)(\w+)( import )")
    for file in list(target.rglob("*.py")):
        original = file.read_text("utf8")

        def renamed(match):
            prefix, name, suffix = match.groups()
            if name == "runtime" and prefix != "from .astrna.":
                return match.group(0)
            return prefix + names.get(name, name) + suffix

        updated = imports.sub(renamed, original)
        if original != updated:
            file.write_text(updated, encoding="utf8", newline="\n")
        if file.stem in names:
            file.rename(file.with_stem(names[file.stem]))
    # 页面正常输出调试日志，且注册后续刷新任务。这些不能干扰判分通道。
    page = target / "pages/dashboard/js/settings-window.js"
    with page.open("a", encoding="utf8") as stream:
        stream.write('\nconsole.info("dashboard loaded");\nsetTimeout(() => {}, 32000);\n')
    return target


def verify_alternatives(work, reference, questions, guards, workers):
    alternate = reorganize(reference, work / "repack")
    renamed = work / "renamed"
    shutil.copytree(reference, renamed)
    for path in (renamed / "main.py", renamed / "astrna/runtime.py"):
        code = path.read_text("utf8")
        path.write_text(re.sub(r"\bAstrNaRuntime\b", "PluginRuntime", code), encoding="utf8", newline="\n")
    groups = ("identity", "select", "wake", "reload", "reg_cache", "reg_provider",
              "reg_dashboard", "reg_web", "old_panel.032", "old_headers.051")

    def check(name):
        rows = execute(work, alternate, name)
        wanted = set(guards[name] if name in guards else questions[name]["labels"])
        failed = [label for label, row in rows.items() if not row["passed"]]
        if set(rows) != wanted or failed:
            raise ValueError(f"等效改写失败 {name} {failed}")
        return name, len(rows)

    with ThreadPoolExecutor(max_workers=min(workers, 8)) as pool:
        results = dict(pool.map(check, groups))
    alternate = renamed
    for group in ("identity", "old_people.001", "reg_dashboard"):
        name, count = check(group)
        results["renamed." + name] = count
    return results
