from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import importlib
import json
import os
import sys
import types
from pathlib import Path

import pytest

SCHEDULER_DIR = Path(__file__).resolve().parents[1]
if str(SCHEDULER_DIR) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_DIR))

import daily_summary_defaults  # noqa: E402
import local_cloud_tasks  # noqa: E402
import local_task_auth  # noqa: E402
import selfhost_dream  # noqa: E402
import typesense_bootstrap  # noqa: E402


def test_local_task_auth_mint_verify_and_reject(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMI_LOCAL_TASKS_SECRET_FILE", raising=False)
    monkeypatch.delenv("OMI_LOCAL_TASKS_SECRET", raising=False)
    monkeypatch.setenv("OMI_AUTH_JWT_SECRET", "unit-test-jwt-secret-with-plenty-of-length")

    secret = local_task_auth.load_secret()
    assert secret is not None and len(secret) == 32

    token = local_task_auth.mint(
        secret,
        "http://127.0.0.1:8080/v1/conversation-finalization-jobs/run",
        "omi-finalizer@omi-selfhost.iam.gserviceaccount.com",
    )
    claims = local_task_auth.verify(
        secret,
        token,
        "http://127.0.0.1:8080/v1/conversation-finalization-jobs/run",
    )
    assert claims["email"] == "omi-finalizer@omi-selfhost.iam.gserviceaccount.com"
    assert claims["email_verified"] is True

    with pytest.raises(ValueError):
        local_task_auth.verify(secret, token, "http://127.0.0.1:8080/wrong-audience")

    with pytest.raises(ValueError):
        local_task_auth.verify(secret, token + "tampered", "http://127.0.0.1:8080/v1/conversation-finalization-jobs/run")


def test_local_cloud_tasks_rejects_non_loopback_and_unconfigured_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNC_TASKS_PROJECT", "omi-selfhost")
    monkeypatch.setenv("SYNC_TASKS_LOCATION", "us-local1")
    monkeypatch.setenv("LISTEN_FINALIZATION_TASKS_QUEUE", "conversation-finalization")

    fake_exc = types.ModuleType("google.api_core.exceptions")
    fake_exc.AlreadyExists = type("AlreadyExists", (Exception,), {})
    google_mod = types.ModuleType("google")
    api_core_mod = types.ModuleType("google.api_core")
    api_core_mod.exceptions = fake_exc
    google_mod.api_core = api_core_mod
    monkeypatch.setitem(sys.modules, "google", google_mod)
    monkeypatch.setitem(sys.modules, "google.api_core", api_core_mod)
    monkeypatch.setitem(sys.modules, "google.api_core.exceptions", fake_exc)

    tasks = local_cloud_tasks.LocalCloudTasks(b"test-secret")
    parent = tasks.queue_path("omi-selfhost", "us-local1", "conversation-finalization")
    assert parent in local_cloud_tasks.served_queues()

    bad_task = types.SimpleNamespace(
        name=tasks.task_path("omi-selfhost", "us-local1", "conversation-finalization", "job-1"),
        schedule_time=None,
        http_request=types.SimpleNamespace(
            url="http://evil.example.com/run",
            body=b"{}",
            oidc_token=types.SimpleNamespace(
                audience="http://127.0.0.1:8080/run",
                service_account_email="omi@omi-selfhost.iam.gserviceaccount.com",
            ),
        ),
    )
    with pytest.raises(RuntimeError, match="127.0.0.1"):
        tasks.create_task(parent=parent, task=bad_task)

    wrong_parent = tasks.queue_path("omi-selfhost", "us-local1", "other-queue")
    with pytest.raises(RuntimeError, match="serves only"):
        tasks.create_task(parent=wrong_parent, task=bad_task)


def test_typesense_schema_overrides(tmp_path: Path) -> None:
    schema_path = tmp_path / "conversations.schema"
    schema_path.write_text(
        json.dumps(
            {
                "name": "conversations",
                "fields": [
                    {"name": "id", "type": "string"},
                    {"name": "geolocation", "type": "object", "optional": True},
                    {"name": "structured.category", "type": "string", "optional": False},
                ],
            }
        ),
        encoding="utf-8",
    )
    loaded = typesense_bootstrap.load_conversations_schema(schema_path)
    by_name = {f["name"]: f for f in loaded["fields"]}
    assert by_name["geolocation"]["type"] == "geopoint"
    assert by_name["structured.category"]["optional"] is True
    importlib.invalidate_caches()


class _FakeSnapshot:
    def __init__(self, doc_id: str, data: dict | None) -> None:
        self.id = doc_id
        self._data = dict(data) if data is not None else None
        self.exists = data is not None

    def to_dict(self) -> dict | None:
        return dict(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, store: dict[str, dict], doc_id: str) -> None:
        self._store = store
        self.id = doc_id

    def get(self, transaction: object | None = None) -> _FakeSnapshot:
        return _FakeSnapshot(self.id, self._store.get(self.id))

    def set(self, data: dict, merge: bool = False) -> None:
        if merge and self.id in self._store:
            self._store[self.id].update(data)
        else:
            self._store[self.id] = dict(data)

    def update(self, data: dict) -> None:
        self._store[self.id].update(data)

    def create(self, data: dict) -> None:
        self._store[self.id] = dict(data)


class _FakeCollection:
    def __init__(self, store: dict[str, dict]) -> None:
        self._store = store

    def document(self, doc_id: str) -> _FakeDocRef:
        return _FakeDocRef(self._store, doc_id)

    def stream(self) -> list[_FakeSnapshot]:
        return [_FakeSnapshot(uid, data) for uid, data in self._store.items()]


class _FakeFirestore:
    def __init__(self, users: dict[str, dict]) -> None:
        self.users = users

    def collection(self, name: str) -> _FakeCollection:
        assert name == "users"
        return _FakeCollection(self.users)


def test_daily_summary_defaults_env_and_shared_state(tmp_path: Path) -> None:
    defaults_file = tmp_path / "daily-summary-defaults.json"
    env = {"OMI_DAILY_SUMMARY_DEFAULTS_FILE": str(defaults_file)}

    fallback = daily_summary_defaults.load_from_env({})
    assert fallback == daily_summary_defaults.DailySummaryDefaults(hour=21, time_zone="UTC")

    parsed = daily_summary_defaults.load_from_env(
        {"DAILY_SUMMARY_HOUR": "19", "DAILY_SUMMARY_TIMEZONE": "America/Los_Angeles"}
    )
    assert parsed == daily_summary_defaults.DailySummaryDefaults(hour=19, time_zone="America/Los_Angeles")

    invalid = daily_summary_defaults.load_from_env(
        {"DAILY_SUMMARY_HOUR": "25", "DAILY_SUMMARY_TIMEZONE": "Not/A_Zone"}
    )
    assert invalid == daily_summary_defaults.DailySummaryDefaults(hour=21, time_zone="UTC")

    daily_summary_defaults.save_shared_defaults(parsed, environ=env)
    from_shared = daily_summary_defaults.load_effective_defaults(env)
    assert from_shared == parsed

    overridden = daily_summary_defaults.load_effective_defaults(
        {**env, "DAILY_SUMMARY_HOUR": "0", "DAILY_SUMMARY_TIMEZONE": "Europe/London"}
    )
    assert overridden == daily_summary_defaults.DailySummaryDefaults(hour=0, time_zone="Europe/London")


def test_daily_summary_defaults_seed_preserves_user_preferences() -> None:
    defaults = daily_summary_defaults.DailySummaryDefaults(hour=19, time_zone="America/Los_Angeles")
    fake_db = _FakeFirestore(
        {
            "u-new": {"uid": "u-new", "email": "new@example.com"},
            "u-opted-out": {
                "uid": "u-opted-out",
                "daily_summary_enabled": False,
                "daily_summary_hour_local": 0,
                "time_zone": "Europe/London",
            },
            "u-tz-only": {
                "uid": "u-tz-only",
                "time_zone": "America/New_York",
            },
            "u-bad-tz": {
                "uid": "u-bad-tz",
                "daily_summary_enabled": True,
                "daily_summary_hour_local": 8,
                "time_zone": "Invalid/Zone",
            },
        }
    )

    seeded = daily_summary_defaults.seed_missing_daily_summary_defaults(defaults, firestore_client=fake_db)
    assert sorted(seeded) == [
        "u-bad-tz:time_zone",
        "u-new:daily_summary_enabled,daily_summary_hour_local,time_zone",
        "u-tz-only:daily_summary_enabled,daily_summary_hour_local",
    ]
    assert fake_db.users["u-new"]["daily_summary_enabled"] is True
    assert fake_db.users["u-new"]["daily_summary_hour_local"] == 19
    assert fake_db.users["u-new"]["time_zone"] == "America/Los_Angeles"

    assert fake_db.users["u-opted-out"]["daily_summary_enabled"] is False
    assert fake_db.users["u-opted-out"]["daily_summary_hour_local"] == 0
    assert fake_db.users["u-opted-out"]["time_zone"] == "Europe/London"

    assert fake_db.users["u-tz-only"]["time_zone"] == "America/New_York"
    assert fake_db.users["u-tz-only"]["daily_summary_hour_local"] == 19
    assert fake_db.users["u-tz-only"]["daily_summary_enabled"] is True

    assert fake_db.users["u-bad-tz"]["daily_summary_hour_local"] == 8
    assert fake_db.users["u-bad-tz"]["time_zone"] == "America/Los_Angeles"

    assert daily_summary_defaults.seed_missing_daily_summary_defaults(defaults, firestore_client=fake_db) == []


def test_install_backend_defaults_wires_notifications_and_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_db = _FakeFirestore({})

    fake_notifications = types.ModuleType("database.notifications")
    fake_notifications.DEFAULT_DAILY_SUMMARY_HOUR_LOCAL = 22
    fake_database = types.ModuleType("database")
    fake_database.notifications = fake_notifications

    fake_selfhost_auth = types.ModuleType("utils.selfhost_auth")

    def _register_user(email: str, password: str, *, firestore_client: object | None = None, **_kwargs: object) -> dict:
        uid = "u-registered"
        assert firestore_client is not None
        firestore_client.collection("users").document(uid).set({"uid": uid, "email": email}, merge=True)
        return {"uid": uid, "email": email}

    fake_selfhost_auth.register_user = _register_user
    fake_utils = types.ModuleType("utils")
    fake_utils.selfhost_auth = fake_selfhost_auth

    monkeypatch.setitem(sys.modules, "database", fake_database)
    monkeypatch.setitem(sys.modules, "database.notifications", fake_notifications)
    monkeypatch.setitem(sys.modules, "utils", fake_utils)
    monkeypatch.setitem(sys.modules, "utils.selfhost_auth", fake_selfhost_auth)

    defaults = daily_summary_defaults.DailySummaryDefaults(hour=20, time_zone="America/Chicago")
    daily_summary_defaults.install_backend_defaults(defaults)
    daily_summary_defaults.install_backend_defaults(defaults)

    assert fake_notifications.DEFAULT_DAILY_SUMMARY_HOUR_LOCAL == 20

    bundle = fake_selfhost_auth.register_user("a@example.com", "secret-pass", firestore_client=fake_db)
    assert bundle["uid"] == "u-registered"
    assert fake_db.users["u-registered"]["daily_summary_enabled"] is True
    assert fake_db.users["u-registered"]["daily_summary_hour_local"] == 20
    assert fake_db.users["u-registered"]["time_zone"] == "America/Chicago"


def test_selfhost_dream_sweep_window_and_hours() -> None:
    assert selfhost_dream.parse_sweep_hours("") == {1, 2, 3, 4}
    assert selfhost_dream.parse_sweep_hours("2-4") == {2, 3, 4}
    assert selfhost_dream.parse_sweep_hours("23-1") == {23, 0, 1}
    assert selfhost_dream.parse_sweep_hours("*") is None

    # 2026-12-19 10:15 UTC = 02:15 America/Los_Angeles (inside 1,2,3,4)
    in_window = datetime(2026, 12, 19, 10, 15, tzinfo=timezone.utc)
    out_window = datetime(2026, 12, 19, 18, 15, tzinfo=timezone.utc)
    assert selfhost_dream.in_sweep_window(now=in_window, hours_raw="1,2,3,4", tz_name="America/Los_Angeles") is True
    assert selfhost_dream.in_sweep_window(now=out_window, hours_raw="1,2,3,4", tz_name="America/Los_Angeles") is False
    assert selfhost_dream.in_sweep_window(now=out_window, hours_raw="*", tz_name="America/Los_Angeles") is True


def test_selfhost_dream_hooks_and_drain(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_config = types.ModuleType("config")
    fake_dream_cfg = types.ModuleType("config.dream_agent")
    fake_dream_cfg.allowlisted = lambda uid: uid == "explicit-uid"
    fake_dream_ctrl = types.ModuleType("config.dream_control")
    refreshed = {"count": 0}

    def _refresh() -> bool:
        refreshed["count"] += 1
        return True

    fake_dream_ctrl.refresh = _refresh
    fake_rollout = types.ModuleType("config.rollout_cohorts")
    fake_rollout.configure_rollout_runtime = lambda: None
    fake_config.dream_agent = fake_dream_cfg
    fake_config.dream_control = fake_dream_ctrl
    fake_config.rollout_cohorts = fake_rollout

    fake_utils = types.ModuleType("utils")
    fake_dream_agent = types.ModuleType("utils.dream_agent")
    drained: list[dict] = []

    async def _drain(*, sweep: dict) -> list[dict]:
        drained.append(sweep)
        return [{"status": "complete"}, {"status": "waiting"}]

    fake_dream_agent.drain = _drain
    fake_dream_telemetry = types.ModuleType("utils.dream_telemetry")
    fake_dream_telemetry.record_sweep = lambda sweep, reports: None
    fake_utils.dream_agent = fake_dream_agent
    fake_utils.dream_telemetry = fake_dream_telemetry

    monkeypatch.setitem(sys.modules, "config", fake_config)
    monkeypatch.setitem(sys.modules, "config.dream_agent", fake_dream_cfg)
    monkeypatch.setitem(sys.modules, "config.dream_control", fake_dream_ctrl)
    monkeypatch.setitem(sys.modules, "config.rollout_cohorts", fake_rollout)
    monkeypatch.setitem(sys.modules, "utils", fake_utils)
    monkeypatch.setitem(sys.modules, "utils.dream_agent", fake_dream_agent)
    monkeypatch.setitem(sys.modules, "utils.dream_telemetry", fake_dream_telemetry)

    # Disabled by default
    monkeypatch.setenv("DREAM_AGENT_ENABLED", "false")
    assert selfhost_dream.install_backend_hooks() is False
    assert asyncio.run(selfhost_dream.run_dream_sweep_once()) == {}

    # Enabled without explicit allowlist admits non-canary self-hosted users
    monkeypatch.setenv("DREAM_AGENT_ENABLED", "true")
    monkeypatch.delenv("DREAM_AGENT_UID_ALLOWLIST", raising=False)
    assert selfhost_dream.install_backend_hooks() is True
    assert fake_dream_cfg.allowlisted("any-selfhost-user") is True
    assert fake_dream_cfg.allowlisted("dream-canary-1") is False

    # Respects explicit allowlist if operator sets one
    monkeypatch.setenv("DREAM_AGENT_UID_ALLOWLIST", "explicit-uid")
    assert fake_dream_cfg.allowlisted("explicit-uid") is True
    assert fake_dream_cfg.allowlisted("other-user") is False

    # Runs inside overnight window and returns counts
    monkeypatch.delenv("DREAM_AGENT_UID_ALLOWLIST", raising=False)
    monkeypatch.setenv("DREAM_SWEEP_HOURS", "1,2,3,4")
    monkeypatch.setenv("DAILY_SUMMARY_TIMEZONE", "UTC")
    in_win = datetime(2026, 12, 19, 2, 30, tzinfo=timezone.utc)
    out_win = datetime(2026, 12, 19, 14, 30, tzinfo=timezone.utc)
    assert asyncio.run(selfhost_dream.run_dream_sweep_once(now=out_win)) == {}
    res = asyncio.run(selfhost_dream.run_dream_sweep_once(now=in_win))
    assert res == {
        "candidates": 2,
        "complete": 1,
        "failed": 0,
        "not_admitted": 0,
        "deadline": 0,
        "waiting": 1,
    }
    assert len(drained) == 1
    assert drained[0]["caller"] == "scheduler"
    assert refreshed["count"] >= 2


def test_desktop_asgi_shim_uses_selfhost_firebase_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, object]] = []

    fake_fb = types.ModuleType("firebase_admin")
    fake_fb.initialize_app = lambda cred=None, options=None: calls.append(("init", (cred, options)))

    fake_selfhost_auth = types.ModuleType("utils.selfhost_auth")
    enabled = {"value": True}
    fake_selfhost_auth.is_enabled = lambda: enabled["value"]
    fake_selfhost_auth.validate_startup_config = lambda: calls.append(("validate", None))
    fake_selfhost_auth.make_anonymous_firebase_credential = lambda: "anon-cred"
    fake_selfhost_auth.install_firebase_auth_bridge = lambda: calls.append(("bridge", None))
    fake_utils = types.ModuleType("utils")
    fake_utils.selfhost_auth = fake_selfhost_auth

    fake_desktop_backend = types.ModuleType("desktop_backend")
    fake_desktop_backend.app = object()
    fake_desktop_backend._initialize_firebase_admin = lambda: calls.append(("orig", None))

    monkeypatch.setitem(sys.modules, "firebase_admin", fake_fb)
    monkeypatch.setitem(sys.modules, "utils", fake_utils)
    monkeypatch.setitem(sys.modules, "utils.selfhost_auth", fake_selfhost_auth)
    monkeypatch.setitem(sys.modules, "desktop_backend", fake_desktop_backend)
    sys.modules.pop("desktop_asgi_shim", None)

    monkeypatch.setenv("OMI_AUTH_JWT_SECRET", "test-secret-for-desktop-shim")
    monkeypatch.delenv("MEMORY_V3_CURSOR_SECRET", raising=False)
    monkeypatch.delenv("METRICS_SECRET", raising=False)
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "demo-omi-selfhost")

    import desktop_asgi_shim

    assert desktop_asgi_shim.app is fake_desktop_backend.app
    assert os.environ["MEMORY_V3_CURSOR_SECRET"]
    assert os.environ["METRICS_SECRET"]

    fake_desktop_backend._initialize_firebase_admin()
    assert calls == [
        ("validate", None),
        ("init", ("anon-cred", {"projectId": "demo-omi-selfhost"})),
        ("bridge", None),
    ]

    calls.clear()
    enabled["value"] = False
    fake_desktop_backend._initialize_firebase_admin()
    assert calls == [("orig", None)]


