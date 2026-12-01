"""Phase 7 operations: readiness probe, request metrics, JSON logs, alert monitor."""

import json
import logging
import time

import pytest


def test_readyz_reports_dependencies_and_schema(client):
    resp = client.get("/readyz")
    body = resp.get_json()
    assert resp.status_code == 200, body
    assert body["ok"] and body["db"] and body["redis"]
    assert body["schema"] == body["schema_head"] and body["schema"]


def test_readyz_fails_without_redis(client, monkeypatch):
    from jobs import queue as jq

    monkeypatch.setattr(jq, "ping", lambda: False)
    resp = client.get("/readyz")
    assert resp.status_code == 503 and resp.get_json()["redis"] is False
    assert client.get("/healthz").status_code == 200  # liveness does not depend on Redis


def test_hsts_only_when_enabled(client, server, monkeypatch):
    assert "Strict-Transport-Security" not in client.get("/healthz").headers
    monkeypatch.setattr(server.config, "HSTS", True)
    assert client.get("/healthz").headers["Strict-Transport-Security"].startswith("max-age=31536000")


def test_request_id_is_echoed_when_sane(client):
    assert client.get("/healthz", headers={"X-Request-ID": "abc-123-def"}).headers["X-Request-ID"] == "abc-123-def"
    assert client.get("/healthz", headers={"X-Request-ID": "bad id!"}).headers["X-Request-ID"] != "bad id!"


def test_metrics_count_requests_and_errors(client, server, fake_redis, monkeypatch):
    import metrics

    for _ in range(3):
        client.get("/api/status")
    monkeypatch.setitem(server.app.view_functions, "status", lambda: ("boom", 500))
    assert client.get("/api/status").status_code == 500
    client.get("/healthz")  # probes are not counted
    w = metrics.window(5)
    assert w["req"] == 4 and w["5xx"] == 1 and w["error_rate"] == pytest.approx(0.25)
    assert w["mean_ms"] > 0


def test_metrics_window_edges(fake_redis):
    import metrics

    t = 1_700_000_000
    metrics.record_request(200, 10, now=t - 600)  # 10 min ago: outside a 5 min window
    metrics.record_request(503, 30, now=t)
    metrics.record_request(404, 20, now=t - 60)
    w = metrics.window(5, now=t)
    assert (w["req"], w["5xx"], w["4xx"]) == (2, 1, 1)


def test_json_log_lines_carry_extra_fields(capsys):
    import logsetup

    logsetup.setup("test", fmt="json")
    try:
        logging.getLogger("mintgate.t").info("hello %s", "world", extra={"status": 201, "duration_ms": 1.5})
        line = capsys.readouterr().out.strip().splitlines()[-1]
        rec = json.loads(line)
        assert rec["msg"] == "hello world" and rec["status"] == 201 and rec["service"] == "test"
        assert rec["level"] == "INFO" and rec["ts"].endswith("Z")
    finally:
        logsetup.setup("test", fmt="text")


# ---- monitor ------------------------------------------------------------------------------------


@pytest.fixture
def monitor(fake_redis, monkeypatch):
    from ops import monitor as m

    sent = []
    monkeypatch.setattr(m, "send", lambda text, dry_run=False: sent.append(text) or True)
    m.sent = sent
    return m


def test_error_rate_alert_fires_once_then_resolves(monitor, monkeypatch):
    import metrics

    monkeypatch.setattr(monitor.config, "ALERT_REPEAT_S", 3600)
    now = time.time()
    for i in range(30):
        metrics.record_request(500 if i < 6 else 200, 5, now=now)
    state = monitor.State()
    r = monitor.check_error_rate(now)
    assert r.firing and r.value == pytest.approx(0.2)
    assert len(monitor.evaluate([r], state, now=now)) == 1
    assert "error_rate" in monitor.sent[0] and "6 of 30" in monitor.sent[0]
    assert monitor.evaluate([r], state, now=now + 60) == []  # still firing: no repeat within ALERT_REPEAT_S
    assert len(monitor.evaluate([r], state, now=now + 3700)) == 1  # repeated after it
    ok = monitor.Result("error_rate", False, "fine")
    assert monitor.evaluate([ok], state, now=now + 3800)[0].startswith("✅")
    assert monitor.evaluate([ok], state, now=now + 3900) == []


