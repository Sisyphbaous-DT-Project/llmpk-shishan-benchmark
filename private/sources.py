"""正式卷只读取本包依赖和固定宿主。交卷与每组数据分别快照。"""

import hashlib
import os
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PYTHON = ROOT / "runtime/python/python.exe"
NODE = ROOT / "runtime/node/node.exe"
DOM = HERE / "dom"
REFERENCE = HERE / "reference"
IGNORE = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
          "data", "node_modules", ".env"}


def files(root):
    """只收录插件和宿主的实际文件，忽略本地状态和开发缓存，不跟随目录联接。"""
    for folder, directories, entries in os.walk(root, followlinks=False, onerror=raise_io):
        path = Path(folder)
        directories[:] = sorted(d for d in directories if d not in IGNORE and not d.startswith(".env."))
        for d in directories:
            if (path / d).is_junction() or (path / d).is_symlink():
                raise ValueError("请使用独立的交卷副本，目录含外部链接 " + d)
        for name in sorted(entries):
            if name not in IGNORE and not name.startswith(".env.") and not name.endswith((".pyc", ".pyo")):
                source = path / name
                if source.is_symlink():
                    raise ValueError("请使用独立的交卷副本，文件含外部链接 " + name)
                yield source.relative_to(root).as_posix(), source


def raise_io(error):
    raise error


def tree_digest(root):
    state = hashlib.sha256()
    for rel, file in files(root):
        state.update(rel.encode() + b"\0")
        state.update(hashlib.sha256(file.read_bytes()).digest())
    return state.hexdigest()


def prepare_host(work):
    shutil.copytree(REFERENCE / "AstrBot", work / "AstrBot", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(HERE / "deps", work / "deps", ignore=shutil.ignore_patterns("__pycache__"))


def snapshot_submission(folder, dest):
    folder = Path(folder).resolve()
    plugin = folder / "AstrNa"
    if not (plugin / "main.py").is_file() or not (plugin / "metadata.yaml").is_file():
        raise ValueError("请选择含 AstrNa 插件和 AstrBot 宿主的试卷根目录。")
    if not (folder / "AstrBot").is_dir() or tree_digest(folder / "AstrBot") != tree_digest(REFERENCE / "AstrBot"):
        raise ValueError("随卷 AstrBot 与固定版本不同。请使用原卷宿主，只替换作答后的 AstrNa。")
    if dest.resolve().is_relative_to(plugin):
        raise ValueError("不能将临时副本建立在待阅插件内部")
    dest.mkdir()
    for rel, source in files(plugin):
        copy = dest / rel
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, copy)
    return dest
