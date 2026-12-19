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

import firebase_admin  # noqa: E402
from utils import selfhost_auth  # noqa: E402
import desktop_backend  # noqa: E402

_orig_initialize_firebase_admin = desktop_backend._initialize_firebase_admin


def _initialize_firebase_admin_selfhost() -> None:
    if selfhost_auth.is_enabled():
        selfhost_auth.validate_startup_config()
        project_id = (
            os.environ.get("FIREBASE_AUTH_PROJECT_ID")
            or os.environ.get("FIREBASE_PROJECT_ID")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or "omi-selfhost"
        )
        firebase_admin.initialize_app(
            selfhost_auth.make_anonymous_firebase_credential(),
            options={"projectId": project_id},
        )
        selfhost_auth.install_firebase_auth_bridge()
        return
    _orig_initialize_firebase_admin()


desktop_backend._initialize_firebase_admin = _initialize_firebase_admin_selfhost

app = desktop_backend.app