def test_few_requests_never_alert(monitor):
    import metrics

    metrics.record_request(500, 5)
    assert not monitor.check_error_rate().firing  # 1 of 1 is 100 %, but below ALERT_MIN_REQUESTS


def test_queue_depth_and_age(monitor, monkeypatch, server):
    from jobs import queue as jq

    monkeypatch.setattr(monitor.config, "ALERT_QUEUE_DEPTH", 2)
    for i in range(3):
        jq.queue(jq.ANALYSIS).enqueue("jobs.tasks.analyse_submission", f"{i:032x}")
    depth, age = monitor.check_queue(now=time.time() + 3600)
    assert depth.firing and depth.value == 3
    assert age.firing and age.value >= 3500


def test_wallet_balance_alert(monitor):
    low, high = monitor.check_wallets({"sepolia": ("0xabc", 0.004), "baseSepolia": ("0xabc", 0.5)})
    assert low.firing and "0.0040 ETH" in low.summary and not high.firing


def test_indexer_lag(monitor, server, monkeypatch):
    from datetime import UTC, datetime, timedelta

    import db
    from chain import networks
    from db.models import IndexerCursor

    net = networks.get(server.config.CHAIN_NETWORKS[0])
    with db.session() as s:
        s.add(
            IndexerCursor(
                chain_id=net.chain_id,
                network=net.name,
                block=5,
                block_hash="0x" + "00" * 32,
                updated_at=datetime.now(UTC) - timedelta(hours=2),
            )
        )
    (r,) = [x for x in monitor.check_indexer() if x.name == f"indexer:{net.name}"]
    assert r.firing and "block 5" in r.summary


def test_redis_down_still_alerts(monitor, monkeypatch):
    import db
    from jobs import queue as jq

    monkeypatch.setattr(jq, "ping", lambda: False)
    monkeypatch.setattr(db, "ping", lambda: True)
    monkeypatch.setattr(monitor, "check_indexer", lambda: [])
    monkeypatch.setattr(monitor, "check_wallets", lambda: [])

    class Down:
        def __getattr__(self, name):
            raise ConnectionError("down")

    monkeypatch.setattr(jq, "connection", lambda: Down())
    results = monitor.run_checks()
    assert [r.name for r in results if r.firing] == ["redis"]
    assert len(monitor.evaluate(results, monitor.State())) == 1  # in-memory state fallback


def test_test_alert_uses_the_alert_webhook(monkeypatch):
    import notify
    from ops import monitor as m

    posted = []
    monkeypatch.setattr(m.config, "ALERT_WEBHOOK_URL", "https://discord.example/hook")
    monkeypatch.setattr(notify, "post", lambda text, url=None: posted.append((text, url)) or True)
    assert m.main(["--test"]) == 0
    assert posted[0][1] == "https://discord.example/hook" and "test alert" in posted[0][0]


def test_monitor_messages_never_contain_secrets(monitor, monkeypatch):
    monkeypatch.setattr(monitor.config, "PUBLIC_BASE_URL", "https://mintgate.example")
    r = monitor.check_wallets({"sepolia": ("0xabc", 0.0)})[0]
    msg = monitor.evaluate([r], monitor.State())[0]
    assert "https://mintgate.example" in msg and "key" not in msg.lower()


def test_status_unaffected(client):
    assert client.get("/api/status").status_code == 200


def test_burst_worker_first_moves_due_retries(fake_redis):
    from datetime import UTC, datetime, timedelta

    from jobs import queue as jq
    from jobs.worker import enqueue_due_jobs

    q = jq.queue(jq.CHAIN)
    q.enqueue_at(datetime.now(UTC) - timedelta(seconds=5), "jobs.tasks.notify_review", "x" * 32)  # due
    q.enqueue_at(datetime.now(UTC) + timedelta(hours=1), "jobs.tasks.notify_review", "y" * 32)  # not yet
    assert q.count == 0
    assert enqueue_due_jobs([jq.CHAIN], jq.connection()) == 1
    assert q.count == 1