class _FakeRedisPipeline:
    def __init__(self, r: "_FakeRedis") -> None:
        self._r = r
        self._ops: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        def _record(*args, **kwargs):
            self._ops.append((name, args, kwargs))
            return self
        return _record

    def execute(self) -> list[object]:
        return [getattr(self._r, name)(*args, **kwargs) for name, args, kwargs in self._ops]


class _FakeRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}

    def pipeline(self) -> _FakeRedisPipeline:
        return _FakeRedisPipeline(self)

    def hset(self, key: str, field: str, value: str) -> int:
        self.hashes.setdefault(key, {})[field] = value
        return 1

    def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    def hdel(self, key: str, field: str) -> int:
        return 1 if self.hashes.get(key, {}).pop(field, None) is not None else 0

    def hexists(self, key: str, field: str) -> bool:
        return field in self.hashes.get(key, {})

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def hlen(self, key: str) -> int:
        return len(self.hashes.get(key, {}))

    def zadd(self, key: str, mapping: dict[str, float]) -> int:
        zs = self.zsets.setdefault(key, {})
        for k, v in mapping.items():
            zs[k] = float(v)
        return len(mapping)

    def zrem(self, key: str, member: str) -> int:
        return 1 if self.zsets.get(key, {}).pop(member, None) is not None else 0

    def zscore(self, key: str, member: str) -> float | None:
        return self.zsets.get(key, {}).get(member)

    def zcard(self, key: str) -> int:
        return len(self.zsets.get(key, {}))

    def zremrangebyscore(self, key: str, min_score: object, max_score: float) -> int:
        zs = self.zsets.get(key, {})
        to_del = [k for k, v in zs.items() if v <= float(max_score)]
        for k in to_del:
            del zs[k]
        return len(to_del)

    def zrange(self, key: str, start: int, end: int, *, withscores: bool = False) -> list:
        items = sorted(self.zsets.get(key, {}).items(), key=lambda kv: (kv[1], kv[0]))
        sliced = items[start : (None if end < 0 else end + 1)]
        return sliced if withscores else [k for k, _ in sliced]

    def zrangebyscore(self, key: str, min_score: object, max_score: float, *, start: int = 0, num: int = 1) -> list[str]:
        items = sorted(
            ((k, v) for k, v in self.zsets.get(key, {}).items() if v <= float(max_score)),
            key=lambda kv: (kv[1], kv[0]),
        )
        return [k for k, _ in items[start : start + num]]


