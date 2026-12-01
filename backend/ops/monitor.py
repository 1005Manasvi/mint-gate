"""Alert monitor: checks the running system and posts alerts to a Discord webhook.

    python -m ops.monitor               check every --interval seconds (a long-running container)
    python -m ops.monitor --once        one pass (a scheduled job, e.g. every 5 minutes)
    python -m ops.monitor --test        post one test alert and exit (proves the alert path works)
    python -m ops.monitor --once --dry-run    print what would be posted

Checks (thresholds in config.py, ALERT_*):
  db / redis        Postgres or Redis unreachable
  error_rate        share of HTTP 5xx over the last ALERT_WINDOW_MIN minutes (metrics.py counters)
  queue_depth       queued analysis jobs > ALERT_QUEUE_DEPTH
  queue_age         the oldest queued job waits > ALERT_QUEUE_AGE_S (worker dead or not scaled up)
  wallet:<net>      verifier wallet balance < ALERT_MIN_BALANCE_ETH (it pays for REVIEW / FAIL verdicts)
  indexer:<net>     the indexer cursor has not moved for ALERT_INDEXER_LAG_S

An alert is posted when it starts firing, re-posted every ALERT_REPEAT_S while it fires, and a
"resolved" message follows when it clears. State lives in Redis (`mintgate:alert:*`), with an
in-process fallback, so a Redis outage still produces the "redis down" alert. Posts go straight
to the webhook (not through the queue, which may be what is broken). Messages hold public facts
only: never secrets, RPC URLs or webhook URLs.
"""

import argparse
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import config
import logsetup

log = logging.getLogger("mintgate.monitor")
STATE_PREFIX = "mintgate:alert:"


@dataclass
class Result:
    name: str
    firing: bool
    summary: str
    value: object = None


# ---- checks -------------------------------------------------------------------------------------


def check_dependencies() -> list[Result]:
    import db
    from jobs import queue as jq

    ok_db, ok_redis = db.ping(), jq.ping()
    return [
        Result("db", not ok_db, "Postgres is unreachable" if not ok_db else "Postgres answers"),
        Result("redis", not ok_redis, "Redis is unreachable" if not ok_redis else "Redis answers"),
    ]


def check_error_rate(now=None) -> Result:
    import metrics

    w = metrics.window(config.ALERT_WINDOW_MIN, now)
    firing = w["req"] >= config.ALERT_MIN_REQUESTS and w["error_rate"] > config.ALERT_ERROR_RATE
    return Result(
        "error_rate",
        firing,
        f"{w['5xx']} of {w['req']} API responses were 5xx in the last {config.ALERT_WINDOW_MIN} min "
        f"({w['error_rate']:.1%}, threshold {config.ALERT_ERROR_RATE:.0%})",
        round(w["error_rate"], 4),
    )


def check_queue(now=None) -> list[Result]:
    from rq.job import Job

    from jobs import queue as jq

    q = jq.queue(jq.ANALYSIS)
    depth = q.count
    age = 0.0
    ids = q.get_job_ids(0, 1)  # (offset, length)
    if ids:
        job = Job.fetch(ids[0], connection=jq.connection())
        if job.enqueued_at:
            age = (now or time.time()) - job.enqueued_at.replace(tzinfo=UTC).timestamp()
    return [
        Result(
            "queue_depth",
            depth > config.ALERT_QUEUE_DEPTH,
            f"{depth} analysis jobs queued (threshold {config.ALERT_QUEUE_DEPTH})",
            depth,
        ),
        Result(
            "queue_age",
            age > config.ALERT_QUEUE_AGE_S,
            f"oldest queued analysis job has waited {age / 60:.1f} min (threshold "
            f"{config.ALERT_QUEUE_AGE_S / 60:.0f} min): is an analysis worker running?",
            round(age),
        ),
    ]


def wallet_balances() -> dict[str, tuple[str, float]]:
    """network -> (verifier address, balance in ETH). Networks without an RPC answer are skipped."""
    from eth_account import Account
    from web3 import Web3

    from chain import networks

    out = {}
    for name, net in networks.available().items():
        if net.chain_id == 31337:
            continue
        key = net.signer_key()
        if not key:
            continue
        addr = Account.from_key(key).address
        try:
            w3 = Web3(Web3.HTTPProvider(net.rpc_url, request_kwargs={"timeout": 15}))
            out[name] = (addr, w3.eth.get_balance(addr) / 1e18)
        except Exception as exc:  # noqa: BLE001 - RPC flakiness must not stop the other checks
            log.warning("balance check failed on %s: %s", name, type(exc).__name__)
    return out


def check_wallets(balances=None) -> list[Result]:
    balances = wallet_balances() if balances is None else balances
    return [
        Result(
            f"wallet:{name}",
            eth < config.ALERT_MIN_BALANCE_ETH,
            f"verifier wallet {addr} on {name} holds {eth:.4f} ETH (minimum {config.ALERT_MIN_BALANCE_ETH} ETH): "
            "top it up from a faucet, or REVIEW / FAIL verdicts stop being anchored",
            round(eth, 6),
        )
        for name, (addr, eth) in balances.items()
    ]


