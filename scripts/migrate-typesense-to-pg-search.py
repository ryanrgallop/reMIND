#!/usr/bin/env python3
"""One-shot idempotent migration from Typesense into Postgres FTS (omi_search_documents).

Exports all Typesense collections and documents and loads them into Postgres
`omi_search_collections` and `omi_search_documents`, verifying 1:1 document counts.

Example:
  python3 scripts/migrate-typesense-to-pg-search.py \
    --typesense-url http://typesense:8108 \
    --typesense-api-key "$TYPESENSE_API_KEY" \
    --pg-dsn postgres://omi:password@postgres:5432/omi?sslmode=disable
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from utils.conversations.pg_search import PgSearchClient  # noqa: E402


def _ts_get(url: str, api_key: str) -> bytes:
    req = urllib.request.Request(url, headers={"X-TYPESENSE-API-KEY": api_key})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def migrate(typesense_url: str, api_key: str, pg_dsn: str) -> dict[str, int]:
    base = typesense_url.rstrip("/")
    cols = json.loads(_ts_get(f"{base}/collections", api_key).decode("utf-8"))
    pg = PgSearchClient(dsn=pg_dsn)
    counts: dict[str, int] = {}

    for col in sorted(cols, key=lambda c: c["name"]):
        name = str(col["name"])
        expected = int(col.get("num_documents") or 0)
        pg.collections.create(col)
        exported = _ts_get(f"{base}/collections/{name}/documents/export", api_key).decode("utf-8")
        docs = [json.loads(line) for line in exported.splitlines() if line.strip()]
        for doc in docs:
            pg.collections[name].documents.upsert(doc)
        res = pg.collections[name].documents.search({"q": "*", "per_page": 1, "page": 1})
        actual = int(res.get("found") or 0)
        if actual < expected:
            raise RuntimeError(f"Collection {name!r} count mismatch: typesense={expected}, postgres={actual}")
        counts[name] = actual

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Typesense collections into Postgres FTS")
    parser.add_argument("--typesense-url", required=True)
    parser.add_argument("--typesense-api-key", required=True)
    parser.add_argument("--pg-dsn", required=True)
    args = parser.parse_args()
    counts = migrate(args.typesense_url, args.typesense_api_key, args.pg_dsn)
    print(f"Migrated Typesense -> Postgres FTS: {json.dumps(counts, sort_keys=True)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
