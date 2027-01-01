# syntax=docker/dockerfile:1.7
ARG PYTHON_BASE_IMAGE=python:3.11-slim-bookworm
ARG UV_VERSION=0.11.13

FROM ${PYTHON_BASE_IMAGE} AS builder

ARG UV_VERSION

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    git \
    gcc \
    g++ \
    python3-dev \
    pkg-config \
    libopus-dev \
    libsndfile1-dev \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv && \
    python3 -m pip install --no-cache-dir "uv==${UV_VERSION}"
ENV PATH="/opt/venv/bin:$PATH"

COPY backend/requirements.txt /tmp/requirements.txt
COPY services/llm-shim/requirements.txt /tmp/llm-shim-requirements.txt

RUN uv pip install \
    --python /opt/venv/bin/python \
    --no-cache \
    --compile-bytecode \
    -r /tmp/requirements.txt \
    -r /tmp/llm-shim-requirements.txt

FROM ${PYTHON_BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    ffmpeg \
    libjemalloc2 \
    libopus0 \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

ENV LD_PRELOAD="libjemalloc.so.2"

COPY --from=builder /opt/venv /opt/venv
COPY backend/ /app/
COPY services/scheduler/ /opt/scheduler/
COPY services/llm-shim/app/ /opt/llm_shim/app/

ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache

RUN printf '[]\n' > /app/selfhost-releases.json && \
    mkdir -p /opt/tiktoken-cache /data/files && \
    python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" && \
    chmod -R a+rX /opt/scheduler /opt/llm_shim /opt/tiktoken-cache && \
    python -m compileall -q -j 0 -x '(^|/)tests/' /app /opt/llm_shim && \
    groupadd --system --gid 10001 omi && \
    useradd --system --uid 10001 --gid omi --no-create-home omi && \
    chown -R omi:omi /app /data/files

ENV PYTHONPATH="/app:/opt/scheduler"

USER omi

EXPOSE 8080
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080", "--loop", "uvloop", "--timeout-graceful-shutdown", "60"]
