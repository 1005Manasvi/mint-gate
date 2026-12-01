"""Request counters shared by every API instance (Redis), read by `python -m ops.monitor`.

Per minute: one hash `mintgate:metrics:<unix minute>` with `req`, `5xx`, `4xx` and the summed
latency `ms`, kept for 2 hours. One pipelined round trip per request; a Redis outage never
fails a request (the counters are best effort, /readyz reports Redis separately).
"""

import time

from redis.exceptions import RedisError

from jobs import queue as jq

PREFIX = "mintgate:metrics:"
TTL_S = 2 * 3600


def _minute(t: float | None = None) -> int:
    return int((t if t is not None else time.time()) // 60)


def record_request(status: int, ms: float, now: float | None = None) -> None:
    key = f"{PREFIX}{_minute(now)}"
    try:
        p = jq.connection().pipeline(transaction=False)
        p.hincrby(key, "req", 1)
        if status >= 500:
            p.hincrby(key, "5xx", 1)
        elif status >= 400:
            p.hincrby(key, "4xx", 1)
        p.hincrbyfloat(key, "ms", ms)
        p.expire(key, TTL_S)
        p.execute()
    except (RedisError, OSError):
        pass


def window(minutes: int, now: float | None = None) -> dict:
    """Totals over the last `minutes` full + current minute."""
    end = _minute(now)
    keys = [f"{PREFIX}{m}" for m in range(end - minutes + 1, end + 1)]
    p = jq.connection().pipeline(transaction=False)
    for k in keys:
        p.hgetall(k)
    out = {"req": 0, "5xx": 0, "4xx": 0, "ms": 0.0}
    for h in p.execute():
        for k, v in (h or {}).items():
            k = k.decode() if isinstance(k, bytes) else k
            if k in out:
                out[k] += float(v) if k == "ms" else int(float(v))
    out["error_rate"] = out["5xx"] / out["req"] if out["req"] else 0.0
    out["mean_ms"] = out["ms"] / out["req"] if out["req"] else None
    return out
