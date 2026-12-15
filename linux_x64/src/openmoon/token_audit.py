"""Usage ledger: never persist messages, arguments or responses."""

import json, os, time
from functools import wraps
from collections import Counter
from .config import SESSIONS_DIR
from .context import estimate_tokens


def ledger():
    return SESSIONS_DIR / ".usage" / time.strftime("%Y-%m") / "tokens.jsonl"


def measured(fn):
    @wraps(fn)
    def wrapper(self, messages, tools=None, *a, **kw):
        if os.getenv("OPENMOON_AUDIT", "1") == "0":
            return fn(self, messages, tools, *a, **kw)
        result = None
        try:
            result = fn(self, messages, tools, *a, **kw)
            return result
        finally:
            try:
                row = {"time": int(time.time()), "failed": int(result is None), "calls": 1}
                usage = getattr(result, "usage", None) or {}
                row["missing_usage"] = int(not usage)
                for key in (
                    "prompt_tokens",
                    "completion_tokens",
                    "cached_tokens",
                    "reasoning_tokens",
                ):
                    if key in usage:
                        row[key] = int(usage[key])
                for key, data in [
                    ("schemas", tools),
                    ("system", [m for m in messages if m.get("role") == "system"]),
                    ("results", [m for m in messages if m.get("role") == "tool"]),
                    ("dialog", [m for m in messages if m.get("role") not in ("system", "tool")]),
                ]:
                    row["est_" + key] = (
                        estimate_tokens(json.dumps(data, ensure_ascii=False)) if data else 0
                    )
                path = ledger()
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "a", opener=lambda p, f: os.open(p, f, 0o600)) as out:
                    out.write(json.dumps(row) + "\n")
            except Exception:
                pass  # telemetry must never break a request

    return wrapper


def report():
    totals = Counter()
    if ledger().exists():
        with ledger().open() as src:
            for line in src:
                try:
                    row = json.loads(line)
                    row.pop("time", None)
                    totals.update(row)
                except (ValueError, TypeError, AttributeError):
                    continue
    return dict(totals)


if __name__ == "__main__":
    print(json.dumps(report()))
