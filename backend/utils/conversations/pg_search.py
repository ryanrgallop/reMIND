"""Postgres full-text + trigram drop-in replacement for the Typesense client.

Implements the Typesense Python SDK surface used by `utils.conversations.search`,
`utils.conversations.typesense_index`, `utils.memory.atom_keyword_index`, and
`typesense_bootstrap`, backed by `omi_search_collections` and `omi_search_documents`
in the existing PostgreSQL 16 database.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

import psycopg

logger = logging.getLogger(__name__)

_SAFE_FIELD_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


def _object_not_found(message: str) -> Exception:
    try:
        from typesense.exceptions import ObjectNotFound

        return ObjectNotFound(message)
    except ImportError:
        class ObjectNotFound(Exception):
            pass

        return ObjectNotFound(message)


def _default_pg_dsn() -> str:
    dsn = os.getenv("PG_SEARCH_DSN") or os.getenv("PGVECTOR_DSN") or os.getenv("KORD_PG_DSN") or ""
    if dsn:
        return dsn
    pg_user = os.getenv("POSTGRES_USER", "omi")
    pg_pass = os.getenv("POSTGRES_PASSWORD", "")
    pg_host = os.getenv("POSTGRES_HOST", "postgres")
    pg_port = os.getenv("POSTGRES_PORT", "5432")
    pg_db = os.getenv("POSTGRES_DB", "omi")
    return f"postgres://{pg_user}:{pg_pass}@{pg_host}:{pg_port}/{pg_db}?sslmode=disable"


def _flatten_strings(obj: Any, out: List[str]) -> None:
    if isinstance(obj, str):
        s = obj.strip()
        if s:
            out.append(s)
    elif isinstance(obj, dict):
        for v in obj.values():
            _flatten_strings(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _flatten_strings(item, out)


def _extract_search_text(doc: Dict[str, Any]) -> str:
    parts: List[str] = []
    for k, v in doc.items():
        if k in ("id", "userId", "created_at", "started_at", "finished_at", "geolocation"):
            continue
        _flatten_strings(v, parts)
    return " ".join(parts)


def _split_filter_clauses(expr: str) -> List[str]:
    clauses: List[str] = []
    buf: List[str] = []
    in_tick = False
    bracket_depth = 0
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if in_tick:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                buf.append(expr[i])
            elif ch == "`":
                in_tick = False
            i += 1
            continue
        if ch == "`":
            in_tick = True
            buf.append(ch)
            i += 1
            continue
        if ch == "[":
            bracket_depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
            buf.append(ch)
            i += 1
            continue
        if bracket_depth == 0 and ch == "&" and i + 1 < n and expr[i + 1] == "&":
            part = "".join(buf).strip()
            if part:
                clauses.append(part)
            buf = []
            i += 2
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        clauses.append(tail)
    return clauses


def _unescape_literal(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        inner = s[1:-1]
        out: List[str] = []
        i = 0
        while i < len(inner):
            if inner[i] == "\\" and i + 1 < len(inner):
                out.append(inner[i + 1])
                i += 2
            else:
                out.append(inner[i])
                i += 1
        return "".join(out)
    return s


def _split_list_values(raw: str) -> List[str]:
    inner = raw.strip()
    if inner.startswith("[") and inner.endswith("]"):
        inner = inner[1:-1]
    items: List[str] = []
    buf: List[str] = []
    in_tick = False
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if in_tick:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                buf.append(inner[i])
            elif ch == "`":
                in_tick = False
            i += 1
            continue
        if ch == "`":
            in_tick = True
            buf.append(ch)
            i += 1
            continue
        if ch == ",":
            tok = "".join(buf).strip()
            if tok:
                items.append(_unescape_literal(tok))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        items.append(_unescape_literal(tail))
    return items


def _json_path_text_expr(field: str, params: List[Any]) -> str:
    if not _SAFE_FIELD_RE.fullmatch(field):
        raise ValueError(f"Unsupported filter field: {field!r}")
    parts = field.split(".")
    params.append(parts)
    return "(doc #>> %s::text[])"


def _json_path_obj_expr(field: str, params: List[Any]) -> str:
    if not _SAFE_FIELD_RE.fullmatch(field):
        raise ValueError(f"Unsupported filter field: {field!r}")
    parts = field.split(".")
    params.append(parts)
    return "(doc #> %s::text[])"


def _parse_scalar_value(raw: str) -> Any:
    s = raw.strip()
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        return _unescape_literal(s)
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        return s


def translate_filter_by(filter_by: str, params: List[Any]) -> str:
    expr = (filter_by or "").strip()
    if not expr:
        return "TRUE"
    sql_parts: List[str] = []
    for clause in _split_filter_clauses(expr):
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*(:!=|:=|:>=|:<=|:>|:<)\s*(.+)$", clause)
        if not m:
            raise ValueError(f"Unsupported filter_by clause: {clause!r}")
        field, op, raw_val = m.group(1), m.group(2), m.group(3).strip()

        if field == "userId" and op == ":=" and not raw_val.startswith("["):
            params.append(_unescape_literal(raw_val))
            sql_parts.append("user_id = %s")
            continue
        if field == "id" and op == ":=" and not raw_val.startswith("["):
            params.append(_unescape_literal(raw_val))
            sql_parts.append("doc_id = %s")
            continue
        if field == "id" and op == ":=" and raw_val.startswith("["):
            vals = _split_list_values(raw_val)
            if not vals:
                sql_parts.append("FALSE")
            else:
                params.append(vals)
                sql_parts.append("doc_id = ANY(%s)")
            continue
        if field == "created_at" and op in (":>=", ":<=", ":>", ":<", ":="):
            num = int(float(_unescape_literal(raw_val)))
            sql_op = {":>=": ">=", ":<=": "<=", ":>": ">", ":<": "<", ":=": "="}[op]
            params.append(num)
            sql_parts.append(f"created_at {sql_op} %s")
            continue

        if op in (":>=", ":<=", ":>", ":<"):
            num = float(_unescape_literal(raw_val))
            sql_op = {":>=": ">=", ":<=": "<=", ":>": ">", ":<": "<"}[op]
            obj_expr = _json_path_obj_expr(field, params)
            txt_expr = _json_path_text_expr(field, params)
            params.append(num)
            sql_parts.append(f"(jsonb_typeof({obj_expr}) = 'number' AND ({txt_expr})::double precision {sql_op} %s)")
            continue

        if raw_val.startswith("[") and raw_val.endswith("]"):
            vals = [_parse_scalar_value(v) for v in _split_list_values(raw_val)]
            if not vals:
                sql_parts.append("FALSE" if op == ":=" else "TRUE")
                continue
            alts: List[str] = []
            for v in vals:
                txt_expr = _json_path_text_expr(field, params)
                if isinstance(v, bool):
                    params.append("true" if v else "false")
                    alts.append(f"({txt_expr} = %s)")
                else:
                    params.append(str(v))
                    alts.append(f"({txt_expr} = %s)")
            combined = "(" + " OR ".join(alts) + ")"
            sql_parts.append(combined if op == ":=" else f"NOT COALESCE({combined}, FALSE)")
            continue

        val = _parse_scalar_value(raw_val)
        if isinstance(val, bool):
            txt_expr = _json_path_text_expr(field, params)
            params.append("true" if val else "false")
            cond = f"({txt_expr} = %s)"
        elif isinstance(val, (int, float)):
            obj_expr = _json_path_obj_expr(field, params)
            txt_expr = _json_path_text_expr(field, params)
            params.append(float(val))
            cond = f"(jsonb_typeof({obj_expr}) = 'number' AND ({txt_expr})::double precision = %s)"
        else:
            txt_expr = _json_path_text_expr(field, params)
            params.append(str(val))
            cond = f"({txt_expr} = %s)"

        if op == ":=":
            sql_parts.append(cond)
        else:
            sql_parts.append(f"NOT COALESCE({cond}, FALSE)")

    return "(" + " AND ".join(sql_parts) + ")" if sql_parts else "TRUE"


def _field_concat_sql(query_by: str, params: List[Any]) -> str:
    fields = [f.strip() for f in (query_by or "").split(",") if f.strip()]
    if not fields:
        return "search_text"
    exprs: List[str] = []
    for f in fields:
        txt = _json_path_text_expr(f, params)
        exprs.append(f"COALESCE({txt}, '')")
    return "concat_ws(' ', " + ", ".join(exprs) + ")"


class _PgSearchStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._local = threading.local()
        self._schema_lock = threading.Lock()
        self._schema_ready = False

    def _get_conn(self) -> psycopg.Connection[Any]:
        conn: Optional[psycopg.Connection[Any]] = getattr(self._local, "conn", None)
        if conn is not None and not conn.closed:
            return conn
        conn = psycopg.connect(self.dsn, autocommit=True)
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
                return fn(self._get_conn())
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
                    cur.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS omi_search_collections (
                            name TEXT PRIMARY KEY,
                            schema JSONB NOT NULL DEFAULT '{}'::jsonb,
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                        )
                        """
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS omi_search_documents (
                            collection TEXT NOT NULL,
                            doc_id TEXT NOT NULL,
                            user_id TEXT NOT NULL DEFAULT '',
                            created_at BIGINT NOT NULL DEFAULT 0,
                            doc JSONB NOT NULL,
                            search_text TEXT NOT NULL DEFAULT '',
                            search_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', search_text)) STORED,
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                            PRIMARY KEY (collection, doc_id)
                        )
                        """
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS omi_search_docs_col_uid_idx "
                        "ON omi_search_documents (collection, user_id, created_at DESC)"
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS omi_search_docs_tsv_gin "
                        "ON omi_search_documents USING gin (search_tsv)"
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS omi_search_docs_trgm_gin "
                        "ON omi_search_documents USING gin (search_text gin_trgm_ops)"
                    )

            self._with_conn(_init)
            self._schema_ready = True

    def create_collection(self, schema: Dict[str, Any]) -> Dict[str, Any]:
        self.ensure_schema()
        name = str(schema["name"])

        def _run(conn: psycopg.Connection[Any]) -> Dict[str, Any]:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO omi_search_collections (name, schema, updated_at)
                    VALUES (%s, %s::jsonb, now())
                    ON CONFLICT (name) DO UPDATE SET schema = EXCLUDED.schema, updated_at = now()
                    """,
                    (name, json.dumps(schema)),
                )
            return dict(schema)

        return self._with_conn(_run)

    def retrieve_collection(self, name: str) -> Dict[str, Any]:
        self.ensure_schema()

        def _run(conn: psycopg.Connection[Any]) -> Dict[str, Any]:
            with conn.cursor() as cur:
                cur.execute("SELECT schema FROM omi_search_collections WHERE name = %s", (name,))
                row = cur.fetchone()
                if row is None:
                    raise _object_not_found(f"Collection {name!r} not found")
                return dict(row[0]) if isinstance(row[0], dict) else {"name": name, "fields": []}

        return self._with_conn(_run)

    def update_collection(self, name: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        schema = self.retrieve_collection(name)
        existing = list(schema.get("fields") or [])
        by_name = {f.get("name"): f for f in existing if isinstance(f, dict) and f.get("name")}
        for field in patch.get("fields") or []:
            if isinstance(field, dict) and field.get("name"):
                by_name[field["name"]] = dict(field)
        schema["fields"] = list(by_name.values())
        return self.create_collection(schema)

    def upsert_document(self, collection: str, doc: Dict[str, Any]) -> Dict[str, Any]:
        self.ensure_schema()
        doc_id = str(doc["id"])
        user_id = str(doc.get("userId") or "")
        raw_ts = doc.get("created_at")
        try:
            created_at = int(raw_ts) if raw_ts is not None else 0
        except (TypeError, ValueError):
            created_at = 0
        search_text = _extract_search_text(doc)

        def _run(conn: psycopg.Connection[Any]) -> Dict[str, Any]:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO omi_search_documents (collection, doc_id, user_id, created_at, doc, search_text, updated_at)
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s, now())
                    ON CONFLICT (collection, doc_id)
                    DO UPDATE SET
                        user_id = EXCLUDED.user_id,
                        created_at = EXCLUDED.created_at,
                        doc = EXCLUDED.doc,
                        search_text = EXCLUDED.search_text,
                        updated_at = now()
                    """,
                    (collection, doc_id, user_id, created_at, json.dumps(doc), search_text),
                )
            return dict(doc)

        return self._with_conn(_run)

    def retrieve_document(self, collection: str, doc_id: str) -> Dict[str, Any]:
        self.ensure_schema()

        def _run(conn: psycopg.Connection[Any]) -> Dict[str, Any]:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT doc FROM omi_search_documents WHERE collection = %s AND doc_id = %s",
                    (collection, doc_id),
                )
                row = cur.fetchone()
                if row is None:
                    raise _object_not_found(f"Document {doc_id!r} not found in {collection!r}")
                return dict(row[0])

        return self._with_conn(_run)

    def delete_document(self, collection: str, doc_id: str) -> Dict[str, Any]:
        self.ensure_schema()

        def _run(conn: psycopg.Connection[Any]) -> Dict[str, Any]:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM omi_search_documents WHERE collection = %s AND doc_id = %s RETURNING doc",
                    (collection, doc_id),
                )
                row = cur.fetchone()
                if row is None:
                    raise _object_not_found(f"Document {doc_id!r} not found in {collection!r}")
                return dict(row[0])

        return self._with_conn(_run)

    def delete_by_filter(self, collection: str, filter_by: str) -> Dict[str, int]:
        self.ensure_schema()
        params: List[Any] = [collection]
        where_sql = translate_filter_by(filter_by, params)

        def _run(conn: psycopg.Connection[Any]) -> Dict[str, int]:
            with conn.cursor() as cur:
                cur.execute(
                    f"DELETE FROM omi_search_documents WHERE collection = %s AND ({where_sql})",
                    params,
                )
                return {"num_deleted": int(cur.rowcount or 0)}

        return self._with_conn(_run)

    def search(self, collection: str, search_parameters: Dict[str, Any]) -> Dict[str, Any]:
        self.ensure_schema()
        q = str(search_parameters.get("q") or "").strip()
        query_by = str(search_parameters.get("query_by") or "")
        filter_by = str(search_parameters.get("filter_by") or "")
        sort_by = str(search_parameters.get("sort_by") or "created_at:desc")
        page = max(1, int(search_parameters.get("page") or 1))
        per_page = max(1, min(int(search_parameters.get("per_page") or 10), 250))
        offset = (page - 1) * per_page

        params: List[Any] = [collection]
        where_clauses: List[str] = ["collection = %s"]
        if filter_by:
            where_clauses.append(translate_filter_by(filter_by, params))

        if q and q != "*":
            target_sql = _field_concat_sql(query_by, params)
            match_alts: List[str] = []

            # 1. Full-text stemmed match
            params.append(q)
            match_alts.append(f"(to_tsvector('english', {target_sql}) @@ websearch_to_tsquery('english', %s))")

            # 2. Case-insensitive prefix/substring token match (handles proper nouns, numbers, partial words)
            tokens = _TOKEN_RE.findall(q)
            if tokens:
                tok_and: List[str] = []
                for tok in tokens[:8]:
                    tok_target = _field_concat_sql(query_by, params)
                    params.append(f"%{tok}%")
                    tok_and.append(f"({tok_target} ILIKE %s)")
                match_alts.append("(" + " AND ".join(tok_and) + ")")

            # 3. Trigram typo tolerance for non-trivial queries
            if len(q) >= 4:
                params.append(q)
                trgm_target = _field_concat_sql(query_by, params)
                match_alts.append(f"(word_similarity(%s, {trgm_target}) >= 0.35)")

            where_clauses.append("(" + " OR ".join(match_alts) + ")")

        where_sql = " AND ".join(where_clauses)

        order_parts: List[str] = []
        for token in sort_by.split(","):
            token = token.strip()
            if not token:
                continue
            if ":" in token:
                sfield, sdir = token.split(":", 1)
            else:
                sfield, sdir = token, "desc"
            direction = "ASC" if sdir.strip().lower() == "asc" else "DESC"
            if sfield.strip() == "created_at":
                order_parts.append(f"created_at {direction}")
        order_parts.append("doc_id ASC")
        order_sql = ", ".join(order_parts)

        def _run(conn: psycopg.Connection[Any]) -> Dict[str, Any]:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM omi_search_documents WHERE {where_sql}", params)
                found = int(cur.fetchone()[0])
                cur.execute(
                    f"SELECT doc FROM omi_search_documents WHERE {where_sql} "
                    f"ORDER BY {order_sql} LIMIT %s OFFSET %s",
                    [*params, per_page, offset],
                )
                hits = [{"document": dict(row[0])} for row in cur.fetchall()]
            return {"found": found, "hits": hits, "page": page}

        return self._with_conn(_run)


class _PgDocumentHandle:
    def __init__(self, store: _PgSearchStore, collection: str, doc_id: str) -> None:
        self._store = store
        self._collection = collection
        self._doc_id = doc_id

    def retrieve(self) -> Dict[str, Any]:
        return self._store.retrieve_document(self._collection, self._doc_id)

    def delete(self) -> Dict[str, Any]:
        return self._store.delete_document(self._collection, self._doc_id)


class _PgDocumentsHandle:
    def __init__(self, store: _PgSearchStore, collection: str) -> None:
        self._store = store
        self._collection = collection

    def __getitem__(self, doc_id: str) -> _PgDocumentHandle:
        return _PgDocumentHandle(self._store, self._collection, str(doc_id))

    def upsert(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        return self._store.upsert_document(self._collection, doc)

    def create(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        return self._store.upsert_document(self._collection, doc)

    def delete(self, params: Dict[str, Any]) -> Dict[str, int]:
        return self._store.delete_by_filter(self._collection, str(params.get("filter_by") or ""))

    def search(self, search_parameters: Dict[str, Any]) -> Dict[str, Any]:
        return self._store.search(self._collection, search_parameters)

    def import_(self, docs: List[Dict[str, Any]], params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for doc in docs:
            self._store.upsert_document(self._collection, doc)
            results.append({"success": True})
        return results


class _PgCollectionHandle:
    def __init__(self, store: _PgSearchStore, name: str) -> None:
        self._store = store
        self._name = name
        self.documents = _PgDocumentsHandle(store, name)

    def retrieve(self) -> Dict[str, Any]:
        return self._store.retrieve_collection(self._name)

    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        return self._store.update_collection(self._name, patch)


class _PgCollectionsHandle:
    def __init__(self, store: _PgSearchStore) -> None:
        self._store = store

    def __getitem__(self, name: str) -> _PgCollectionHandle:
        return _PgCollectionHandle(self._store, str(name))

    def create(self, schema: Dict[str, Any]) -> Dict[str, Any]:
        return self._store.create_collection(schema)


class PgSearchClient:
    def __init__(self, dsn: Optional[str] = None) -> None:
        self._store = _PgSearchStore(dsn or _default_pg_dsn())
        self.collections = _PgCollectionsHandle(self._store)