def _install_fake_google_exceptions(monkeypatch: pytest.MonkeyPatch):
    fake_exc = types.ModuleType("google.api_core.exceptions")
    fake_exc.AlreadyExists = type("AlreadyExists", (Exception,), {})
    fake_exc.NotFound = type("NotFound", (Exception,), {})
    google_mod = types.ModuleType("google")
    api_core_mod = types.ModuleType("google.api_core")
    api_core_mod.exceptions = fake_exc
    google_mod.api_core = api_core_mod
    monkeypatch.setitem(sys.modules, "google", google_mod)
    monkeypatch.setitem(sys.modules, "google.api_core", api_core_mod)
    monkeypatch.setitem(sys.modules, "google.api_core.exceptions", fake_exc)
    return fake_exc


def _make_fake_task(tasks: local_cloud_tasks.LocalCloudTasks, queue: str, task_id: str, url: str) -> object:
    return types.SimpleNamespace(
        name=tasks.task_path("omi-selfhost", "us-local1", queue, task_id),
        schedule_time=None,
        http_request=types.SimpleNamespace(
            url=url,
            body=json.dumps({"job_id": task_id}).encode("utf-8"),
            oidc_token=types.SimpleNamespace(
                audience=url,
                service_account_email="omi-scheduler@omi-selfhost.iam.gserviceaccount.com",
            ),
        ),
    )


