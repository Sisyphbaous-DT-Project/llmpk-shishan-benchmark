"""所有参考版本和交卷都走相同的隔离执行路径。"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import CancelledError
from pathlib import Path

from sources import DOM, HERE, NODE, PYTHON


def stop_process(process):
    if process.poll() is not None:
        return
    # 页面回放还会派生 Node，取消或超时时只结束本组进程树。
    subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    if process.poll() is None:
        process.kill()
    process.wait()


def validate_observation(item):
    if not isinstance(item, dict) or type(item.get("passed")) is not bool:
        raise ValueError("检查结果无有效的通过状态")
    if set(item) - {"passed", "actual", "expected"}:
        raise ValueError("进程返回了未知状态，超时只能由阅卷器确认")


def timed_out(selection, progress):
    """沿用 2.5.1。全部已报但进程未退出时，最后一项仍需记为未确认。"""
    tests = {}
    if progress.is_file():
        for line in progress.read_bytes().splitlines(keepends=True):
            if not line.endswith(b"\n"):
                break
            label, item = json.loads(line)
            validate_observation(item)
            if label not in selection or label in tests:
                raise ValueError("超时前出现未知、重复或无效的检查项")
            tests[label] = item
    missing = [key for key in selection if key not in tests]
    for key in missing or [selection[-1]]:
        tests[key] = {"passed": False, "timeout": True}
    return tests


def execute(work, source, group, *, timeout=90, regression_labels=None, cancelled=None):
    # TEMP 可能以 Windows 短文件名返回，导入校验使用同一份规范绝对路径。
    work = Path(work).resolve()
    with tempfile.TemporaryDirectory(dir=work, prefix="case-") as job:
        root = Path(job).resolve()
        plugin = root / "AstrNa"
        shutil.copytree(source, plugin)
        host = work / "AstrBot"
        result = root / "result.json"
        progress = root / "progress.jsonl"
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC") if key in os.environ}
        env.update(
            HOME=job, USERPROFILE=job, TMPDIR=job, TEMP=job, TMP=job,
            APPDATA=job, LOCALAPPDATA=job, ASTRBOT_ROOT=str(root / "state"),
            ASTRBOT_SOURCE_PATH=str(host), ASTRNA_SUBMISSION=str(plugin),
            HOST_VERSION="4.30.5",
            NODE_EXECUTABLE=str(NODE), DOM_ROOT=str(DOM),
            PATH=os.pathsep.join([str(PYTHON.parent), str(NODE.parent),
                                  str(Path(env["SYSTEMROOT"]) / "System32")]),
        )
        if regression_labels:
            env["CHECK_PROGRESS"] = str(progress)
        cmd = [str(PYTHON), "-I", "-B", "-X", "utf8", str(HERE / "worker.py"),
               group, str(plugin), str(host), str(work / "deps"), str(result)]
        if cancelled and cancelled():
            raise CancelledError()
        # Windows 上桌面桥正在同步读取控制管道。子进程若继承它，解释器初始化就可能阻塞。
        with tempfile.TemporaryFile(dir=job) as errors, subprocess.Popen(
            cmd, env=env, cwd=job, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as process:
            deadline = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    if cancelled and cancelled():
                        raise CancelledError()
                    left = deadline - time.monotonic()
                    if left <= 0:
                        stop_process(process)
                        if regression_labels:
                            return timed_out(regression_labels, progress)
                        raise subprocess.TimeoutExpired(cmd, timeout)
                    try:
                        process.wait(timeout=min(0.2, left) if cancelled else left)
                    except subprocess.TimeoutExpired:
                        continue
                if process.returncode or not result.is_file():
                    errors.seek(max(0, errors.tell() - 3200))
                    detail = errors.read().decode("utf-8", "replace")
                    raise RuntimeError(f"{group} 执行异常 ({process.returncode})\n{detail}")
            finally:
                stop_process(process)
        tests = json.loads(result.read_text("utf-8"))
        if not tests or not isinstance(tests, dict):
            raise RuntimeError(f"{group} 返回不完整")
        for item in tests.values():
            validate_observation(item)
        if regression_labels and set(tests) != set(regression_labels):
            raise RuntimeError(f"{group} 实际回归项与固定目录不一致")
        return tests
