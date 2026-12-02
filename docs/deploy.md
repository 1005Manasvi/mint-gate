# Deployment (Phase 7)

Mint-Gate runs as containers built from one Dockerfile (`deploy/Dockerfile`):

| Image (GHCR) | Target | Contents | Roles (`deploy/entrypoint.sh`) |
|---|---|---|---|
| `ghcr.io/1005manasvi/mint-gate-api` | `api` | Flask app, web3, SQLAlchemy; **no torch, no models** | `api`, `indexer`, `chain`, `monitor`, `tick`, `migrate` |
| `ghcr.io/1005manasvi/mint-gate-worker` | `worker` | + CPU PyTorch 2.6, CLIP-B/32 + SigLIP 2 vision towers, SSCD, DINOv2-S (baked in, SHA-256 checked) | `worker` |

`.github/workflows/images.yml` builds both on every push to `main` (and on tags), smoke-tests them
(imports; models load offline), scans them with Trivy (fails on fixable CRITICAL) and pushes to GHCR.
The weights are downloaded at build time and must match the SHA-256 pinned in git
(`model/backbones/*/manifest.json`, the SSCD hash in `detection/fingerprints.py`, the DINOv2-S
revision in `benchmark/fetch_models.py`): a changed upstream file fails the build instead of shifting
every fingerprint away from the 285k-row reference index.

## Hosting must cost $0

The owner pays nothing. In order of preference:

1. **Azure for Students** (no card; $100 credit per year; when the credit runs out, services stop: nothing is
   ever billed). Infrastructure as code in `deploy/azure/` (Bicep + `deploy.ps1`).
2. **Oracle Cloud Always Free** A1 VM (4 OCPU / 24 GB): `deploy/compose.prod.yml` + the `tunnel` profile or
   Caddy. Needs a card for identity verification only; never upgrade to Pay As You Go.
3. **Laptop + Cloudflare quick tunnel** (no account): `deploy/compose.prod.yml --profile tunnel`, plus the recorded
   demo video for when the laptop is off.

Rejected for the full stack: Render / Koyeb / Fly free tiers (512 MB RAM; the worker needs ~2.5 GB), Neon /
Supabase free (0.5 GB database vs the ~4 GB index), Hugging Face Docker Spaces (PRO only), GCP e2-micro (1 GB).

## Azure architecture

```
                         Internet (HTTPS only, HTTP redirected)
                                       │
                ┌──────────────────────▼──────────────────────┐   Container Apps environment
                │ mintgate-api   0–2 replicas, 0.5 vCPU / 1 GiB │   (workload profiles: Consumption,
                │ gunicorn, /healthz liveness, /readyz ready    │    custom VNet 10.42.0.0/23: free)
                └───────┬────────────────┬─────────────────────┘
                        │ RQ jobs         │ sessions, rate limits
                ┌───────▼────────┐  ┌─────▼──────────────────┐
                │ mintgate-redis │◀─│ KEDA: list length of    │
                │ 1 replica, TCP │  │ rq:queue:analysis       │
                │ 0.25 vCPU      │  └─────┬──────────────────┘
                └───────▲────────┘        │ 0 → 1
                        │          ┌──────▼───────────────────────┐
                        │          │ mintgate-worker 0–1 replicas │
                        │          │ 2 vCPU / 4 GiB, CPU profile  │
                        │          └──────┬───────────────────────┘
   ┌────────────────────┴──────┐          │
   │ mintgate-tick (cron 5 min)│          │      Azure Files: storage (uploads, evidence,
   │ indexer --once            │          ├────▶ metadata, NFT thumbnails), reference (seed +
   │ chain worker --burst      │          │      protected paintings, read-only)
   │ monitor --once → Discord  │          │
   └────────────┬──────────────┘   ┌──────▼──────────────────────────────┐
                └─────────────────▶│ Postgres 16 Flexible B1ms + pgvector│
                                   │ 32 GB, 285k-reference index (HNSW)  │
                                   └─────────────────────────────────────┘
   Key Vault (RBAC): DB / Redis URLs, verifier key, reviewer key, Pinata JWT, Discord webhook, RPC URLs
     → read by every app through one user-assigned managed identity (no secrets in env files or images)
   Log Analytics: the apps' JSON log lines (daily cap 0.15 GB)   Budget: $10 / month, e-mail at 50 / 100 %
```