def test_local_cloud_tasks_redis_durable_readiness_gate_and_crash_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time

    fake_exc = _install_fake_google_exceptions(monkeypatch)
    monkeypatch.setenv("SYNC_TASKS_PROJECT", "omi-selfhost")
    monkeypatch.setenv("SYNC_TASKS_LOCATION", "us-local1")
    monkeypatch.setenv("SYNC_TASKS_QUEUE", "sync-jobs")
    monkeypatch.setenv("AUDIO_MERGE_TASKS_QUEUE", "audio-merge")
    monkeypatch.setenv("HOSTED_PARAKEET_API_URL", "http://speech:8080")
    monkeypatch.setenv("OMI_LLM_GATEWAY_URL", "http://llm-shim:8085")
    monkeypatch.setattr(local_cloud_tasks, "UNREADY_PROBE_BACKOFF_SECONDS", (0.05,))
    monkeypatch.setattr(local_cloud_tasks, "READINESS_CACHE_SECONDS", 0.01)

    fake_redis = _FakeRedis()
    upstream_ready = {"speech": False, "llm": False}
    delivered: list[tuple[str, int]] = []
    delivered_ev = threading.Event()
    merge_ev = threading.Event()

    def probe(url: str) -> tuple[bool, str | None]:
        if "speech" in url:
            return (True, None) if upstream_ready["speech"] else (False, "ConnectionRefusedError")
        return (True, None) if upstream_ready["llm"] else (False, "ConnectionRefusedError")

    def deliver(item: dict) -> tuple[int, bytes]:
        tid = item["name"].rsplit("/", 1)[-1]
        delivered.append((tid, item["attempt"]))
        if tid.startswith("merge-"):
            merge_ev.set()
        else:
            delivered_ev.set()
        return 200, b'{"status":"done"}'

    tasks = local_cloud_tasks.LocalCloudTasks(
        b"test-secret",
        redis_client=fake_redis,
        probe_fn=probe,
        deliver_fn=deliver,
    )
    try:
        assert tasks.is_durable is True
        sync_parent = tasks.queue_path("omi-selfhost", "us-local1", "sync-jobs")
        merge_parent = tasks.queue_path("omi-selfhost", "us-local1", "audio-merge")

        sync_task = _make_fake_task(tasks, "sync-jobs", "job-1", "http://127.0.0.1:8080/v2/sync-jobs/run")
        tasks.create_task(parent=sync_parent, task=sync_task)
        with pytest.raises(fake_exc.AlreadyExists):
            tasks.create_task(parent=sync_parent, task=sync_task)
        assert tasks.get_task(name=sync_task.name)["name"] == sync_task.name

        # Audio-merge does not depend on speech/LLM and drains even while both are offline.
        merge_task = _make_fake_task(tasks, "audio-merge", "merge-1", "http://127.0.0.1:8080/v2/audio-merge-jobs/run")
        tasks.create_task(parent=merge_parent, task=merge_task)
        assert merge_ev.wait(timeout=2.0)

        # Sync job stays parked while speech/LLM are offline without burning attempts.
        time.sleep(0.2)
        assert all(tid != "job-1" for tid, _ in delivered)
        assert tasks.queue_stats()["sync-jobs"]["queued"] == 1

        # Bring speech + LLM online -> job drains immediately with attempt=0.
        upstream_ready["speech"] = True
        upstream_ready["llm"] = True
        assert delivered_ev.wait(timeout=2.0)
        assert ("job-1", 0) in delivered
        time.sleep(0.05)
        with pytest.raises(fake_exc.NotFound):
            tasks.get_task(name=sync_task.name)
    finally:
        tasks.close()

    # Simulate crash while a task is inflight -> new LocalCloudTasks instance recovers it from Redis.
    crash_store = local_cloud_tasks._RedisTaskStore(fake_redis)
    crash_item = {
        "name": local_cloud_tasks.LocalCloudTasks.task_path("omi-selfhost", "us-local1", "sync-jobs", "job-crash"),
        "url": "http://127.0.0.1:8080/v2/sync-jobs/run",
        "body": b'{"job_id":"job-crash"}',
        "audience": "http://127.0.0.1:8080/v2/sync-jobs/run",
        "identity": "omi-scheduler@omi-selfhost.iam.gserviceaccount.com",
        "attempt": 0,
        "created_at": time.time(),
    }
    assert crash_store.enqueue("sync-jobs", crash_item, time.time() - 1, now=time.time())
    popped = crash_store.pop_due("sync-jobs", now=time.time())
    assert popped is not None and crash_store.stats("sync-jobs")["inflight"] == 1

    recovered_ev = threading.Event()
    tasks2 = local_cloud_tasks.LocalCloudTasks(
        b"test-secret",
        redis_client=fake_redis,
        probe_fn=lambda _u: (True, None),
        deliver_fn=lambda item: (recovered_ev.set() or 200, b'{"status":"done"}'),
    )
    try:
        assert recovered_ev.wait(timeout=2.0)
    finally:
        tasks2.close()


