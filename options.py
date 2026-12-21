"""模型信息、LLMPK 目录以及无需跑分的本机并发建议。"""

import ctypes
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

EFFORTS = ("None", "Minimal", "Low", "Medium", "High", "Xhigh", "Max", "Persistent", "Thinking")
OTHER = "其他（手动输入）"
FIELDS = {"provider": "厂商", "model": "模型名称", "effort": "推理档位", "harness": "Harness 工具"}
LIMITS = {"questions": 50, "regressions": 20}


def key(name):
    return " ".join(name.split()).casefold()


def choices(payload):
    """按模型名归并，推理档位和测试工具独立选择。"""
    def labels(items):
        unique = {}
        for name in items:
            if isinstance(name, str) and name.strip() not in {"", OTHER, "其他", "__custom__"}:
                unique.setdefault(key(name), name.strip())
        return list(unique.values())

    models = {}
    for item in payload.get("models", []):
        if not isinstance(item, dict):
            continue
        name, provider = item.get("name"), item.get("provider")
        if isinstance(name, str) and name.strip() and isinstance(provider, str):
            models.setdefault(key(name), {"name": name.strip(), "provider": provider.strip()})
    return {
        "models": list(models.values()),
        "providers": labels([*payload.get("providers", []), *(m["provider"] for m in models.values())]),
        "harnesses": labels(payload.get("harnesses", [])),
        "efforts": labels([*payload.get("efforts", []), *EFFORTS]),
    }


def get_choices(endpoint):
    request = Request(endpoint, headers={"Accept": "application/json", "User-Agent": "AstrNa-Grader/3.0"})
    with urlopen(request, timeout=5) as response:
        catalog = choices(json.loads(response.read(1024 * 1024)))
    if not catalog["models"] or not catalog["providers"] or not catalog["harnesses"]:
        raise ValueError("目录暂不可用")
    return catalog


def field_errors(values):
    errors = {}
    for field, label in FIELDS.items():
        value = values.get(field)
        limit = 20 if field == "effort" else 100
        if not isinstance(value, str) or value.strip() in {"", OTHER, "__custom__"}:
            errors[field] = f"请填写{label}"
        elif len(value.strip()) > limit or any(ord(c) < 32 for c in value):
            errors[field] = f"{label}请使用不超过 {limit} 字的单行文本"
    if type(values.get("gray", False)) is not bool:
        errors["gray"] = "灰测开关无效"
    notes = values.get("notes", "")
    if not isinstance(notes, str) or len(notes) > 2000:
        errors["notes"] = "测试备注最多 2000 字"
    return errors


def metadata(values):
    errors = field_errors(values)
    if errors:
        raise ValueError("、".join(errors.values()))
    result = {name: values[name].strip() for name in FIELDS}
    result["gray"] = values.get("gray", False)
    if notes := values.get("notes", "").strip():
        result["notes"] = notes
    return result


def hardware():
    cpu = os.cpu_count() or 2
    try:
        cpu = min(cpu, len(os.sched_getaffinity(0)))
    except AttributeError:
        pass

    class Memory(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("usage", ctypes.c_uint32),
                    ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                    ("rest", ctypes.c_uint64 * 5)]

    try:
        state = Memory()
        state.size = ctypes.sizeof(state)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
            return cpu, state.available // (1024 * 1024)
    except (AttributeError, OSError):
        pass
    return cpu, None


def recommended(cpu, available_mb):
    # 给系统、界面和文件缓存留出空间。内存查询失败时取保守值。
    ram_limit = max(2, (available_mb - 1024) // 448) if available_mb is not None else 4
    limit = min(max(2, cpu - 2), ram_limit, 14)
    regressions = max(1, round(limit * 0.36))
    return {"questions": limit - regressions, "regressions": regressions}


def validate_workers(values):
    for key, upper in LIMITS.items():
        n = values.get(key)
        if type(n) is not int or not 1 <= n <= upper:
            label = "阅卷" if key == "questions" else "回归"
            raise ValueError(f"{label}并发请输入 1 到 {upper} 之间的整数")
    return {key: values[key] for key in LIMITS}


def save_json(path, data):
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