Choices:
- **Redis as a container app, not Azure Cache** (Basic C0 would spend ~$16 / month of the credit). It holds the
  queue, rate limits and SIWE sessions only, with no persistence: a restart loses queued jobs (the API reports them
  as lost, the artist re-submits) and signs everyone out. TCP ingress needs a custom VNet, which is free.
- **Worker scales to zero** (KEDA Redis list scaler). The first upload after idle waits for a cold start
  (image pull + ~20 s model load) before its job runs. Acceptable for a demo; set `minReplicas: 1` for a live event.
- **One scheduled `tick` job** instead of always-on indexer / chain worker / monitor containers: chain events are
  picked up within 5 minutes, REVIEW / FAIL verdicts are anchored within 5 minutes.
- **Postgres with public access + TLS + "Azure services" firewall rule**: a private endpoint needs a private DNS
  zone (paid). The admin password is random (32 chars) and only in Key Vault.
- **Observability without Application Insights**: structured JSON logs (`logsetup.py`) go to Log Analytics;
  alerts come from `ops/monitor.py` (error rate, queue depth / age, verifier balance < 0.01 ETH, indexer lag,
  Postgres / Redis down) posted to Discord. Azure Monitor log alert rules cost ~$1.50 each per month.

## Expected monthly cost (from the $100 credit)

Approximate list prices (Container Apps consumption: $0.000024 per active vCPU-second, $0.000003 per idle
vCPU-second and per GiB-second; the first 180,000 vCPU-s, 360,000 GiB-s and 2 M requests each month are free).
Check the Azure pricing calculator for your region before relying on these.

| Item | Usage assumption | ~USD / month |
|---|---|---|
| Redis container (always on, mostly idle) | 0.25 vCPU / 0.5 GiB × 730 h | 1–3 |
| `tick` job | 8,640 runs × ~30 s × 0.25 vCPU | 0–1.5 |
| Analysis worker | ~10 active hours (cold start + 5 min cool-down per burst) | 1–2 |
| API | ~20 active hours, scale to zero | 0–1 |
| Postgres B1ms + 32 GB | free for 12 months on student subscriptions (750 h) | 0 (later ~13: stop the server between demos) |
| Azure Files (~5 GB) + transactions | | 0.3–1 |
| Log Analytics | < 5 GB (capped at 0.15 GB / day) | 0 |
| Key Vault, VNet, managed identity | | ~0 |
| **Total** | | **~3–9** |

The $10 budget alert e-mails at 50 % and 100 % (actual) and at a 100 % forecast. If the credit runs low: stop the
Postgres server (`az postgres flexible-server stop`, compute is free while stopped; it restarts itself after 7 days),
set the worker and Redis to 0 replicas, or move to the Oracle / laptop fallback with `compose.prod.yml`.

## Deploy to Azure

Owner prerequisites (one-off): an Azure for Students subscription (college e-mail, no card), then `az login`.
After the first image build on GitHub, make both GHCR packages **public** (GitHub → Packages →
`mint-gate-api` / `mint-gate-worker` → Package settings → Change visibility), so Azure pulls them without
registry credentials.

```powershell
docker compose up -d                       # source database for the data upload
powershell -ExecutionPolicy Bypass -File deploy\azure\deploy.ps1 -Location centralindia
```

`deploy.ps1` refuses a subscription that is not "Azure for Students", then: resource group → Bicep pass 1 (logs,
VNet, environment, storage, Key Vault, Postgres, budget) → Key Vault secrets (from `backend/.env`, written through
temp files, never printed; passwords generated once and reused) → Bicep pass 2 (Redis, API, worker, `tick`,
`migrate`) → `pg_dump | pg_restore` of the local database through a temporary firewall rule for your IP → upload of
`storage/` and the reference images to Azure Files → migration job → `/readyz` smoke test. It is idempotent:
re-run with `-SkipData -ApiImage ...:<sha> -WorkerImage ...:<sha>` to roll out a new build.

## Self-hosted (fallbacks, and the local production-like run)