def test_local_cloud_tasks_midflight_outage_does_not_burn_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time

    _install_fake_google_exceptions(monkeypatch)
    monkeypatch.setenv("SYNC_TASKS_PROJECT", "omi-selfhost")
    monkeypatch.setenv("SYNC_TASKS_LOCATION", "us-local1")
    monkeypatch.setenv("SYNC_TASKS_QUEUE", "sync-jobs")
    monkeypatch.setenv("SYNC_TASKS_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("HOSTED_PARAKEET_API_URL", "http://speech:8080")
    monkeypatch.setenv("OMI_LLM_GATEWAY_URL", "http://llm-shim:8085")
    monkeypatch.setattr(local_cloud_tasks, "UNREADY_PROBE_BACKOFF_SECONDS", (0.05,))
    monkeypatch.setattr(local_cloud_tasks, "READINESS_CACHE_SECONDS", 0.01)

    fake_redis = _FakeRedis()
    state = {"ready": True, "calls": 0}
    attempts_seen: list[int] = []
    done_ev = threading.Event()

    def probe(_url: str) -> tuple[bool, str | None]:
        return (True, None) if state["ready"] else (False, "http_503")

    def deliver(item: dict) -> tuple[int, bytes]:
        state["calls"] += 1
        attempts_seen.append(item["attempt"])
        if state["calls"] == 1:
            # Upstream drops mid-flight while the task is running.
            state["ready"] = False
            return 500, b'{"status":"retry"}'
        done_ev.set()
        return 200, b'{"status":"done"}'

    tasks = local_cloud_tasks.LocalCloudTasks(
        b"test-secret",
        redis_client=fake_redis,
        probe_fn=probe,
        deliver_fn=deliver,
    )
    try:
        parent = tasks.queue_path("omi-selfhost", "us-local1", "sync-jobs")
        t = _make_fake_task(tasks, "sync-jobs", "job-midflight", "http://127.0.0.1:8080/v2/sync-jobs/run")
        tasks.create_task(parent=parent, task=t)
        time.sleep(0.2)
        assert attempts_seen == [0]
        state["ready"] = True
        assert done_ev.wait(timeout=2.0)
        # Second delivery still ran with attempt=0 because mid-flight outage did not consume a retry.
        assert attempts_seen == [0, 0]
    finally:
        tasks.close()


def test_embedded_scheduler_lifecycle_bootstraps_and_stops(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import scheduler
    import typesense_bootstrap
    import daily_summary_defaults

    monkeypatch.setenv("OMI_HARNESS_STATE_ROOT", str(tmp_path))
    monkeypatch.setenv("MEMORY_MAINTENANCE_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("ENRICHMENT_PULL_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("V3_RECONCILE_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("DAILY_SUMMARY_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("DREAM_SWEEP_INTERVAL_SECONDS", "0")

    calls: list[str] = []
    monkeypatch.setattr(daily_summary_defaults, "install_backend_defaults", lambda d: calls.append(f"defaults:{d.hour}"))
    monkeypatch.setattr(scheduler, "install_v3_local_enqueue", lambda: calls.append("v3_enqueue"))
    monkeypatch.setattr(typesense_bootstrap, "ensure_all", lambda: calls.append("bootstrap") or {"typesense": "ok"})

    stop_event = scheduler.start_embedded_scheduler()
    try:
        assert not stop_event.is_set()
        assert "v3_enqueue" in calls
        assert "bootstrap" in calls
        assert (tmp_path / "daily-summary-defaults.json").is_file()
    finally:
        scheduler.stop_embedded_scheduler()
    assert stop_event.is_set()
