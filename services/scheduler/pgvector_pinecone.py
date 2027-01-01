from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional, Sequence

import psycopg

log = logging.getLogger("pgvector_pinecone")


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class LsnClock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._value = 0

    def next(self) -> int:
        with self._lock:
            self._value += 1
            return self._value

    def current(self) -> int:
        with self._lock:
            return self._value


@dataclass(frozen=True)
class PgVectorConfig:
    dsn: str
    host: str = "0.0.0.0"
    port: int = 8090
    embed_dims: int = 768
    index_name: str = "omi-local"
    public_url: str = ""

    @classmethod
    def from_env(cls) -> "PgVectorConfig":
        dsn = os.getenv("PGVECTOR_DSN") or os.getenv("KORD_PG_DSN") or ""
        if not dsn:
            pg_user = os.getenv("POSTGRES_USER", "omi")
            pg_pass = os.getenv("POSTGRES_PASSWORD", "")
            pg_host = os.getenv("POSTGRES_HOST", "postgres")
            pg_port = os.getenv("POSTGRES_PORT", "5432")
            pg_db = os.getenv("POSTGRES_DB", "omi")
            dsn = f"postgres://{pg_user}:{pg_pass}@{pg_host}:{pg_port}/{pg_db}?sslmode=disable"
        return cls(
            dsn=dsn,
            host=os.getenv("PINECONE_HOST", "0.0.0.0"),
            port=int(os.getenv("PINECONE_PORT", "8090")),
            embed_dims=int(os.getenv("EMBED_DIMS", "768")),
            index_name=os.getenv("PINECONE_INDEX_NAME", "omi-local"),
            public_url=os.getenv("PINECONE_PUBLIC_URL", "").rstrip("/"),
        )


