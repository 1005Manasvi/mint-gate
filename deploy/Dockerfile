# syntax=docker/dockerfile:1.7
# Mint-Gate production images (Phase 7). One Dockerfile, two targets (build from the repo root):
#
#   api     API (gunicorn), chain indexer, chain-queue worker, alert monitor, DB migrations.
#           No torch, no models: small and quick to start (the API scales to zero).
#   worker  analysis worker: CPU PyTorch + the shipped models baked in (no download at start-up).
#
#   docker build -f deploy/Dockerfile --target api    -t mint-gate-api .
#   docker build -f deploy/Dockerfile --target worker -t mint-gate-worker .
#
# The `models` stage downloads the weights and checks every SHA-256 pinned in git. A local build
# can reuse weights already on disk instead (deploy/README.md):  --build-context models=<dir>
# The container command picks the role: api | indexer | chain | worker | monitor | migrate
# (deploy/entrypoint.sh).

ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# ---- shared base: a venv in /opt/venv, non-root user --------------------------------------------
FROM ${PYTHON_IMAGE} AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH
RUN python -m venv /opt/venv && pip install --upgrade "pip>=25.3" "setuptools>=80"

FROM base AS api-deps
# flaky networks: retry, time out stalled connections, resume partial downloads
ENV PIP_RETRIES=10 PIP_DEFAULT_TIMEOUT=60 PIP_RESUME_RETRIES=10
COPY deploy/requirements-api.txt /tmp/
RUN pip install -r /tmp/requirements-api.txt
# nothing installs packages at runtime: drop pip (its vendored metadata also trips scanners)
RUN python -m pip uninstall -y pip

FROM base AS worker-deps
# pdqhash ships no Linux wheel: it compiles from the sdist (build tools stay in this stage)
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
 && rm -rf /var/lib/apt/lists/*
COPY deploy/requirements-deploy.txt /tmp/
# one resolver run: the "+cpu" pins exist only on the PyTorch CPU index, every other pin comes from PyPI
RUN pip install --extra-index-url https://download.pytorch.org/whl/cpu \
      torch==2.6.0+cpu torchvision==0.21.0+cpu -r /tmp/requirements-deploy.txt \
 && pip install --no-deps invisible-watermark==0.2.0

FROM worker-deps AS worker-venv
RUN python -m pip uninstall -y pip

# ---- model weights (SHA-256 pinned in git; never unpickled except SSCD's pinned TorchScript) ------
FROM worker-deps AS models
WORKDIR /build/backend
COPY backend/config.py ./
COPY backend/detection/__init__.py backend/detection/backbones.py detection/
COPY backend/benchmark/__init__.py backend/benchmark/fetch_models.py benchmark/
# manifests + configs only (.dockerignore drops any local weights)
COPY backend/model/backbones model/backbones
# DINOv2-S (copy engine) lives in the HF cache format that transformers loads offline
RUN HF_HOME=/weights/hf python -m benchmark.fetch_models --only sscd,dinov2-small
# AI-detector vision towers; full checkpoints are downloaded to a throwaway cache
RUN HF_HOME=/tmp/hf python -c "from detection.backbones import fetch_vision as f; [print(f(k)) for k in ('clip-b32', 'siglip2-b16')]" \
 && rm -rf /tmp/hf \
 && mkdir -p /weights/model/copydet \
 && mv model/copydet/sscd_disc_mixup.torchscript.pt /weights/model/copydet/ \
 && for k in clip-b32 siglip2-b16; do mkdir -p /weights/model/backbones/$k; \
      mv model/backbones/$k/model.safetensors /weights/model/backbones/$k/; done \
 && rm -rf /weights/hf/xet /weights/hf/hub/.locks \
 && chmod -R a+rX /weights  # written by root with owner-only modes; the runtime user (uid 10001) must read them

# ---- runtime: common layout ----------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    APP_ENV=production \
    LOG_FORMAT=json \
    PORT=8000 \
    STORAGE_DIR=/data/storage \
    REFERENCE_DIR=/data/reference/seed \
    REFERENCE_ART_DIR=/data/reference/art
# the system Python's pip / setuptools are unused at runtime (old setuptools: CVE-2025-47273)
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
 && /usr/local/bin/python -m pip uninstall -y pip setuptools \
 && useradd --create-home --uid 10001 app \
 && mkdir -p /data/storage /data/reference && chown -R app /data
WORKDIR /app/backend
COPY --chmod=755 deploy/entrypoint.sh /usr/local/bin/mintgate
ENTRYPOINT ["mintgate"]

FROM runtime AS api
COPY --from=api-deps /opt/venv /opt/venv
COPY backend /app/backend
COPY frontend /app/frontend
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/healthz', timeout=4)" || exit 1
CMD ["api"]

FROM runtime AS worker
ENV HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    OMP_NUM_THREADS=2 \
    MINTGATE_TRUFOR=0
COPY --from=worker-venv /opt/venv /opt/venv
COPY backend /app/backend
COPY frontend /app/frontend
COPY --from=models /weights/hf /opt/hf
COPY --from=models /weights/model /app/backend/model
USER app
CMD ["worker"]
