from __future__ import annotations

import math
import os
import sys
import threading
import uuid
from pathlib import Path

import httpx
import pytest

SCHED_DIR = Path(__file__).resolve().parent.parent
if str(SCHED_DIR) not in sys.path:
    sys.path.insert(0, str(SCHED_DIR))

import pgvector_pinecone as pgv  # noqa: E402


def _unit_vec(dims: int, primary_idx: int, secondary_idx: int | None = None, secondary_weight: float = 0.25) -> list[float]:
    vec = [0.0] * dims
    vec[primary_idx % dims] = 1.0
    if secondary_idx is not None:
        vec[secondary_idx % dims] += secondary_weight
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec]


def test_filter_sql_translation_unit() -> None:
    params: list[object] = []
    sql = pgv.translate_filter_sql(
        {
            "$and": [
                {"uid": "u1"},
                {"rank": {"$gt": 3, "$lte": 10}},
                {"$or": [{"kind": {"$in": ["a", "b"]}}, {"tag": {"$exists": False}}]},
            ]
        },
        params,
    )
    assert "metadata->" in sql
    assert "jsonb_typeof" in sql
    assert "u1" in params
    assert 3.0 in params and 10.0 in params

    assert "FALSE" in pgv.translate_filter_sql({"kind": {"$in": []}}, [])
    assert "TRUE" in pgv.translate_filter_sql({"kind": {"$nin": []}}, [])
    assert "FALSE" in pgv.translate_filter_sql({"$or": []}, [])

    with pytest.raises(pgv.ApiError):
        pgv.translate_filter_sql({"$bogus": []}, [])
    with pytest.raises(pgv.ApiError):
        pgv.translate_filter_sql({"rank": {"$gt": "not-a-number"}}, [])