def _format_vector(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _parse_vector(raw: Any) -> list[float]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [float(x) for x in raw]
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return [float(x) for x in parsed]
    return []


def _validate_vector_dim(values: Any, expected: int) -> list[float]:
    if not isinstance(values, list) or len(values) != expected:
        actual = len(values) if isinstance(values, list) else 0
        raise ApiError(400, f"Vector dimension {actual} does not match the dimension of the index {expected}")
    out: list[float] = []
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ApiError(400, "Vector values must be numbers")
        f = float(v)
        if not math.isfinite(f):
            raise ApiError(400, "Vector values must be finite numbers")
        out.append(f)
    return out


def _scalar_sql(field: str, value: Any, params: list[Any]) -> str:
    if isinstance(value, bool):
        params.extend([field, value])
        return "(metadata->%s = to_jsonb(%s::boolean))"
    if isinstance(value, str):
        params.extend([field, value, field, field, value])
        return (
            "(metadata->%s = to_jsonb(%s::text) OR "
            "(jsonb_typeof(metadata->%s) = 'array' AND (metadata->%s) ? %s))"
        )
    if isinstance(value, (int, float)):
        params.extend([field, field, float(value)])
        return "(jsonb_typeof(metadata->%s) = 'number' AND (metadata->>%s)::double precision = %s)"
    raise ApiError(400, f"unsupported $eq value for {field}: {value!r}")


def _field_sql(field: str, spec: Any, params: list[Any]) -> str:
    if not isinstance(spec, dict):
        spec = {"$eq": spec}
    if not spec:
        raise ApiError(400, f"empty filter operator object for {field}")

    clauses: list[str] = []
    for op, value in spec.items():
        if op == "$eq":
            clauses.append(_scalar_sql(field, value, params))
        elif op == "$ne":
            inner = _scalar_sql(field, value, params)
            clauses.append(f"NOT COALESCE({inner}, FALSE)")
        elif op in ("$gt", "$gte", "$lt", "$lte"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ApiError(400, f"{op} needs a number for {field}")
            sql_op = {"$gt": ">", "$gte": ">=", "$lt": "<", "$lte": "<="}[op]
            params.extend([field, field, float(value)])
            clauses.append(f"(jsonb_typeof(metadata->%s) = 'number' AND (metadata->>%s)::double precision {sql_op} %s)")
        elif op in ("$in", "$nin"):
            if not isinstance(value, list):
                raise ApiError(400, f"{op} needs a list for {field}")
            if not value:
                clauses.append("FALSE" if op == "$in" else "TRUE")
                continue
            alts = [_scalar_sql(field, v, params) for v in value]
            combined = "(" + " OR ".join(alts) + ")"
            if op == "$in":
                clauses.append(combined)
            else:
                clauses.append(f"NOT COALESCE({combined}, FALSE)")
        elif op == "$exists":
            if not isinstance(value, bool):
                raise ApiError(400, f"$exists needs a boolean for {field}")
            params.extend([field, field])
            if value:
                clauses.append("(metadata ? %s AND metadata->%s <> 'null'::jsonb)")
            else:
                clauses.append("(NOT (metadata ? %s) OR metadata->%s = 'null'::jsonb)")
        else:
            raise ApiError(400, f"unsupported filter operator {op}")

    return "(" + " AND ".join(clauses) + ")"


def translate_filter_sql(flt: Any, params: list[Any]) -> str:
    if not flt:
        return "TRUE"
    if not isinstance(flt, dict):
        raise ApiError(400, "filter must be an object")

    clauses: list[str] = []
    for key, value in flt.items():
        if key == "$and":
            if not isinstance(value, list):
                raise ApiError(400, "$and must be a list")
            if not value:
                clauses.append("TRUE")
            else:
                sub = [translate_filter_sql(part, params) for part in value]
                clauses.append("(" + " AND ".join(sub) + ")")
        elif key == "$or":
            if not isinstance(value, list):
                raise ApiError(400, "$or must be a list")
            if not value:
                clauses.append("FALSE")
            else:
                sub = [translate_filter_sql(part, params) for part in value]
                clauses.append("(" + " OR ".join(sub) + ")")
        elif key.startswith("$"):
            raise ApiError(400, f"unsupported top-level operator {key}")
        else:
            clauses.append(_field_sql(key, value, params))

    return "(" + " AND ".join(clauses) + ")" if clauses else "TRUE"


class PgVectorStore:
    def __init__(self, cfg: PgVectorConfig) -> None:
        self.cfg = cfg
        self._local = threading.local()
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        self._closed = False

    def _get_conn(self) -> psycopg.Connection[Any]:
        conn: Optional[psycopg.Connection[Any]] = getattr(self._local, "conn", None)
        if conn is not None and not conn.closed:
            return conn
        conn = psycopg.connect(self.cfg.dsn, autocommit=True)
        self._local.conn = conn
        return conn

    def _reset_conn(self) -> None:
        conn: Optional[psycopg.Connection[Any]] = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _with_conn(self, fn):
        for attempt in range(2):
            try:
                conn = self._get_conn()
                return fn(conn)
            except psycopg.OperationalError:
                self._reset_conn()
                if attempt == 1:
                    raise
        raise RuntimeError("unreachable")

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return

            def _init(conn: psycopg.Connection[Any]) -> None:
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
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS omi_vectors_ns_idx ON omi_vectors (index_name, namespace)"
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS omi_vectors_uid_idx "
                        "ON omi_vectors (index_name, namespace, (metadata->>'uid'))"
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS omi_vectors_md_gin "
                        "ON omi_vectors USING gin (metadata jsonb_path_ops)"
                    )

            self._with_conn(_init)
            self._schema_ready = True

    def health(self) -> None:
        self.ensure_schema()

        def _ping(conn: psycopg.Connection[Any]) -> None:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()

        self._with_conn(_ping)

    def upsert(self, index_name: str, namespace: str, rows: list[tuple[str, list[float], dict[str, Any]]]) -> int:
        self.ensure_schema()
        if not rows:
            return 0

        def _run(conn: psycopg.Connection[Any]) -> int:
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
                        [
                            (index_name, namespace, vid, _format_vector(vals), json.dumps(md))
                            for vid, vals, md in rows
                        ],
                    )
            return len(rows)

        return self._with_conn(_run)

    def get_vector_values(self, index_name: str, namespace: str, vector_id: str) -> Optional[list[float]]:
        self.ensure_schema()

        def _run(conn: psycopg.Connection[Any]) -> Optional[list[float]]:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT embedding::text FROM omi_vectors "
                    "WHERE index_name = %s AND namespace = %s AND vector_id = %s",
                    (index_name, namespace, vector_id),
                )
                row = cur.fetchone()
                return _parse_vector(row[0]) if row else None

        return self._with_conn(_run)

    def query(
        self,
        index_name: str,
        namespace: str,
        vector: list[float],
        top_k: int,
        flt: Any,
        *,
        include_values: bool,
        include_metadata: bool,
    ) -> list[dict[str, Any]]:
        self.ensure_schema()
        vec_str = _format_vector(vector)
        params: list[Any] = [vec_str, index_name, namespace]
        where_filter = translate_filter_sql(flt, params)
        params.extend([vec_str, top_k])

        val_col = "embedding::text" if include_values else "NULL"
        md_col = "metadata" if include_metadata else "NULL"
        sql = (
            f"SELECT vector_id, (1.0 - (embedding <=> %s::vector)) AS score, {val_col}, {md_col} "
            f"FROM omi_vectors "
            f"WHERE index_name = %s AND namespace = %s AND ({where_filter}) "
            f"ORDER BY (embedding <=> %s::vector) ASC, vector_id ASC "
            f"LIMIT %s"
        )

        def _run(conn: psycopg.Connection[Any]) -> list[dict[str, Any]]:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                out: list[dict[str, Any]] = []
                for vid, score, raw_vec, md in cur.fetchall():
                    s = float(score) if score is not None and math.isfinite(float(score)) else 0.0
                    rec: dict[str, Any] = {
                        "id": vid,
                        "score": s,
                        "values": _parse_vector(raw_vec) if include_values else [],
                    }
                    if include_metadata:
                        rec["metadata"] = md if isinstance(md, dict) else {}
                    out.append(rec)
                return out

        return self._with_conn(_run)

    def fetch(self, index_name: str, namespace: str, ids: list[str]) -> dict[str, dict[str, Any]]:
        self.ensure_schema()
        if not ids:
            return {}

        def _run(conn: psycopg.Connection[Any]) -> dict[str, dict[str, Any]]:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT vector_id, embedding::text, metadata FROM omi_vectors "
                    "WHERE index_name = %s AND namespace = %s AND vector_id = ANY(%s)",
                    (index_name, namespace, ids),
                )
                out: dict[str, dict[str, Any]] = {}
                for vid, raw_vec, md in cur.fetchall():
                    out[vid] = {
                        "id": vid,
                        "values": _parse_vector(raw_vec),
                        "metadata": md if isinstance(md, dict) else {},
                    }
                return out

        return self._with_conn(_run)

    def update(
        self,
        index_name: str,
        namespace: str,
        vector_id: str,
        *,
        values: Optional[list[float]],
        set_metadata: Optional[dict[str, Any]],
    ) -> None:
        self.ensure_schema()
        if values is None and not set_metadata:
            return

        def _run(conn: psycopg.Connection[Any]) -> None:
            sets: list[str] = ["updated_at = now()"]
            params: list[Any] = []
            if values is not None:
                sets.append("embedding = %s::vector")
                params.append(_format_vector(values))
            if set_metadata:
                sets.append("metadata = metadata || %s::jsonb")
                params.append(json.dumps(set_metadata))
            params.extend([index_name, namespace, vector_id])
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE omi_vectors SET {', '.join(sets)} "
                    f"WHERE index_name = %s AND namespace = %s AND vector_id = %s",
                    params,
                )

        self._with_conn(_run)

    def delete(
        self,
        index_name: str,
        namespace: str,
        *,
        ids: Optional[list[str]] = None,
        delete_all: bool = False,
        flt: Any = None,
    ) -> None:
        self.ensure_schema()

        def _run(conn: psycopg.Connection[Any]) -> None:
            with conn.cursor() as cur:
                if ids:
                    cur.execute(
                        "DELETE FROM omi_vectors WHERE index_name = %s AND namespace = %s AND vector_id = ANY(%s)",
                        (index_name, namespace, ids),
                    )
                elif delete_all:
                    cur.execute(
                        "DELETE FROM omi_vectors WHERE index_name = %s AND namespace = %s",
                        (index_name, namespace),
                    )
                elif flt:
                    params: list[Any] = [index_name, namespace]
                    where_filter = translate_filter_sql(flt, params)
                    cur.execute(
                        f"DELETE FROM omi_vectors WHERE index_name = %s AND namespace = %s AND ({where_filter})",
                        params,
                    )
                else:
                    raise ApiError(400, "delete needs ids, deleteAll or filter")

        self._with_conn(_run)

    def list_ids(
        self,
        index_name: str,
        namespace: str,
        *,
        prefix: str = "",
        limit: int = 100,
        pagination_token: str = "",
    ) -> tuple[list[str], Optional[str]]:
        self.ensure_schema()

        def _run(conn: psycopg.Connection[Any]) -> tuple[list[str], Optional[str]]:
            params: list[Any] = [index_name, namespace]
            where = ["index_name = %s", "namespace = %s"]
            if prefix:
                where.append("left(vector_id, %s) = %s")
                params.extend([len(prefix), prefix])
            if pagination_token:
                where.append("vector_id > %s")
                params.append(pagination_token)
            params.append(limit + 1)
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT vector_id FROM omi_vectors WHERE {' AND '.join(where)} "
                    f"ORDER BY vector_id ASC LIMIT %s",
                    params,
                )
                rows = [r[0] for r in cur.fetchall()]
            has_more = len(rows) > limit
            page = rows[:limit]
            return page, (page[-1] if has_more and page else None)

        return self._with_conn(_run)

    def describe_stats(self, index_name: str, flt: Any = None) -> tuple[dict[str, dict[str, int]], int]:
        self.ensure_schema()

        def _run(conn: psycopg.Connection[Any]) -> tuple[dict[str, dict[str, int]], int]:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT namespace, COUNT(*) FROM omi_vectors WHERE index_name = %s GROUP BY namespace",
                    (index_name,),
                )
                namespaces: dict[str, dict[str, int]] = {}
                total = 0
                for ns, cnt in cur.fetchall():
                    n = int(cnt)
                    if n > 0:
                        namespaces[ns] = {"vectorCount": n}
                        total += n
                if flt:
                    params: list[Any] = [index_name]
                    where_filter = translate_filter_sql(flt, params)
                    cur.execute(
                        f"SELECT COUNT(*) FROM omi_vectors WHERE index_name = %s AND ({where_filter})",
                        params,
                    )
                    row = cur.fetchone()
                    total = int(row[0]) if row else 0
                return namespaces, total

        return self._with_conn(_run)


