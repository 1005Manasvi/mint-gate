# Operations runbook (Phase 7)

Deployment and costs: [deploy.md](deploy.md). On-chain governance and key rotation for the Safe /
timelock / reviewer roles: [governance.md](governance.md). This file covers the running service.

## Health, logs, metrics

| Endpoint | Meaning | Used by |
|---|---|---|
| `GET /healthz` | the process answers (no dependency checks) | liveness probe, Docker `HEALTHCHECK` |
| `GET /readyz` | Postgres + Redis answer, schema at the Alembic head, a network is deployed | readiness probe, `deploy.ps1` smoke test |
| `GET /api/status` | policy, models, networks, indexer block, queue lengths | the app's status bar |

- **Logs:** `LOG_FORMAT=json` (default in the images): one JSON object per line with `ts`, `level`, `service`,
  `logger`, `msg` and fields such as `request_id`, `route`, `status`, `duration_ms`, `job_id`, `decision`.
  Every response carries `X-Request-ID` (a sane incoming one is kept), so a user report can be traced.
  Query strings, secrets and RPC / webhook URLs are never logged. Azure: Log Analytics →
  `ContainerAppConsoleLogs_CL | where ContainerAppName_s == "mintgate-api" | extend j = parse_json(Log_s)`.
- **Request metrics:** each API instance counts requests, 4xx, 5xx and latency per minute in Redis
  (`metrics.py`, kept 2 h). `python -m ops.monitor --once --json` prints the current check values.

## Alerts (`python -m ops.monitor`)

Runs inside the `tick` job every 5 minutes (Azure) or as the `monitor` service (compose). Posts to
`ALERT_WEBHOOK_URL` (default: `DISCORD_WEBHOOK_URL`) when a check starts firing, every 6 h while it fires, and a
"resolved" message when it clears. Posting goes straight to Discord, not through the queue.

| Alert | Fires when (config.py `ALERT_*`) | First response |
|---|---|---|
| `db` / `redis` | Postgres / Redis unreachable | Azure: restart the Redis app / check the Postgres server is not stopped; compose: `docker compose ps` |
| `error_rate` | > 5 % of ≥ 20 API responses were 5xx in 10 min | logs: `status >= 500` by `route`; roll back the image if a deploy just happened |
| `queue_depth` | > 20 queued analysis jobs | worker stuck or overloaded: raise `maxReplicas` or check worker logs |
| `queue_age` | the oldest queued job waited > 10 min | worker not scaled up (KEDA rule / Redis password) or crashing at start (model load) |
| `wallet:<net>` | verifier wallet < 0.01 ETH | top up from a faucet (Sepolia PoW faucet, Base Sepolia via Coinbase); REVIEW / FAIL anchoring is retried meanwhile |
| `indexer:<net>` | cursor unchanged for 30 min | RPC down or rate-limited: switch `rpc-url-<net>` (Key Vault) and restart; see "Indexer" below |

**Test the alert path** (acceptance check, also after changing the webhook):
`python -m ops.monitor --test` (or `az containerapp job start -n mintgate-tick` after setting
`ALERT_WINDOW_MIN` low). The test message is marked as a test.

## Secret rotation

Secrets live in Key Vault (Azure) or `backend/.env` (self-hosted); never in images, compose files or git.
After any change in Key Vault, restart the apps so they re-read it (Container Apps cache Key Vault references):
`az containerapp revision restart` for `mintgate-api` / `-worker`, the jobs pick it up on their next run.

| Secret | Rotate when | How |
|---|---|---|
| `verifier-private-key` | leak suspected, or yearly | 1. New wallet; fund it. 2. Safe proposal: `python -m governance propose <net> grant-role VERIFIER_ROLE <new> --sign`, second owner signs on `/explorer`, anyone executes. 3. Key Vault: set the new key, restart apps. 4. Safe: `propose <net> revoke-role VERIFIER_ROLE <old>`. Verdicts signed by the old key stay valid only while it holds the role (checked at submission). |
| `reviewer-key` (fallback) | leak suspected | Prefer `REVIEWER_KEY_DISABLED=1` (reviewers are SIWE wallets with `REVIEWER_ROLE`). Otherwise set a new 32-char random value and restart the API. |
| `pinata-jwt` | leak suspected, or yearly | Pinata dashboard → API keys → new JWT (pinning scope only) → Key Vault → restart → revoke the old key. |
| `discord-webhook-url` | leak suspected (spam) | Discord channel → Integrations → delete webhook, create a new one → Key Vault. |
| `rpc-url-<net>` (if Alchemy) / `ALCHEMY_API_KEY` | leak suspected | Alchemy dashboard → rotate key → Key Vault. |
| `pg-admin-password` + `database-url` | leak suspected | `az postgres flexible-server update --admin-password` (from a file / prompt, never on a shared terminal), then update `database-url` in Key Vault, restart apps. |
| `redis-password` + `redis-url` | leak suspected | Set both in Key Vault, restart `mintgate-redis` first, then the other apps. Signs everyone out. |
| Storage account key | leak suspected | `az storage account keys renew`, then re-run `deploy.ps1 -SkipData` (it re-reads the key for the file mounts). |

The deployer key (`0xeed8…eD7F`) holds no admin role since the Phase 6 hand-over; it is still the testnet
verifier and reviewer (see "Open" in PROGRESS.md).

## Incidents

1. **Stop the bleeding.** Bad verdicts: pause minting through the Safe (`python -m governance propose <net> pause --sign` + a second owner: governance.md).
   Bad image: roll back (`deploy.ps1 -SkipData -ApiImage ...:<previous sha> -WorkerImage ...:<previous sha>`).
2. **Find it.** Logs by `request_id` / `job_id`; `audit_log` (append-only) for who did what.
3. **Write it down.** Blameless note: timeline, impact (uploads / mints affected), cause, fix, follow-ups.

## Backups and restore

- Azure Postgres: automatic backups, 7 days, point-in-time restore (`az postgres flexible-server restore`).
- Reports are also pinned to IPFS at attestation time and verdict hashes are on chain, so a lost database can be
  rebuilt for minted art: `python -m indexer --from-deploy` re-creates tokens / disputes from chain events.
- The reference index is reproducible (`ingest` pipeline) but slow (days): keep a `pg_dump -Fc` of it.

## Indexer and RPCs

The backend's RPCs (`RPC_URL_<NET>`, Key Vault `rpc-url-<net>`) default to Tenderly's public gateways, the only
free endpoints measured here (2026-12-01) that keep history and accept wide log queries:

| RPC | `eth_getLogs` window | History |
|---|---|---|
| `https://sepolia.gateway.tenderly.co` | ≥ 1,000 blocks | yes |
| `https://base-sepolia.gateway.tenderly.co` | ≥ 50,000 blocks | yes |
| `ethereum-sepolia-rpc.publicnode.com` | – | "pruned history unavailable" |
| `sepolia.base.org` | ≤ 500 blocks (else HTTP 413) | yes |
| `sepolia.drpc.org` / `1rpc.io/sepolia` | 100 / 50 blocks | – |
| Alchemy free tier | 10 blocks | yes |

The indexer's default window is `INDEXER_CHUNK` (1,000). A first full index of a chain is best done once locally
(`python -m indexer --network baseSepolia --chunk 10000` against Tenderly) before the database is migrated;
afterwards the `tick` job only follows the head (~150 blocks per 5 min on Base Sepolia). The browsers' RPCs
(`PUBLIC_RPC_<NET>`, in the CSP) are separate and unchanged.
