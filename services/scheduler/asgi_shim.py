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

from main import app  # noqa: E402,F401

if os.getenv("OMI_EMBED_PUSHER", "true").strip().lower() not in {"0", "false", "no", "off"}:
    from routers import pusher as _pusher_router  # noqa: E402

    app.include_router(_pusher_router.router)

if os.getenv("OMI_EMBED_SCHEDULER", "true").strip().lower() not in {"0", "false", "no", "off"}:
    import asyncio  # noqa: E402
    import scheduler as _embedded_scheduler  # noqa: E402

    @app.on_event("startup")  # type: ignore[reportDeprecated]
    async def _start_embedded_scheduler() -> None:
        await asyncio.to_thread(_embedded_scheduler.start_embedded_scheduler)

    @app.on_event("shutdown")  # type: ignore[reportDeprecated]
    async def _stop_embedded_scheduler() -> None:
        await asyncio.to_thread(_embedded_scheduler.stop_embedded_scheduler)