class _PineconeHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], store: PgVectorStore, cfg: PgVectorConfig) -> None:
        self.store = store
        self.cfg = cfg
        self.lsn = LsnClock()
        super().__init__(server_address, _PineconeHandler)


class _PineconeHandler(BaseHTTPRequestHandler):
    server: _PineconeHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:
        log.debug(format, *args)

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_object(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ApiError(400, f"invalid JSON body: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ApiError(400, "request body must be a JSON object")
        return parsed

    def _public_host(self) -> str:
        if self.server.cfg.public_url:
            return self.server.cfg.public_url
        host_hdr = self.headers.get("Host")
        if host_hdr:
            return f"http://{host_hdr}"
        return f"http://127.0.0.1:{self.server.cfg.port}"

    def _index_model(self, name: str) -> dict[str, Any]:
        self.server.store.ensure_schema()
        return {
            "name": name,
            "metric": "cosine",
            "host": self._public_host(),
            "dimension": self.server.cfg.embed_dims,
            "vector_type": "dense",
            "deletion_protection": "disabled",
            "spec": {"serverless": {"cloud": "aws", "region": "local"}},
            "status": {"ready": True, "state": "Ready"},
            "tags": {},
        }

    def _handle_request(self, method: str) -> None:
        started = time.monotonic()
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        cfg = self.server.cfg
        store = self.server.store
        lsn = self.server.lsn

        try:
            if method == "GET" and path == "/health":
                try:
                    store.health()
                except Exception as exc:
                    self._send_json(
                        503,
                        {"ok": False, "backend": "pgvector", "error": f"{type(exc).__name__}: {exc}"},
                    )
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "backend": "pgvector",
                        "dimension": cfg.embed_dims,
                        "index": cfg.index_name,
                    },
                )
                return

            if method == "GET" and path == "/indexes":
                self._send_json(200, {"indexes": [self._index_model(cfg.index_name)]})
                return

            if method == "GET" and path.startswith("/indexes/"):
                idx_name = urllib.parse.unquote(path[len("/indexes/") :])
                self._send_json(200, self._index_model(idx_name or cfg.index_name))
                return

            if method == "POST" and path == "/vectors/upsert":
                body = self._read_json_object()
                ns = body.get("namespace") or ""
                vectors = body.get("vectors") or []
                rows: list[tuple[str, list[float], dict[str, Any]]] = []
                for item in vectors:
                    if not isinstance(item, dict) or not item.get("id"):
                        raise ApiError(400, "each vector requires an id")
                    vals = _validate_vector_dim(item.get("values") or [], cfg.embed_dims)
                    md = item.get("metadata") or {}
                    if not isinstance(md, dict):
                        raise ApiError(400, "metadata must be an object")
                    rows.append((str(item["id"]), vals, md))
                count = store.upsert(cfg.index_name, ns, rows)
                self._send_json(
                    200,
                    {"upsertedCount": count},
                    extra_headers={"x-pinecone-request-lsn": str(lsn.next())},
                )
                return

            if method == "POST" and path == "/query":
                body = self._read_json_object()
                ns = body.get("namespace") or ""
                top_k = int(body.get("topK") or 10)
                if top_k <= 0:
                    raise ApiError(400, "topK must be positive")
                vector = body.get("vector")
                if not vector and body.get("id"):
                    vector = store.get_vector_values(cfg.index_name, ns, str(body["id"]))
                    if vector is None:
                        self._send_json(
                            200,
                            {"matches": [], "namespace": ns, "usage": {"readUnits": 1}},
                            extra_headers={"x-pinecone-max-indexed-lsn": str(lsn.current())},
                        )
                        return
                if not vector:
                    raise ApiError(400, "query needs vector or id")
                vector = _validate_vector_dim(vector, cfg.embed_dims)
                include_values = bool(body.get("includeValues"))
                include_metadata = bool(body.get("includeMetadata"))
                matches = store.query(
                    cfg.index_name,
                    ns,
                    vector,
                    top_k,
                    body.get("filter"),
                    include_values=include_values,
                    include_metadata=include_metadata,
                )
                self._send_json(
                    200,
                    {
                        "matches": matches,
                        "namespace": ns,
                        "usage": {"readUnits": max(1, len(matches) // 10)},
                    },
                    extra_headers={"x-pinecone-max-indexed-lsn": str(lsn.current())},
                )
                return

            if method == "GET" and path == "/vectors/fetch":
                ns = (qs.get("namespace") or [""])[0]
                ids = [i for i in qs.get("ids", []) if i]
                vectors = store.fetch(cfg.index_name, ns, ids)
                self._send_json(200, {"vectors": vectors, "namespace": ns, "usage": {"readUnits": 1}})
                return

            if method == "POST" and path == "/vectors/update":
                body = self._read_json_object()
                ns = body.get("namespace") or ""
                vid = body.get("id")
                if not vid:
                    raise ApiError(400, "update needs id")
                vals = None
                if body.get("values") is not None:
                    vals = _validate_vector_dim(body["values"], cfg.embed_dims)
                set_md = body.get("setMetadata")
                if set_md is not None and not isinstance(set_md, dict):
                    raise ApiError(400, "setMetadata must be an object")
                store.update(cfg.index_name, ns, str(vid), values=vals, set_metadata=set_md)
                self._send_json(200, {}, extra_headers={"x-pinecone-request-lsn": str(lsn.next())})
                return

            if method == "POST" and path == "/vectors/delete":
                body = self._read_json_object()
                ns = body.get("namespace") or ""
                store.delete(
                    cfg.index_name,
                    ns,
                    ids=body.get("ids"),
                    delete_all=bool(body.get("deleteAll")),
                    flt=body.get("filter"),
                )
                self._send_json(200, {}, extra_headers={"x-pinecone-request-lsn": str(lsn.next())})
                return

            if method == "GET" and path == "/vectors/list":
                ns = (qs.get("namespace") or [""])[0]
                prefix = (qs.get("prefix") or [""])[0]
                pagination_token = (qs.get("paginationToken") or [""])[0]
                try:
                    limit = int((qs.get("limit") or ["100"])[0])
                except ValueError as exc:
                    raise ApiError(400, "invalid limit") from exc
                if limit < 1 or limit > 10000:
                    raise ApiError(400, "limit must be between 1 and 10000")
                page, next_tok = store.list_ids(
                    cfg.index_name,
                    ns,
                    prefix=prefix,
                    limit=limit,
                    pagination_token=pagination_token,
                )
                out: dict[str, Any] = {
                    "vectors": [{"id": i} for i in page],
                    "namespace": ns,
                    "usage": {"readUnits": 1},
                }
                if next_tok is not None:
                    out["pagination"] = {"next": next_tok}
                self._send_json(200, out)
                return

            if method in ("GET", "POST") and path == "/describe_index_stats":
                body = self._read_json_object() if method == "POST" else {}
                namespaces, total = store.describe_stats(cfg.index_name, flt=body.get("filter"))
                self._send_json(
                    200,
                    {
                        "namespaces": namespaces,
                        "dimension": cfg.embed_dims,
                        "indexFullness": 0.0,
                        "totalVectorCount": total,
                        "metric": "cosine",
                        "vectorType": "dense",
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"code": 5, "message": f"not found: {path}"})
        except ApiError as exc:
            code = 3 if exc.status == 400 else 5
            self._send_json(exc.status, {"code": code, "message": exc.message})
        except Exception as exc:
            log.exception("pgvector_pinecone error on %s %s", method, path)
            self._send_json(500, {"code": 13, "message": str(exc)})
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000
            log.debug("%s %s %.1fms", method, path, elapsed_ms)

    def do_GET(self) -> None:
        self._handle_request("GET")

    def do_POST(self) -> None:
        self._handle_request("POST")


def create_server(cfg: Optional[PgVectorConfig] = None) -> _PineconeHTTPServer:
    config = cfg or PgVectorConfig.from_env()
    store = PgVectorStore(config)
    store.ensure_schema()
    return _PineconeHTTPServer((config.host, config.port), store, config)