```powershell
docker build -f deploy/Dockerfile --target api    -t mint-gate-api:dev .
docker build -f deploy/Dockerfile --target worker -t mint-gate-worker:dev .
# (reuse local weights instead of downloading: --build-context models=<dir with weights/hf, weights/model>)
docker compose -f docker-compose.yml -f deploy/compose.prod.yml up -d            # http://127.0.0.1:8080
docker compose -f docker-compose.yml -f deploy/compose.prod.yml --profile tunnel up -d
docker compose -f docker-compose.yml -f deploy/compose.prod.yml logs tunnel      # https://<random>.trycloudflare.com
```

For the tunnel, set `MINTGATE_PUBLIC_URL=https://<random>.trycloudflare.com`,
`MINTGATE_SIWE_DOMAINS=<random>.trycloudflare.com` and `HSTS=1`, then recreate `api` and `worker`
(`up -d api worker`): SIWE only accepts the domain the server is configured for.

## Load test (Locust, 2026-12-01)

`loadtest/locustfile.py` runs the real async flow per simulated artist: a fresh wallet signs in (SIWE), signs
the SHA-256 of an upload, `POST /api/analyze` (202 + job id), then polls `/api/jobs/<id>` every 0.5 s until the
report exists. `sh loadtest/run.sh <name> <users> <rate> <duration>` (results in `loadtest/results/`).
Target: `deploy/compose.prod.yml` on the laptop, production images, one CPU worker (2 threads, `OMP_NUM_THREADS=2`),
the live 295k-reference index in Postgres, no chain worker (no testnet transactions), rate limit raised for the run.

| Artists | Analyses | Throughput | Submit p50 / p95 | End-to-end p50 / p95 | Failures |
|---|---|---|---|---|---|
| 1 | 47 | 0.26 / s | 47 / 62 ms | 2.1 / 2.2 s | 0 |
| 4 | 97 | 0.53 / s | 53 / 76 ms | 6.2 / 6.8 s | 0 |
| 8 | 105 | 0.55 / s | 51 / 71 ms | 13 / 14 s | 0 |

- One CPU worker saturates at **~0.55 analyses / s** (~1.8 s per upload, policy 5.1.0, GPU-only TruFor off). Beyond
  that, uploads queue: end-to-end time grows linearly with the queue while the API stays at ~50–75 ms p95, which is
  the point of the async design. Scale by adding worker replicas (`maxReplicas`), each ~1.5 GiB resident.
- **ONNX Runtime on Linux** (Phase 5 open item, `MINTGATE_CPU_ONNX=1`, exported towers mounted): no crash next to the
  copy engine (the Windows-only crash does not occur), 0 failures in 150 analyses; 4 artists: 0.56 / s, p50 5.2 s
  (vs 0.53 / s, 6.2 s). Kept **off** in the images: +7 % throughput does not pay for +720 MB of image (slower cold
  starts at scale-to-zero) and a second artefact to pin; revisit if the worker ever stays warm.
- Azure numbers (B1ms Postgres, Azure Files, cold starts) are to be measured after the Azure deployment.

## Public demo from the laptop (chosen hosting, 2026-12-02)

Azure for Students could not be activated, and nothing else hosts this stack 24/7 for $0 without a card, so the
project is shown as: the testnet contracts (always live, source-verified), a recorded demo video, and a **live
demo on demand** from the laptop behind a Cloudflare quick tunnel:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\start-demo.ps1        # prints https://<random>.trycloudflare.com
powershell -ExecutionPolicy Bypass -File deploy\start-demo.ps1 -Stop
```

The URL changes on every start and only works while the laptop is on. The Azure files stay ready for later.

**Verified through the tunnel on 2026-12-02** (Base Sepolia): a throwaway artist wallet signed in (SIWE over HTTPS),
uploaded an unseen Rijksmuseum painting (`rijks_SK-A-776.jpg`, PASS, score 96), received the EIP-712 attestation
(report + artwork pinned to IPFS, `ipfs://QmRGwtScb1aKuJibgT5AeHAHTnSPuuDsFiHTMTpgzWzEVR`) and paid its own mint:
`submitAndMint` tx `0x6c46b5583264ad635a3dd517649873d781b4687db711151eb3a2f1298d72c7dc` (492,591 gas) → token
**#1** of `MintGateNFTV2` on Base Sepolia `0xf45c9cB2358f1FC2D977Cff6d6661521e16349fB`, picked up by the indexer,
token API and page HTTP 200. The first analysis after the worker started took 39 s (cold caches; ~2 s afterwards
in the load test), so warm the worker up with one upload before a demo.