@pytest.mark.parametrize("dims", [8, 3072])
def test_pgvector_pinecone_live_roundtrip(dims: int) -> None:
    dsn = os.getenv("TEST_PGVECTOR_DSN", "").strip()
    if not dsn:
        pytest.skip("TEST_PGVECTOR_DSN not set")

    idx_name = f"test-idx-{dims}-{uuid.uuid4().hex[:6]}"
    cfg = pgv.PgVectorConfig(
        dsn=dsn,
        host="127.0.0.1",
        port=0,
        embed_dims=dims,
        index_name=idx_name,
    )
    srv = pgv.create_server(cfg)
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with httpx.Client(base_url=base_url, timeout=30.0) as http:
            h = http.get("/health")
            assert h.status_code == 200
            assert h.json()["ok"] is True
            assert h.json()["backend"] == "pgvector"
            assert h.json()["dimension"] == dims

            desc = http.get(f"/indexes/{idx_name}")
            assert desc.status_code == 200
            assert desc.json()["dimension"] == dims

            ns_a = f"ns-a-{uuid.uuid4().hex[:6]}"
            ns_b = f"ns-b-{uuid.uuid4().hex[:6]}"

            up_a = http.post(
                "/vectors/upsert",
                json={
                    "namespace": ns_a,
                    "vectors": [
                        {
                            "id": "v1",
                            "values": _unit_vec(dims, 0),
                            "metadata": {
                                "uid": "u1",
                                "kind": "note",
                                "rank": 3.0,
                                "archived": False,
                                "tag": "alpha",
                                "topics": ["harbor", "lighthouse"],
                            },
                        },
                        {
                            "id": "v2",
                            "values": _unit_vec(dims, 0, 1, 0.1),
                            "metadata": {
                                "uid": "u1",
                                "kind": "task",
                                "rank": 10,
                                "archived": True,
                                "tag": "beta",
                                "topics": ["pickleball"],
                            },
                        },
                        {
                            "id": "v3",
                            "values": _unit_vec(dims, 0, 2, 0.1),
                            "metadata": {"uid": "u2", "kind": "note", "rank": 20, "archived": False},
                        },
                    ],
                },
            )
            assert up_a.status_code == 200
            assert up_a.json()["upsertedCount"] == 3
            lsn1 = int(up_a.headers["x-pinecone-request-lsn"])

            http.post(
                "/vectors/upsert",
                json={
                    "namespace": ns_b,
                    "vectors": [{"id": "v1", "values": _unit_vec(dims, 3), "metadata": {"uid": "u9"}}],
                },
            ).raise_for_status()

            # Dimension mismatch rejected with Pinecone code 3
            bad = http.post("/vectors/upsert", json={"namespace": ns_a, "vectors": [{"id": "bad", "values": [1.0, 2.0]}]})
            assert bad.status_code == 400 and bad.json()["code"] == 3

            def query_ids(flt: dict) -> set[str]:
                res = http.post(
                    "/query",
                    json={"namespace": ns_a, "vector": _unit_vec(dims, 0), "topK": 10, "filter": flt},
                )
                assert res.status_code == 200, res.text
                assert int(res.headers["x-pinecone-max-indexed-lsn"]) >= lsn1
                return {m["id"] for m in res.json()["matches"]}

            assert query_ids({"uid": "u1"}) == {"v1", "v2"}
            assert query_ids({"rank": {"$eq": 3}}) == {"v1"}
            assert query_ids({"archived": {"$eq": True}}) == {"v2"}
            assert query_ids({"uid": {"$ne": "u1"}}) == {"v3"}
            assert query_ids({"rank": {"$gt": 3, "$lte": 10}}) == {"v2"}
            assert query_ids({"rank": {"$gte": 10, "$lt": 20}}) == {"v2"}
            assert query_ids({"kind": {"$in": ["task"]}}) == {"v2"}
            assert query_ids({"topics": {"$in": ["lighthouse"]}}) == {"v1"}
            assert query_ids({"rank": {"$in": [3, 20]}}) == {"v1", "v3"}
            assert query_ids({"kind": {"$in": []}}) == set()
            assert query_ids({"kind": {"$nin": ["task"]}}) == {"v1", "v3"}
            assert query_ids({"tag": {"$exists": True}}) == {"v1", "v2"}
            assert query_ids({"tag": {"$exists": False}}) == {"v3"}
            assert query_ids({"$and": [{"uid": "u1"}, {"rank": {"$gte": 5}}]}) == {"v2"}
            assert query_ids({"$or": [{"rank": 3}, {"uid": "u2"}]}) == {"v1", "v3"}
            assert query_ids({"$or": []}) == set()

            # Update merges metadata & updates vector
            http.post(
                "/vectors/update",
                json={"namespace": ns_a, "id": "v1", "values": _unit_vec(dims, 4), "setMetadata": {"reviewed": True}},
            ).raise_for_status()
            fetched = http.get("/vectors/fetch", params=[("namespace", ns_a), ("ids", "v1")]).json()
            assert fetched["vectors"]["v1"]["metadata"]["reviewed"] is True
            assert fetched["vectors"]["v1"]["metadata"]["uid"] == "u1"
            assert pytest.approx(fetched["vectors"]["v1"]["values"][4 % dims], abs=1e-4) == 1.0

            # List pagination
            p1 = http.get("/vectors/list", params={"namespace": ns_a, "prefix": "v", "limit": 2}).json()
            assert [v["id"] for v in p1["vectors"]] == ["v1", "v2"]
            p2 = http.get(
                "/vectors/list",
                params={"namespace": ns_a, "prefix": "v", "limit": 2, "paginationToken": p1["pagination"]["next"]},
            ).json()
            assert [v["id"] for v in p2["vectors"]] == ["v3"]
            assert "pagination" not in p2

            # Delete by ids, filter, and deleteAll without touching ns_b
            http.post("/vectors/delete", json={"namespace": ns_a, "ids": ["v2"]}).raise_for_status()
            http.post("/vectors/delete", json={"namespace": ns_a, "filter": {"uid": "u2"}}).raise_for_status()
            assert [v["id"] for v in http.get("/vectors/list", params={"namespace": ns_a}).json()["vectors"]] == ["v1"]
            http.post("/vectors/delete", json={"namespace": ns_a, "deleteAll": True}).raise_for_status()
            assert http.get("/vectors/list", params={"namespace": ns_a}).json()["vectors"] == []
            stats = http.post("/describe_index_stats", json={}).json()
            assert ns_a not in stats["namespaces"]
            assert stats["namespaces"][ns_b]["vectorCount"] == 1
            http.post("/vectors/delete", json={"namespace": ns_b, "deleteAll": True}).raise_for_status()
    finally:
        srv.shutdown()
        srv.server_close()
