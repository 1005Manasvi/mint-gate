"""Load test of the async analyse flow (Phase 7): SIWE sign-in -> signed upload -> poll the job.

Each simulated artist is a fresh throwaway wallet. It signs in once (SIWE), then repeatedly signs
the SHA-256 of a demo artwork, POSTs /api/analyze (202 + job id) and polls /api/jobs/<id> until
the report is ready. Reported per request type, plus two custom entries:

    analyse: end-to-end      submit -> report available (queue wait + model time)
    analyse: verdict <X>     count of PASS / REVIEW / FAIL outcomes

Run (headless, from the repo root; target = the compose stack or the public URL):
    docker run --rm --network mintgate_default -v "%cd%/loadtest:/mnt/locust" -v "%cd%/backend/demo_samples:/samples:ro" \
      -e MINTGATE_ORIGIN=http://127.0.0.1:8080 locustio/locust:2.37.10 -f /mnt/locust/locustfile.py \
      --host http://api:8000 --headless -u 8 -r 2 -t 5m --csv /mnt/locust/results/run
  (the image needs eth-account: loadtest/run.ps1 / run.sh install it first)

Settings (env):
    MINTGATE_ORIGIN   the public origin the server expects in SIWE + Origin (PUBLIC_BASE_URL)
    MINTGATE_CHAIN_ID chain id named in the SIWE message (default 84532 = Base Sepolia)
    SAMPLES_DIR       artwork files to upload (default /samples); only genuine samples are used,
                      so no FAIL / REVIEW verdict is anchored on chain by the chain worker
    POLL_S            poll interval (default 0.5 s); THINK_S pause between uploads (default 1 s)

Do not point this at the public deployment without raising RATE_ANALYZE_PER_HOUR for the run:
the per-IP limit (60 / hour) is the first thing it hits.
"""

import hashlib
import os
import random
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from eth_account import Account
from eth_account.messages import encode_defunct
from locust import HttpUser, between, events, task

ORIGIN = os.environ.get("MINTGATE_ORIGIN", "http://127.0.0.1:8080").rstrip("/")
DOMAIN = urlsplit(ORIGIN).netloc
CHAIN_ID = int(os.environ.get("MINTGATE_CHAIN_ID", "84532"))
POLL_S = float(os.environ.get("POLL_S", "0.5"))
THINK_S = float(os.environ.get("THINK_S", "1"))
SAMPLES = Path(os.environ.get("SAMPLES_DIR", "/samples"))
GENUINE = ("01_genuine_painting.png", "02_genuine_photo.png", "03_genuine_nft_collection_art.png")
STATEMENT = "Sign in to Mint-Gate to submit and mint artwork from this wallet."
JOB_TIMEOUT_S = 300


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def siwe_text(address: str, nonce: str) -> str:
    """Same text as backend/auth.py SiweMessage.text() (no optional fields)."""
    return "\n".join(
        [
            f"{DOMAIN} wants you to sign in with your Ethereum account:",
            address,
            "",
            STATEMENT,
            "",
            f"URI: {ORIGIN}",
            "Version: 1",
            f"Chain ID: {CHAIN_ID}",
            f"Nonce: {nonce}",
            f"Issued At: {_now()}",
        ]
    )


def claim_message(wallet: str, sha: str, issued_at: str) -> str:
    """Same text as backend/auth.py claim_message()."""
    return (
        "Mint-Gate artwork submission\n"
        "I submit this artwork for verification and claim to be its creator.\n\n"
        f"Domain: {DOMAIN}\n"
        f"Wallet: {wallet}\n"
        f"File SHA-256: 0x{sha}\n"
        f"Issued At: {issued_at}"
    )


def _sign(acct, text: str) -> str:
    sig = acct.sign_message(encode_defunct(text=text)).signature.hex()
    return sig if sig.startswith("0x") else "0x" + sig


FILES = [(n, (SAMPLES / n).read_bytes()) for n in GENUINE if (SAMPLES / n).exists()]


class Artist(HttpUser):
    wait_time = between(THINK_S, THINK_S * 2)

    def on_start(self):
        if not FILES:
            raise RuntimeError(f"no genuine samples in {SAMPLES}")
        self.acct = Account.from_key("0x" + secrets.token_hex(32))
        self.headers = {"Origin": ORIGIN}
        nonce = self.client.get("/api/auth/nonce", name="auth: nonce").json()["nonce"]
        text = siwe_text(self.acct.address, nonce)
        r = self.client.post(
            "/api/auth/verify",
            json={"message": text, "signature": _sign(self.acct, text)},
            headers=self.headers,
            name="auth: verify (SIWE)",
        )
        r.raise_for_status()
        # requests drops Secure (__Host-) cookies on http://: send the session cookie explicitly
        cookie = r.headers["Set-Cookie"].split(";", 1)[0]
        self.client.cookies.clear()
        self.headers |= {"Cookie": cookie, "X-CSRF-Token": r.json()["csrf"]}

    @task
    def analyse(self):
        name, raw = random.choice(FILES)
        issued = _now()
        sha = hashlib.sha256(raw).hexdigest()
        t0 = time.perf_counter()
        with self.client.post(
            "/api/analyze",
            files={"image": (name, raw, "image/png")},
            data={
                "claim_issued_at": issued,
                "claim_signature": _sign(self.acct, claim_message(self.acct.address, sha, issued)),
            },
            headers=self.headers,
            name="analyse: submit (202)",
            catch_response=True,
        ) as r:
            if r.status_code != 202:
                r.failure(f"HTTP {r.status_code}: {r.text[:120]}")
                return
            job = r.json()["job_id"]
        while True:
            time.sleep(POLL_S)
            body = self.client.get(f"/api/jobs/{job}", headers=self.headers, name="analyse: poll job").json()
            status = body.get("status")
            if status == "done":
                ms = (time.perf_counter() - t0) * 1000
                events.request.fire(
                    request_type="E2E", name="analyse: end-to-end", response_time=ms, response_length=0, exception=None
                )
                verdict = body["report"].get("decision", "?")
                events.request.fire(
                    request_type="VERDICT",
                    name=f"analyse: verdict {verdict}",
                    response_time=0,
                    response_length=0,
                    exception=None,
                )
                return
            if status in ("error", "invalid") or time.perf_counter() - t0 > JOB_TIMEOUT_S:
                events.request.fire(
                    request_type="E2E",
                    name="analyse: end-to-end",
                    response_time=(time.perf_counter() - t0) * 1000,
                    response_length=0,
                    exception=RuntimeError(f"job {status or 'timeout'}: {body.get('error')}"),
                )
                return
