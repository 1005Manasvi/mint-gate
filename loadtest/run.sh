#!/bin/sh
# Headless Locust run against the compose stack (deploy/compose.prod.yml), from the repo root:
#   sh loadtest/run.sh <name> <users> <spawn rate> <duration>      e.g.  sh loadtest/run.sh u8 8 2 5m
# Writes loadtest/results/<name>_stats.csv (+ _stats_history.csv, _failures.csv).
# Start the stack WITHOUT the chain worker and with ANCHOR_FAILED_VERDICTS=0 and a high
# RATE_ANALYZE_PER_HOUR (docs/deploy.md "Load test"): otherwise the run spends testnet gas.
set -e
name="${1:-run}"; users="${2:-4}"; rate="${3:-1}"; dur="${4:-3m}"
mkdir -p loadtest/results
MSYS_NO_PATHCONV=1 docker run --rm -u root --network "${NETWORK:-mintgate_default}" \
  -v "${REPO:-$(pwd)}/loadtest:/mnt/locust" -v "${REPO:-$(pwd)}/backend/demo_samples:/samples:ro" \
  -e MINTGATE_ORIGIN="${MINTGATE_ORIGIN:-http://127.0.0.1:8080}" -e MINTGATE_CHAIN_ID="${MINTGATE_CHAIN_ID:-84532}" \
  --entrypoint sh locustio/locust:2.37.10 -c \
  "pip install -q --disable-pip-version-check eth-account==0.13.7 && locust -f /mnt/locust/locustfile.py --host ${HOST:-http://api:8000} \
   --headless -u $users -r $rate -t $dur --stop-timeout 120 --csv /mnt/locust/results/$name --only-summary"
