from __future__ import annotations

import base64
import heapq
import itertools
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlsplit

import local_task_auth

logger = logging.getLogger("omi_selfhost.local_cloud_tasks")

DEDUPE_SECONDS = 3600
SERVED_QUEUE_ENVS = (
    "SYNC_TASKS_QUEUE",
    "LISTEN_FINALIZATION_TASKS_QUEUE",
    "AUDIO_MERGE_TASKS_QUEUE",
)
BACKOFF_SECONDS = (10, 20, 40, 80, 160, 300)
UNREADY_PROBE_BACKOFF_SECONDS = (5, 10, 15, 30)
READINESS_CACHE_SECONDS = 5.0
REQUEST_TIMEOUT_SECONDS = 1500
INFLIGHT_LEASE_SECONDS = REQUEST_TIMEOUT_SECONDS + 120
REDIS_KEY_PREFIX = "remind:lct"


def served_queues() -> set[str]:
    project = os.getenv("SYNC_TASKS_PROJECT", "").strip()
    location = os.getenv("SYNC_TASKS_LOCATION", "").strip()
    if not (project and location):
        return set()
    return {
        LocalCloudTasks.queue_path(project, location, os.environ[env].strip())
        for env in SERVED_QUEUE_ENVS
        if os.getenv(env, "").strip()
    }


def _queue_short_name(queue_or_task_path: str) -> str:
    if "/queues/" in queue_or_task_path:
        return queue_or_task_path.split("/queues/", 1)[1].split("/", 1)[0]
    return queue_or_task_path


def _max_attempts_for_queue(queue_name: str) -> int:
    sync_q = os.getenv("SYNC_TASKS_QUEUE", "").strip()
    fin_q = os.getenv("LISTEN_FINALIZATION_TASKS_QUEUE", "").strip()
    if sync_q and queue_name == sync_q:
        return max(1, int(os.getenv("SYNC_TASKS_MAX_ATTEMPTS", "25")))
    if fin_q and queue_name == fin_q:
        return max(1, int(os.getenv("LISTEN_FINALIZATION_TASKS_MAX_ATTEMPTS", "25")))
    return max(1, int(os.getenv("LOCAL_CLOUD_TASKS_MAX_ATTEMPTS", "10")))


def _readiness_urls_for_queue(queue_name: str) -> list[tuple[str, str]]:
    if os.getenv("LOCAL_CLOUD_TASKS_READINESS_GATE", "true").strip().lower() in {"0", "false", "no", "off"}:
        return []
    sync_q = os.getenv("SYNC_TASKS_QUEUE", "").strip()
    fin_q = os.getenv("LISTEN_FINALIZATION_TASKS_QUEUE", "").strip()
    speech_base = os.getenv("HOSTED_PARAKEET_API_URL", "").strip().rstrip("/")
    llm_base = os.getenv("OMI_LLM_GATEWAY_URL", "").strip().rstrip("/")
    targets: list[tuple[str, str]] = []
    if sync_q and queue_name == sync_q:
        if speech_base:
            targets.append(("speech", f"{speech_base}/ready"))
        if llm_base:
            targets.append(("llm", f"{llm_base}/ready"))
    elif fin_q and queue_name == fin_q:
        if llm_base:
            targets.append(("llm", f"{llm_base}/ready"))
    return targets


def _default_probe_http_ready(url: str) -> tuple[bool, str | None]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            if 200 <= resp.status < 300:
                return True, None
            return False, f"http_{resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"http_{exc.code}"
    except Exception as exc:
        return False, type(exc).__name__


def _connect_redis() -> Any | None:
    if os.getenv("LOCAL_CLOUD_TASKS_BACKEND", "auto").strip().lower() == "memory":
        return None
    host = os.getenv("REDIS_DB_HOST", "").strip()
    if not host:
        return None
    port = int(os.getenv("REDIS_DB_PORT", "6379"))
    password = os.getenv("REDIS_DB_PASSWORD", "").strip() or None
    try:
        import redis

        client = redis.Redis(
            host=host,
            port=port,
            password=password,
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=5,
            retry_on_timeout=True,
        )
        client.ping()
        return client
    except Exception as exc:
        logger.warning("event=local_cloud_tasks_redis_fallback error=%s", type(exc).__name__)
        return None


