#!/usr/bin/env python3
"""One-shot idempotent migration from Qdrant to Postgres pgvector (omi_vectors).

Reads every point from a Qdrant collection (scroll with payloads & vectors) and
upserts into Postgres `omi_vectors`, then verifies 1:1 point count and ID parity.

Example:
  python3 scripts/migrate-qdrant-to-pgvector.py \
    --qdrant-url http://qdrant:6333 \
    --pg-dsn postgres://omi:password@postgres:5432/omi?sslmode=disable \
    --index-name omi-local
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from typing import Any

import psycopg


def _qdrant_json(url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _format_vector(values: list[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def migrate(qdrant_url: str, pg_dsn: str, index_name: str, batch_size: int = 256) -> tuple[int, int]:
    base = qdrant_url.rstrip("/")
    enc = urllib.parse.quote(index_name, safe="")
    info = _qdrant_json(f"{base}/collections/{enc}")
    expected = int((info.get("result") or {}).get("points_count") or 0)

    migrated = 0
    seen_keys: set[tuple[str, str]] = set()
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS omi_vectors (
                    index_name TEXT NOT NULL,
                    namespace  TEXT NOT NULL,
                    vector_id  TEXT NOT NULL,
                    embedding  vector NOT NULL,
                    metadata   JSONB NOT NULL DEFAULT '{}'::jsonb,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (index_name, namespace, vector_id)
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS omi_vectors_ns_idx ON omi_vectors (index_name, namespace)")
            cur.execute(
                "CREATE INDEX IF NOT EXISTS omi_vectors_uid_idx "
                "ON omi_vectors (index_name, namespace, (metadata->>'uid'))"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS omi_vectors_md_gin ON omi_vectors USING gin (metadata jsonb_path_ops)"
            )

        offset: Any = None
        while True:
            body: dict[str, Any] = {"limit": batch_size, "with_payload": True, "with_vector": True}
            if offset is not None:
                body["offset"] = offset
            res = _qdrant_json(f"{base}/collections/{enc}/points/scroll", body).get("result") or {}
            points = res.get("points") or []
            if not points:
                break
            rows = []
            for p in points:
                payload = p.get("payload") or {}
                ns = str(payload.get("_ns") or "")
                vid = str(payload.get("_pid") or p["id"])
                md = payload.get("md") or {}
                vec = p.get("vector")
                if not isinstance(vec, list):
                    continue
                seen_keys.add((ns, vid))
                rows.append((index_name, ns, vid, _format_vector(vec), json.dumps(md)))
            if rows:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany(
                            """
                            INSERT INTO omi_vectors (index_name, namespace, vector_id, embedding, metadata, updated_at)
                            VALUES (%s, %s, %s, %s::vector, %s::jsonb, now())
                            ON CONFLICT (index_name, namespace, vector_id)
                            DO UPDATE SET
                                embedding = EXCLUDED.embedding,
                                metadata = EXCLUDED.metadata,
                                updated_at = now()
                            """,
                            rows,
                        )
                migrated += len(rows)
            offset = res.get("next_page_offset")
            if offset is None:
                break

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM omi_vectors WHERE index_name = %s", (index_name,))
            pg_count = int(cur.fetchone()[0])

    if len(seen_keys) != expected or pg_count < expected:
        raise RuntimeError(
            f"Migration mismatch for index={index_name!r}: qdrant={expected}, migrated_unique={len(seen_keys)}, pg={pg_count}"
        )
    return expected, pg_count


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Qdrant vectors into Postgres pgvector (omi_vectors)")
    parser.add_argument("--qdrant-url", required=True)
    parser.add_argument("--pg-dsn", required=True)
    parser.add_argument("--index-name", default="omi-local")
    parser.add_argument("--batch-size", type=int, default=256)
    args = parser.parse_args()
    q_count, pg_count = migrate(args.qdrant_url, args.pg_dsn, args.index_name, batch_size=args.batch_size)
    print(f"Migrated {q_count} Qdrant points -> Postgres omi_vectors (index={args.index_name}, pg_total={pg_count})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
