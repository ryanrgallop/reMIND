from __future__ import annotations

import hashlib
import hmac
import os


def _derive_secret_if_missing(env_name: str, purpose: bytes) -> None:
    if os.environ.get(env_name, "").strip():
        return
    jwt_secret = os.environ.get("OMI_AUTH_JWT_SECRET", "").strip()
    if jwt_secret:
        os.environ[env_name] = hmac.new(
            jwt_secret.encode("utf-8"),
            purpose,
            hashlib.sha256,
        ).hexdigest()


_derive_secret_if_missing("MEMORY_V3_CURSOR_SECRET", b"omi-selfhost-memory-cursor-v1")
_derive_secret_if_missing("METRICS_SECRET", b"omi-selfhost-metrics-v1")

import local_task_auth  # noqa: E402

local_task_auth.install()

import local_cloud_tasks  # noqa: E402

local_cloud_tasks.install()

import daily_summary_defaults  # noqa: E402

daily_summary_defaults.install_backend_defaults()

import selfhost_dream  # noqa: E402

selfhost_dream.install_backend_hooks()

_llm_shim_server = None
if os.getenv("OMI_EMBED_LLM_SHIM", "false").strip().lower() in {"1", "true", "on", "yes"}:
    import sys  # noqa: E402
    import threading  # noqa: E402

    _llm_shim_root = "/opt/llm_shim"
    if _llm_shim_root not in sys.path:
        sys.path.insert(0, _llm_shim_root)
    from app.config import Config as _ShimConfig  # noqa: E402
    from app.shim import create_server as _create_llm_shim_server  # noqa: E402

    _llm_shim_server = _create_llm_shim_server(_ShimConfig.from_env())
    threading.Thread(target=_llm_shim_server.serve_forever, name="embedded-llm-shim", daemon=True).start()

_pgvector_server = None
if os.getenv("OMI_EMBED_PGVECTOR", "false").strip().lower() in {"1", "true", "on", "yes"}:
    import threading  # noqa: E402
    import pgvector_pinecone as _pgvector_pinecone  # noqa: E402

    _pgvector_server = _pgvector_pinecone.create_server()
    threading.Thread(target=_pgvector_server.serve_forever, name="embedded-pgvector", daemon=True).start()

from main import app  # noqa: E402,F401

if os.getenv("OMI_EMBED_PUSHER", "true").strip().lower() not in {"0", "false", "no", "off"}:
    from routers import pusher as _pusher_router  # noqa: E402

    app.include_router(_pusher_router.router)

if _llm_shim_server is not None:

    @app.on_event("shutdown")  # type: ignore[reportDeprecated]
    async def _stop_embedded_llm_shim() -> None:
        global _llm_shim_server
        srv = _llm_shim_server
        _llm_shim_server = None
        if srv is not None:
            srv.shutdown()
            srv.server_close()

if _pgvector_server is not None:

    @app.on_event("shutdown")  # type: ignore[reportDeprecated]
    async def _stop_embedded_pgvector() -> None:
        global _pgvector_server
        srv = _pgvector_server
        _pgvector_server = None
        if srv is not None:
            srv.shutdown()
            srv.server_close()

if os.getenv("OMI_EMBED_SCHEDULER", "true").strip().lower() not in {"0", "false", "no", "off"}:
    import asyncio  # noqa: E402
    import scheduler as _embedded_scheduler  # noqa: E402

    @app.on_event("startup")  # type: ignore[reportDeprecated]
    async def _start_embedded_scheduler() -> None:
        await asyncio.to_thread(_embedded_scheduler.start_embedded_scheduler)

    @app.on_event("shutdown")  # type: ignore[reportDeprecated]
    async def _stop_embedded_scheduler() -> None:
        await asyncio.to_thread(_embedded_scheduler.stop_embedded_scheduler)
