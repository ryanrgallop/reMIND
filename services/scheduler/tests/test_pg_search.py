from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent.parent / "backend"
if BACKEND_DIR.is_dir() and str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from utils.conversations import pg_search  # noqa: E402


def test_filter_by_parser_unit() -> None:
    params: list[object] = []
    sql = pg_search.translate_filter_by(
        "userId:=`user-1` && discarded:=false && created_at:>=1000 && created_at:<=2000 && ledger_kind:=[`fact`,`goal`]",
        params,
    )
    assert "user_id = %s" in sql
    assert "created_at >= %s" in sql
    assert "created_at <= %s" in sql
    assert "user-1" in params
    assert 1000 in params and 2000 in params
    assert "fact" in params and "goal" in params

    id_params: list[object] = []
    id_sql = pg_search.translate_filter_by("userId:=`u1` && id:=[`u1:m1`,`m1`]", id_params)
    assert "doc_id = ANY(%s)" in id_sql
    assert ["u1:m1", "m1"] in id_params


def test_pg_search_live_parity() -> None:
    dsn = os.getenv("TEST_PG_SEARCH_DSN", "").strip()
    if not dsn:
        pytest.skip("TEST_PG_SEARCH_DSN not set")

    client = pg_search.PgSearchClient(dsn=dsn)
    col_conv = f"conversations_{uuid.uuid4().hex[:6]}"
    col_mem = f"canonical_memory_atoms_{uuid.uuid4().hex[:6]}"

    # 1. Missing collection raises ObjectNotFound
    with pytest.raises(Exception) as exc_info:
        client.collections[col_conv].retrieve()
    assert type(exc_info.value).__name__ == "ObjectNotFound"

    # 2. Create + retrieve + update collection schema
    client.collections.create({"name": col_conv, "fields": [{"name": "userId", "type": "string"}]})
    assert client.collections[col_conv].retrieve()["name"] == col_conv
    client.collections[col_conv].update({"fields": [{"name": "discarded", "type": "bool"}]})
    field_names = {f["name"] for f in client.collections[col_conv].retrieve()["fields"]}
    assert {"userId", "discarded"} <= field_names

    # 3. Conversation upsert, keyword search, prefix, typo tolerance, filters, sort, delete
    docs = [
        {
            "id": "c1",
            "userId": "u1",
            "created_at": 1700000100,
            "started_at": 1700000000,
            "finished_at": 1700000100,
            "discarded": False,
            "structured": {
                "title": "Lighthouse Beacon Schedule",
                "overview": "Order spare lantern bulbs from Harbor Supply before Thursday.",
            },
        },
        {
            "id": "c2",
            "userId": "u1",
            "created_at": 1700000500,
            "started_at": 1700000400,
            "finished_at": 1700000500,
            "discarded": True,
            "structured": {
                "title": "Discarded Lighthouse Draft",
                "overview": "Brief discarded test note.",
            },
        },
        {
            "id": "c3",
            "userId": "u2",
            "created_at": 1700000600,
            "started_at": 1700000550,
            "finished_at": 1700000600,
            "discarded": False,
            "structured": {
                "title": "Other User Lighthouse",
                "overview": "Must stay isolated from u1.",
            },
        },
    ]
    for d in docs:
        client.collections[col_conv].documents.upsert(d)

    # Exact keyword + user isolation + discarded=false
    r1 = client.collections[col_conv].documents.search(
        {
            "q": "lighthouse",
            "query_by": "structured.overview, structured.title",
            "filter_by": "userId:=u1 && discarded:=false",
            "sort_by": "created_at:desc",
            "per_page": 10,
            "page": 1,
        }
    )
    assert [h["document"]["id"] for h in r1["hits"]] == ["c1"]
    assert r1["found"] == 1

    # Typo tolerance via pg_trgm ("lighthuse" -> "Lighthouse")
    r_typo = client.collections[col_conv].documents.search(
        {
            "q": "lighthuse",
            "query_by": "structured.overview, structured.title",
            "filter_by": "userId:=u1 && discarded:=false",
            "sort_by": "created_at:desc",
        }
    )
    assert [h["document"]["id"] for h in r_typo["hits"]] == ["c1"]

    # Wildcard browse + date range + sort order
    r_all = client.collections[col_conv].documents.search(
        {
            "q": "*",
            "query_by": "structured.overview, structured.title",
            "filter_by": "userId:=u1 && created_at:>=1700000050 && created_at:<=1700000600",
            "sort_by": "created_at:desc",
        }
    )
    assert [h["document"]["id"] for h in r_all["hits"]] == ["c2", "c1"]

    # 4. Canonical memory atoms + ledger_kind list filter + filter delete
    client.collections.create({"name": col_mem, "fields": [{"name": "memory_id", "type": "string"}]})
    client.collections[col_mem].documents.upsert(
        {
            "id": "u1:m1",
            "memory_id": "m1",
            "userId": "u1",
            "content": "My sister Emma lives in Portland and works as a nurse.",
            "layer": "long_term",
            "status": "active",
            "schema_version": 1,
            "entity_terms": "Emma Portland",
            "predicate": "occupation",
            "created_at": 1700001000,
            "ledger_index_version": 1,
            "ledger_schema_version": "knowledge_ledger.v1",
            "ledger_row_state": "open",
            "ledger_kind": "fact",
        }
    )
    r_mem = client.collections[col_mem].documents.search(
        {
            "q": "nurse",
            "query_by": "content,entity_terms,predicate",
            "filter_by": (
                "userId:=`u1` && layer:=long_term && status:=active && schema_version:=1 "
                "&& ledger_index_version:=1 && ledger_schema_version:=`knowledge_ledger.v1` "
                "&& ledger_row_state:=`open` && ledger_kind:=[`fact`,`goal`]"
            ),
            "sort_by": "created_at:desc",
        }
    )
    assert [h["document"]["memory_id"] for h in r_mem["hits"]] == ["m1"]

    # Filter delete + single delete + ObjectNotFound
    del_res = client.collections[col_mem].documents.delete({"filter_by": "userId:=`u1` && id:=[`u1:m1`,`m1`]"})
    assert del_res["num_deleted"] == 1
    with pytest.raises(Exception) as exc_del:
        client.collections[col_mem].documents["u1:m1"].delete()
    assert type(exc_del.value).__name__ == "ObjectNotFound"

    # Cleanup
    client.collections[col_conv].documents.delete({"filter_by": "userId:=u1"})
    client.collections[col_conv].documents.delete({"filter_by": "userId:=u2"})