def _encode_item(item: dict[str, Any]) -> str:
    payload = dict(item)
    payload["body_b64"] = base64.b64encode(payload.pop("body")).decode("ascii")
    return json.dumps(payload, separators=(",", ":"))


def _decode_item(raw: str) -> dict[str, Any]:
    data = json.loads(raw)
    data["body"] = base64.b64decode(data.pop("body_b64"))
    return data


class _RedisTaskStore:
    """Persistent Redis-backed priority queue with inflight lease recovery and dedupe."""

    def __init__(self, client: Any, key_prefix: str = REDIS_KEY_PREFIX) -> None:
        self._r = client
        self._prefix = key_prefix

    def _keys(self, queue_name: str) -> tuple[str, str, str, str]:
        base = f"{self._prefix}:{queue_name}"
        return (
            f"{base}:tasks",
            f"{base}:ready",
            f"{base}:inflight",
            f"{base}:dedupe",
        )

    def enqueue(self, queue_name: str, item: dict[str, Any], at: float, *, now: float) -> bool:
        tasks_k, ready_k, _inflight_k, dedupe_k = self._keys(queue_name)
        name = item["name"]
        self._r.zremrangebyscore(dedupe_k, "-inf", now)
        if self._r.zscore(dedupe_k, name) is not None:
            return False
        pipe = self._r.pipeline()
        pipe.zadd(dedupe_k, {name: max(now, at) + DEDUPE_SECONDS})
        pipe.hset(tasks_k, name, _encode_item(item))
        pipe.zadd(ready_k, {name: at})
        pipe.execute()
        return True

    def exists(self, queue_name: str, task_name: str) -> bool:
        tasks_k, _ready_k, _inflight_k, _dedupe_k = self._keys(queue_name)
        return bool(self._r.hexists(tasks_k, task_name))

    def recover_inflight(self, queue_name: str, *, now: float, force_all: bool = False) -> int:
        tasks_k, ready_k, inflight_k, _dedupe_k = self._keys(queue_name)
        inflight = self._r.hgetall(inflight_k) or {}
        recovered = 0
        for name, lease_raw in inflight.items():
            try:
                lease_until = float(lease_raw)
            except (TypeError, ValueError):
                lease_until = 0.0
            if not force_all and lease_until > now:
                continue
            pipe = self._r.pipeline()
            pipe.hdel(inflight_k, name)
            if self._r.hexists(tasks_k, name):
                pipe.zadd(ready_k, {name: now})
                recovered += 1
            pipe.execute()
        return recovered

    def peek_next_time(self, queue_name: str) -> float | None:
        _tasks_k, ready_k, _inflight_k, _dedupe_k = self._keys(queue_name)
        rows = self._r.zrange(ready_k, 0, 0, withscores=True)
        if not rows:
            return None
        return float(rows[0][1])

    def pop_due(self, queue_name: str, *, now: float) -> dict[str, Any] | None:
        tasks_k, ready_k, inflight_k, _dedupe_k = self._keys(queue_name)
        while True:
            rows = self._r.zrangebyscore(ready_k, "-inf", now, start=0, num=1)
            if not rows:
                return None
            name = rows[0]
            if self._r.zrem(ready_k, name) != 1:
                continue
            raw = self._r.hget(tasks_k, name)
            if not raw:
                self._r.hdel(inflight_k, name)
                continue
            self._r.hset(inflight_k, name, str(now + INFLIGHT_LEASE_SECONDS))
            return _decode_item(raw)

    def complete(self, queue_name: str, task_name: str) -> None:
        tasks_k, ready_k, inflight_k, _dedupe_k = self._keys(queue_name)
        pipe = self._r.pipeline()
        pipe.hdel(inflight_k, task_name)
        pipe.hdel(tasks_k, task_name)
        pipe.zrem(ready_k, task_name)
        pipe.execute()

    def reschedule(self, queue_name: str, item: dict[str, Any], at: float, *, now: float) -> None:
        tasks_k, ready_k, inflight_k, dedupe_k = self._keys(queue_name)
        name = item["name"]
        pipe = self._r.pipeline()
        pipe.hdel(inflight_k, name)
        pipe.hset(tasks_k, name, _encode_item(item))
        pipe.zadd(ready_k, {name: at})
        pipe.zadd(dedupe_k, {name: max(now, at) + DEDUPE_SECONDS})
        pipe.execute()

    def stats(self, queue_name: str) -> dict[str, int]:
        _tasks_k, ready_k, inflight_k, _dedupe_k = self._keys(queue_name)
        return {
            "queued": int(self._r.zcard(ready_k) or 0),
            "inflight": int(self._r.hlen(inflight_k) or 0),
        }


