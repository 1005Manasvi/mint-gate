"""Logging for every Mint-Gate process (API, workers, indexer, monitor).

    LOG_FORMAT=json   one JSON object per line (production: Container Apps / Log Analytics parse it)
    LOG_FORMAT=text   human-readable lines (default for development)
    LOG_LEVEL=INFO

Fields passed with `log.info("...", extra={"status": 200, ...})` become top-level JSON keys, so
logs can be queried by field (status, duration_ms, job_id, network, ...). Never log secrets or
URLs that may embed an API key (RPC_URL_*, DISCORD_WEBHOOK_URL).
"""

import json
import logging
import os
import sys
import time

_STANDARD = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}
SERVICE = os.environ.get("MINTGATE_SERVICE", "")


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str = ""):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if self.service:
            out["service"] = self.service
        for k, v in record.__dict__.items():
            if k not in _STANDARD and not k.startswith("_"):
                out[k] = v
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str, ensure_ascii=False)


def setup(service: str = "", level: str | None = None, fmt: str | None = None) -> None:
    """Configure the root logger once per process (idempotent: replaces earlier handlers)."""
    service = service or SERVICE
    fmt = (fmt or os.environ.get("LOG_FORMAT", "text")).lower()
    level = (level or os.environ.get("LOG_LEVEL", "INFO")).upper()
    handler = logging.StreamHandler(sys.stdout if fmt == "json" else sys.stderr)
    if fmt == "json":
        handler.setFormatter(JsonFormatter(service))
    else:
        prefix = f"[{service}] " if service else ""
        handler.setFormatter(logging.Formatter(f"%(asctime)s %(levelname)s {prefix}%(name)s %(message)s"))
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_mintgate", False):
            root.removeHandler(h)
    handler._mintgate = True
    root.addHandler(handler)
    root.setLevel(level)
    # chatty libraries
    for name in ("urllib3", "web3", "werkzeug" if fmt == "json" else "", "rq.worker" if fmt == "json" else ""):
        if name:
            logging.getLogger(name).setLevel(max(logging.getLogger(name).level, logging.WARNING))
