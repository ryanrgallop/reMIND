# syntax=docker/dockerfile:1.7
ARG PG_BASE_IMAGE=postgres:16-alpine
ARG PGVECTOR_VERSION=v0.8.0

FROM ${PG_BASE_IMAGE} AS builder
ARG PGVECTOR_VERSION

RUN apk add --no-cache git build-base && \
    git clone --branch "${PGVECTOR_VERSION}" --depth 1 https://github.com/pgvector/pgvector.git /tmp/pgvector && \
    cd /tmp/pgvector && \
    make OPTFLAGS="" with_llvm=no && \
    make OPTFLAGS="" with_llvm=no install && \
    rm -rf /tmp/pgvector

FROM ${PG_BASE_IMAGE}

COPY --from=builder /usr/local/lib/postgresql/vector.so /usr/local/lib/postgresql/vector.so
COPY --from=builder /usr/local/share/postgresql/extension/vector* /usr/local/share/postgresql/extension/