class _MemoryTaskStore:
    """In-process fallback used only when Redis is not configured (e.g. unit tests)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._heaps: dict[str, list[tuple[float, int, str]]] = {}
        self._tasks: dict[str, dict[str, dict[str, Any]]] = {}
        self._inflight: dict[str, dict[str, float]] = {}
        self._dedupe: dict[str, dict[str, float]] = {}
        self._seq = itertools.count()

    def enqueue(self, queue_name: str, item: dict[str, Any], at: float, *, now: float) -> bool:
        with self._lock:
            dedupe = self._dedupe.setdefault(queue_name, {})
            for old in [n for n, exp in dedupe.items() if exp <= now]:
                del dedupe[old]
            name = item["name"]
            if name in dedupe:
                return False
            dedupe[name] = max(now, at) + DEDUPE_SECONDS
            self._tasks.setdefault(queue_name, {})[name] = dict(item)
            heapq.heappush(self._heaps.setdefault(queue_name, []), (at, next(self._seq), name))
            return True

    def exists(self, queue_name: str, task_name: str) -> bool:
        with self._lock:
            return task_name in self._tasks.get(queue_name, {})

    def recover_inflight(self, queue_name: str, *, now: float, force_all: bool = False) -> int:
        with self._lock:
            inflight = self._inflight.get(queue_name, {})
            tasks = self._tasks.get(queue_name, {})
            heap = self._heaps.setdefault(queue_name, [])
            recovered = 0
            for name in list(inflight.keys()):
                if not force_all and inflight[name] > now:
                    continue
                del inflight[name]
                if name in tasks:
                    heapq.heappush(heap, (now, next(self._seq), name))
                    recovered += 1
            return recovered

    def peek_next_time(self, queue_name: str) -> float | None:
        with self._lock:
            heap = self._heaps.get(queue_name, [])
            tasks = self._tasks.get(queue_name, {})
            while heap and heap[0][2] not in tasks:
                heapq.heappop(heap)
            return heap[0][0] if heap else None

    def pop_due(self, queue_name: str, *, now: float) -> dict[str, Any] | None:
        with self._lock:
            heap = self._heaps.get(queue_name, [])
            tasks = self._tasks.get(queue_name, {})
            inflight = self._inflight.setdefault(queue_name, {})
            while heap and heap[0][0] <= now:
                _, _, name = heapq.heappop(heap)
                item = tasks.get(name)
                if item is None or name in inflight:
                    continue
                inflight[name] = now + INFLIGHT_LEASE_SECONDS
                return dict(item)
            return None

    def complete(self, queue_name: str, task_name: str) -> None:
        with self._lock:
            self._inflight.get(queue_name, {}).pop(task_name, None)
            self._tasks.get(queue_name, {}).pop(task_name, None)

    def reschedule(self, queue_name: str, item: dict[str, Any], at: float, *, now: float) -> None:
        with self._lock:
            name = item["name"]
            self._inflight.get(queue_name, {}).pop(name, None)
            self._tasks.setdefault(queue_name, {})[name] = dict(item)
            self._dedupe.setdefault(queue_name, {})[name] = max(now, at) + DEDUPE_SECONDS
            heapq.heappush(self._heaps.setdefault(queue_name, []), (at, next(self._seq), name))

    def stats(self, queue_name: str) -> dict[str, int]:
        with self._lock:
            tasks = self._tasks.get(queue_name, {})
            inflight = self._inflight.get(queue_name, {})
            return {
                "queued": max(0, len(tasks) - len(inflight)),
                "inflight": len(inflight),
            }


class LocalCloudTasks:
    """Durable loopback Cloud Tasks stand-in delivering only to http://127.0.0.1."""

    def __init__(
        self,
        secret: bytes,
        *,
        redis_client: Any | None = None,
        use_redis: bool = True,
        probe_fn: Callable[[str], tuple[bool, str | None]] | None = None,
        deliver_fn: Callable[[dict[str, Any]], tuple[int, bytes]] | None = None,
        start_workers: bool = True,
    ) -> None:
        self._secret = secret
        self._probe_fn = probe_fn or _default_probe_http_ready
        self._deliver_override = deliver_fn
        client = redis_client if redis_client is not None else (_connect_redis() if use_redis else None)
        self._store: _RedisTaskStore | _MemoryTaskStore = (
            _RedisTaskStore(client) if client is not None else _MemoryTaskStore()
        )
        self._durable = client is not None
        self._stop = threading.Event()
        self._cv = threading.Condition()
        self._workers: dict[str, threading.Thread] = {}
        self._readiness_cache: dict[str, float] = {}
        if start_workers:
            for queue_path in sorted(served_queues()):
                self._ensure_worker(_queue_short_name(queue_path))

    @property
    def is_durable(self) -> bool:
        return self._durable

    @staticmethod
    def queue_path(project: str, location: str, queue: str) -> str:
        return f"projects/{project}/locations/{location}/queues/{queue}"

    @staticmethod
    def task_path(project: str, location: str, queue: str, task: str) -> str:
        return f"projects/{project}/locations/{location}/queues/{queue}/tasks/{task}"

    def _ensure_worker(self, queue_name: str) -> None:
        with self._cv:
            if queue_name in self._workers:
                return
            t = threading.Thread(
                target=self._run_queue,
                args=(queue_name,),
                name=f"omi-lct-{queue_name}",
                daemon=True,
            )
            self._workers[queue_name] = t
            t.start()

    def close(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()

    def queue_stats(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for q_path in sorted(served_queues()):
            q = _queue_short_name(q_path)
            out[q] = self._store.stats(q)
        return out

    def get_task(self, *, request: Any = None, name: str | None = None, **_kwargs: Any) -> Any:
        from google.api_core.exceptions import NotFound

        task_name = name or (getattr(request, "name", "") if request is not None else "")
        queue_name = _queue_short_name(task_name)
        if not task_name or not self._store.exists(queue_name, task_name):
            raise NotFound(f"task {task_name} not found")
        return {"name": task_name}

    def create_task(self, *, parent: str, task: Any, **_kwargs: Any) -> Any:
        from google.api_core.exceptions import AlreadyExists

        if parent not in served_queues():
            raise RuntimeError(
                f"local Cloud Tasks serves only {', '.join(SERVED_QUEUE_ENVS)}, not {parent}"
            )
        request = task.http_request
        url = str(request.url)
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname != "127.0.0.1" or parts.username or parts.password:
            raise RuntimeError("local Cloud Tasks delivers only to http://127.0.0.1")

        queue_name = _queue_short_name(parent)
        self._ensure_worker(queue_name)

        name = str(task.name)
        now = time.time()
        at = task.schedule_time.timestamp() if task.schedule_time else now
        item = {
            "name": name,
            "url": url,
            "body": bytes(request.body),
            "audience": request.oidc_token.audience,
            "identity": request.oidc_token.service_account_email,
            "attempt": 0,
            "created_at": now,
        }
        inserted = self._store.enqueue(queue_name, item, at, now=now)
        if not inserted:
            raise AlreadyExists(f"task {name} already exists")
        with self._cv:
            self._cv.notify_all()
        stats = self._store.stats(queue_name)
        logger.info(
            "event=local_cloud_task_enqueued queue=%s task=%s durable=%s queued=%d inflight=%d",
            queue_name,
            name.rsplit("/", 1)[-1],
            self._durable,
            stats["queued"],
            stats["inflight"],
        )
        return task

    def _dependencies_ready(self, queue_name: str, *, force_probe: bool = False) -> tuple[bool, str | None]:
        targets = _readiness_urls_for_queue(queue_name)
        if not targets:
            return True, None
        now = time.monotonic()
        if not force_probe:
            cached_until = self._readiness_cache.get(queue_name, 0.0)
            if now < cached_until:
                return True, None
        for label, url in targets:
            ok, err = self._probe_fn(url)
            if not ok:
                self._readiness_cache.pop(queue_name, None)
                return False, f"{label}:{err or 'unready'}"
        self._readiness_cache[queue_name] = now + READINESS_CACHE_SECONDS
        return True, None

    def _run_queue(self, queue_name: str) -> None:
        recovered = self._store.recover_inflight(queue_name, now=time.time(), force_all=True)
        if recovered:
            logger.info("event=local_cloud_task_recovered queue=%s count=%d", queue_name, recovered)

        unready_streak = 0
        last_recover = time.monotonic()

        while not self._stop.is_set():
            now = time.time()
            if time.monotonic() - last_recover >= 60.0:
                last_recover = time.monotonic()
                expired = self._store.recover_inflight(queue_name, now=now, force_all=False)
                if expired:
                    logger.warning("event=local_cloud_task_lease_recovered queue=%s count=%d", queue_name, expired)

            next_at = self._store.peek_next_time(queue_name)
            if next_at is None:
                unready_streak = 0
                with self._cv:
                    self._cv.wait(timeout=2.0)
                continue

            if next_at > now:
                wait_s = min(2.0, max(0.05, next_at - now))
                with self._cv:
                    self._cv.wait(timeout=wait_s)
                continue

            ready, reason = self._dependencies_ready(queue_name)
            if not ready:
                if unready_streak == 0:
                    stats = self._store.stats(queue_name)
                    logger.warning(
                        "event=local_cloud_task_paused queue=%s reason=%s queued=%d",
                        queue_name,
                        reason,
                        stats["queued"],
                    )
                delay = UNREADY_PROBE_BACKOFF_SECONDS[
                    min(unready_streak, len(UNREADY_PROBE_BACKOFF_SECONDS) - 1)
                ]
                unready_streak += 1
                self._stop.wait(timeout=delay)
                continue

            if unready_streak > 0:
                stats = self._store.stats(queue_name)
                logger.info(
                    "event=local_cloud_task_resumed queue=%s queued=%d",
                    queue_name,
                    stats["queued"],
                )
                unready_streak = 0

            item = self._store.pop_due(queue_name, now=time.time())
            if item is None:
                continue
            self._deliver(queue_name, item)

    def _http_deliver(self, item: dict[str, Any]) -> tuple[int, bytes]:
        if self._deliver_override is not None:
            return self._deliver_override(item)
        token = local_task_auth.mint(self._secret, item["audience"], item["identity"], ttl=600)
        queue_name = _queue_short_name(item["name"])
        task_id = item["name"].rsplit("/", 1)[-1]
        req = urllib.request.Request(
            item["url"],
            data=item["body"],
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                "X-CloudTasks-TaskName": task_id,
                "X-CloudTasks-TaskRetryCount": str(item["attempt"]),
                "X-CloudTasks-QueueName": queue_name,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
                return resp.status, resp.read(400)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(400)
        except Exception as exc:
            return 0, type(exc).__name__.encode("utf-8")

    def _deliver(self, queue_name: str, item: dict[str, Any]) -> None:
        task_id = item["name"].rsplit("/", 1)[-1]
        started = time.time()
        status, body = self._http_deliver(item)

        try:
            outcome = json.loads(body or b"{}").get("status")
        except Exception:
            outcome = None

        logger.info(
            "event=local_cloud_task queue=%s task=%s attempt=%s http=%s status=%s seconds=%.1f",
            queue_name,
            task_id,
            item["attempt"],
            status,
            outcome,
            time.time() - started,
        )
        if 200 <= status < 300:
            self._store.complete(queue_name, item["name"])
            return

        # If upstream went down mid-flight, park without consuming a retry attempt.
        ready, reason = self._dependencies_ready(queue_name, force_probe=True)
        now = time.time()
        if not ready:
            logger.warning(
                "event=local_cloud_task_deferred_unready queue=%s task=%s reason=%s attempt=%s",
                queue_name,
                task_id,
                reason,
                item["attempt"],
            )
            self._store.reschedule(queue_name, item, now + UNREADY_PROBE_BACKOFF_SECONDS[0], now=now)
            return

        max_attempts = _max_attempts_for_queue(queue_name)
        item["attempt"] += 1
        if item["attempt"] >= max_attempts:
            logger.warning(
                "event=local_cloud_task queue=%s task=%s outcome=attempts_exhausted attempts=%d",
                queue_name,
                task_id,
                item["attempt"],
            )
            self._store.complete(queue_name, item["name"])
            return

        backoff = BACKOFF_SECONDS[min(item["attempt"] - 1, len(BACKOFF_SECONDS) - 1)]
        self._store.reschedule(queue_name, item, now + backoff, now=now)
        with self._cv:
            self._cv.notify_all()


def install() -> bool:
    secret = local_task_auth.load_secret()
    if secret is None:
        return False
    import utils.cloud_tasks as cloud_tasks

    cloud_tasks._tasks_client = LocalCloudTasks(secret)
    return True
