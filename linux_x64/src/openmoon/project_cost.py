"""Project/session totals; pricing supplied explicitly per model, per million."""

import os, json, hashlib, math
from .handoff import location
from .storage import store_lock, atomic_write_json


def price(model, usage):
    try:
        rate = json.loads(os.getenv("OPENMOON_RATES", "{}"))[model]
        i, o = usage["prompt_tokens"], usage["completion_tokens"]
        cached = usage.get(
            "cached_tokens", usage.get("prompt_tokens_details", {}).get("cached_tokens")
        )
        if cached is None and "cached" in rate:
            return None
        c = cached or 0
        if not 0 <= c <= i or o < 0:
            return None
        value = (
            (i - c) * rate["input"] + c * rate.get("cached", rate["input"]) + o * rate["output"]
        ) / 1e6
        return value if math.isfinite(value) and value >= 0 else None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def file(config):
    return location(config).with_name("costs.json")


def read(config):
    p = file(config)
    return json.loads(p.read_text(encoding="utf8")) if p.exists() else {}


def add(config, created, usage, failed=False):
    if os.getenv("OPENMOON_AUDIT", "1") == "0":
        return
    p = file(config)
    u = usage or {}
    model = str(getattr(config, "model", "unknown"))
    sid = hashlib.sha256(str(created).encode()).hexdigest()[:16]
    value = price(model, u)
    row = dict(
        calls=1,
        failed=int(failed),
        missing=int(
            not all(isinstance(u.get(k), int) for k in ("prompt_tokens", "completion_tokens"))
        ),
        inp=u.get("prompt_tokens") or 0,
        out=u.get("completion_tokens") or 0,
        unpriced=int(value is None),
        cost=value or 0,
    )
    with store_lock(p):
        data = read(config)
        for name in ("total", "session:" + sid, "model:" + model):
            current = data.setdefault(name, {})
            for k, v in row.items():
                current[k] = current.get(k, 0) + v
        atomic_write_json(p, data)


def report(config):
    row = read(config).get("total")
    if not row:
        return "暂无项目用量记录"
    return f"项目累计 {row['calls']} 次请求，已知输入/输出 {row['inp']}/{row['out']}，用量缺失 {row['missing']} 次，已计价部分估算 {row['cost']:.6f}，未计价 {row['unpriced']} 次"
