"""记录每个用户操作的预期与实际结果。未跑完由外层标为异常。"""

import asyncio
import json
import os
from copy import deepcopy

results = {}


async def wait_for_signal(signal, *, until=None, seconds=3):
    """外部接口没有收到调用是可观测的业务结果。执行器及存储错误另行传播。"""
    waiter = asyncio.create_task(signal.wait())
    try:
        pending = [waiter] if until is None else [waiter, until]
        await asyncio.wait(pending, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        return signal.is_set()
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


def equivalent(a, b):
    """比较 JSON 语义，区分布尔值与数字，容许等值的整数与浮点数。"""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(equivalent(a[k], b[k]) for k in a)
    if isinstance(a, (tuple, list)) and isinstance(b, (tuple, list)):
        return len(a) == len(b) and all(equivalent(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    return a == b


def check(label, actual, expected):
    if label in results:
        raise ValueError(f"重复检查 {label}")

    def encode(value):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)

    if equivalent(actual, expected):
        results[label] = {"passed": True}
    else:
        results[label] = {"passed": False, "actual": deepcopy(actual), "expected": deepcopy(expected)}
    # 超时的组只补记尚未完成的条目。每一行对应一个完整观察。
    if destination := os.environ.get("CHECK_PROGRESS"):
        with open(destination, "a", encoding="utf-8") as stream:
            stream.write(encode([label, results[label]]) + "\n")
