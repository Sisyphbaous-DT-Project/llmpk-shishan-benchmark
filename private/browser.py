"""用便携 Node 和 jsdom 运行真实页面。日志和逐项观察分开传输。"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from outcomes import check


def run_dom(name, data=None):
    with tempfile.TemporaryDirectory(dir=".") as folder:
        target = Path(folder).resolve() / "dom.jsonl"
        target.touch()
        # 使用外层的单组时限。每次观察及时转交进度文件，避免丢失超时之前的已完成项。
        with target.open("rb") as stream, tempfile.TemporaryFile() as errors:
            with subprocess.Popen(
                [os.environ["NODE_EXECUTABLE"], str(Path(__file__).with_name("browser.mjs")), name],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors,
                env={**os.environ, "DOM_RESULTS": str(target)},
                creationflags=subprocess.CREATE_NO_WINDOW,
            ) as child:
                try:
                    child.stdin.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
                    child.stdin.close()
                    pending = b""
                    while True:
                        done = child.poll() is not None
                        pending += stream.read()
                        while b"\n" in pending:
                            line, pending = pending.split(b"\n", 1)
                            item = json.loads(line)
                            check(item["label"], item["actual"], item["expected"])
                        if done:
                            break
                        try:
                            child.wait(timeout=0.1)
                        except subprocess.TimeoutExpired:
                            continue
                finally:
                    if child.poll() is None:
                        child.kill()
                if child.returncode or pending:
                    errors.seek(max(0, errors.tell() - 2400))
                    raise RuntimeError("页面回放异常 " + errors.read().decode("utf-8", "replace"))
