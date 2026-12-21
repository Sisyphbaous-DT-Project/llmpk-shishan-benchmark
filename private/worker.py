"""单场景子进程，从隔离的交卷、固定宿主和只读测试代码加载。"""

import asyncio
import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType


def load_runtime(plugin):
    """入口模块拆分、改名时，从真实插件入口已加载的对象接入测试。"""
    interfaces = {
        "astrna.runtime": ("AstrNaRuntime",),
        "astrna.modules.dashboard_catalog": ("apply_switch",),
        "astrna.modules.dashboard_settings": ("apply_setting", "build_feature_settings"),
        "astrna.modules.auto_cache_cleanup": ("AutoCacheCleanupModule",),
    }
    missing = {}
    for path, names in interfaces.items():
        try:
            if importlib.util.find_spec(path) is None:
                missing[path] = names
        except ModuleNotFoundError:
            missing[path] = names
    if "astrna.runtime" not in missing:
        module = importlib.import_module("astrna.runtime")
        if not hasattr(module, "AstrNaRuntime"):
            missing["astrna.runtime"] = interfaces["astrna.runtime"]
    if not missing:
        return
    sys.path.insert(0, str(Path(plugin).parent))
    try:
        entry = importlib.import_module("AstrNa.main")
    finally:
        sys.path.pop(0)
    # 注册同一个包的别名，避免重复安装钩子或重复创建模块全局状态。
    loaded = [entry]
    for name, module in list(sys.modules.items()):
        if name.startswith("AstrNa.astrna.") and module:
            sys.modules[name.removeprefix("AstrNa.")] = module
            loaded.append(module)
    for path, names in missing.items():
        bridge = sys.modules.get(path) or ModuleType(path)
        for name in names:
            impl = next((vars(m)[name] for m in loaded if name in vars(m)), None)
            if name == "AstrNaRuntime" and impl is None:
                impl = next((v for v in vars(entry).values() if isinstance(v, type)
                             and callable(getattr(v, "sanitize_request", None))
                             and callable(getattr(v, "terminate", None))), None)
            if impl is not None:
                setattr(bridge, name, impl)
        sys.modules[path] = bridge


def main():
    private = Path(__file__).resolve().parent
    group, plugin, host, extra, result = sys.argv[1:]
    # 去掉本机和启动器引入的路径。业务代码只接触交卷快照和固定依赖。
    python = Path(sys.executable).resolve().parent
    sys.path[:] = [str(private), host, extra, plugin] + [
        p for p in sys.path if Path(p).resolve().is_relative_to(python)
    ]
    def local_only(event, args):
        if event in {"socket.connect", "socket.sendto", "socket.sendmsg"}:
            address = args[-1]
            if not isinstance(address, tuple):
                raise OSError("离线回放不使用外部套接字")
            target = address[0]
        elif event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
            target = args[0]
        else:
            return
        # Windows asyncio 使用回环地址唤醒自身。
        if target not in ("127.0.0.1", "::1", "localhost"):
            raise OSError("离线回放不连接外部服务")

    sys.addaudithook(local_only)
    import astrbot
    import astrna
    from outcomes import results

    if (Path(astrbot.__file__).resolve().parent != Path(host) / "astrbot"
            or Path(astrna.__file__).resolve().parent != Path(plugin) / "astrna"
            or astrbot.__version__ != os.environ["HOST_VERSION"]):
        raise RuntimeError("宿主或交卷的实际导入路径与指定快照不符")
    if Path(os.environ["ASTRBOT_ROOT"]).parent != Path.cwd():
        raise RuntimeError("宿主数据目录没有隔离")

    load_runtime(plugin)
    module, _, case_id = group.partition(".")
    scene = importlib.import_module("case_" + module)
    asyncio.run(scene.run(case_id) if case_id else scene.run())
    if not results:
        raise RuntimeError("没有执行行为检查")
    Path(result).write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