def check_indexer(now=None) -> list[Result]:
    from sqlalchemy import select

    import db
    from chain import networks
    from db.models import IndexerCursor

    with db.session() as s:
        cursors = {c.chain_id: c for c in s.scalars(select(IndexerCursor))}
    now = now or time.time()
    out = []
    for name in config.CHAIN_NETWORKS:
        try:
            net = networks.get(name)
        except Exception:  # noqa: BLE001 - not deployed on this chain
            continue
        cur = cursors.get(net.chain_id)
        if cur is None:
            out.append(Result(f"indexer:{name}", True, f"{name} has never been indexed"))
            continue
        lag = now - cur.updated_at.timestamp()
        out.append(
            Result(
                f"indexer:{name}",
                lag > config.ALERT_INDEXER_LAG_S,
                f"indexer on {name} is at block {cur.block}, last advanced {lag / 60:.0f} min ago",
                round(lag),
            )
        )
    return out


def run_checks() -> list[Result]:
    results = check_dependencies()
    db_ok = not results[0].firing
    redis_ok = not results[1].firing
    steps = []
    if redis_ok:
        steps += [lambda: [check_error_rate()], check_queue]
    if db_ok:
        steps.append(check_indexer)
    steps.append(check_wallets)
    for step in steps:
        try:
            results += step()
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
            log.exception("check failed")
            results.append(Result(f"check:{getattr(step, '__name__', 'step')}", True, f"check crashed: {exc!r}"))
    return results


# ---- alert state + posting -------------------------------------------------------------------------


class State:
    """Which alerts are firing and when they were last posted: Redis, or memory if Redis is down."""

    def __init__(self):
        self.mem: dict[str, float] = {}

    def _redis(self):
        from jobs import queue as jq

        return jq.connection()

    def get(self, name) -> float | None:
        try:
            v = self._redis().get(STATE_PREFIX + name)
            return float(v) if v is not None else None
        except Exception:  # noqa: BLE001
            return self.mem.get(name)

    def set(self, name, t: float):
        self.mem[name] = t
        try:
            self._redis().set(STATE_PREFIX + name, t, ex=7 * 24 * 3600)
        except Exception:  # noqa: BLE001
            pass

    def clear(self, name):
        self.mem.pop(name, None)
        try:
            self._redis().delete(STATE_PREFIX + name)
        except Exception:  # noqa: BLE001
            pass


def _where() -> str:
    return config.PUBLIC_BASE_URL


def send(text: str, dry_run=False) -> bool:
    import notify

    url = config.ALERT_WEBHOOK_URL or config.DISCORD_WEBHOOK_URL
    if dry_run or not url:
        print(text, flush=True)
        return False
    try:
        return notify.post(text, url=url)
    except Exception as exc:  # noqa: BLE001 - Discord down: try again next pass
        log.warning("alert post failed: %s", type(exc).__name__)
        return False


def evaluate(results: list[Result], state: State, now=None, dry_run=False) -> list[str]:
    """Post new / repeating / resolved alerts; returns the messages sent."""
    now = now or time.time()
    sent = []
    for r in results:
        since = state.get(r.name)
        if r.firing and (since is None or now - since >= config.ALERT_REPEAT_S):
            msg = f"🚨 **Mint-Gate alert `{r.name}`**: {r.summary}\n{_where()}"
            send(msg, dry_run)
            state.set(r.name, now)
            sent.append(msg)
        elif not r.firing and since is not None:
            msg = f"✅ **Resolved `{r.name}`**: {r.summary}"
            send(msg, dry_run)
            state.clear(r.name)
            sent.append(msg)
    for r in results:
        log.info(
            "check %s %s",
            r.name,
            "FIRING" if r.firing else "ok",
            extra={"check": r.name, "firing": r.firing, "value": r.value},
        )
    return sent


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--dry-run", action="store_true", help="print alerts instead of posting them")
    ap.add_argument("--test", action="store_true", help="post one test alert and exit")
    ap.add_argument("--json", action="store_true", help="--once: print the check results as JSON")
    args = ap.parse_args(argv)
    logsetup.setup("monitor")
    if args.test:
        stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        ok = send(f"🧪 **Mint-Gate test alert** ({stamp}): the alert path works.\n{_where()}", args.dry_run)
        print("test alert posted" if ok else "test alert NOT posted (no webhook, dry run or HTTP error)")
        return 0 if ok or args.dry_run else 1
    state = State()
    while True:
        results = run_checks()
        evaluate(results, state, dry_run=args.dry_run)
        if args.once:
            if args.json:
                print(json.dumps([r.__dict__ for r in results], indent=2, default=str))
            return 0  # firing is not a failure of this job (a scheduler would retry and re-post)
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
