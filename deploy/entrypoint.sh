#!/bin/sh
# Mint-Gate container roles. Usage: mintgate <role> [extra args]
#   api       gunicorn on $PORT (WEB_CONCURRENCY workers x 4 threads)
#   worker    analysis worker (models preloaded)        [worker image]
#   chain     chain-queue worker (REVIEW / FAIL verdicts, resolveReview, notifications)
#   indexer   chain indexer for CHAIN_NETWORKS (add --once for a scheduled job)
#   monitor   alert monitor (add --once for a scheduled job, --test to post a test alert)
#   tick      indexer --once + chain worker --burst + monitor --once (one scheduled pass)
#   migrate   alembic upgrade head
#   *         any other command is executed as given (e.g. python -m governance list)
set -e
cd /app/backend
role="${1:-api}"
[ $# -gt 0 ] && shift
case "$role" in
  api)
    exec gunicorn wsgi:app --bind "0.0.0.0:${PORT:-8000}" --workers "${WEB_CONCURRENCY:-2}" --threads 4 \
      --timeout 60 --graceful-timeout 20 --keep-alive 5 --worker-tmp-dir /dev/shm \
      --error-logfile - "$@" ;;
  worker)  exec python -m jobs.worker analysis --preload "$@" ;;
  chain)   exec python -m jobs.worker chain "$@" ;;
  indexer) exec python -m indexer "$@" ;;
  monitor) exec python -m ops.monitor "$@" ;;
  tick)
    # one scheduled pass of everything that need not run all the time (Azure: a cron job every 5 min):
    # follow the chains, drain the chain queue (verdicts, reviews, notifications), check alerts
    rc=0
    python -m indexer --once || rc=$?
    python -m jobs.worker chain --burst || rc=$?
    python -m ops.monitor --once || rc=$?
    exit $rc ;;
  migrate) exec python -m alembic upgrade head "$@" ;;
  *)       exec "$role" "$@" ;;
esac
