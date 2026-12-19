from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import logging
import os
from typing import Any, Mapping
from zoneinfo import ZoneInfo

logger = logging.getLogger("omi_selfhost.dream")

SWEEP_JOB = "dream-agent-sweep-hourly"
DEFAULT_SWEEP_HOURS = "1,2,3,4"


def is_dream_enabled(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return (env.get("DREAM_AGENT_ENABLED") or "").strip().lower() in {"1", "true", "yes"}


def parse_sweep_hours(raw: str | None) -> set[int] | None:
    text = (raw or "").strip().lower()
    if text in {"*", "all"}:
        return None
    if not text:
        text = DEFAULT_SWEEP_HOURS
    hours: set[int] = set()
    for token in text.split(","):
        item = token.strip()
        if not item:
            continue
        if "-" in item:
            parts = item.split("-", 1)
            try:
                start, end = int(parts[0].strip()), int(parts[1].strip())
            except ValueError:
                continue
            if 0 <= start <= 23 and 0 <= end <= 23:
                if start <= end:
                    hours.update(range(start, end + 1))
                else:
                    hours.update(range(start, 24))
                    hours.update(range(0, end + 1))
            continue
        try:
            hour = int(item)
        except ValueError:
            continue
        if 0 <= hour <= 23:
            hours.add(hour)
    return hours if hours else {1, 2, 3, 4}


def in_sweep_window(
    now: datetime | None = None,
    *,
    hours_raw: str | None = None,
    tz_name: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    env = os.environ if environ is None else environ
    allowed_hours = parse_sweep_hours(hours_raw if hours_raw is not None else env.get("DREAM_SWEEP_HOURS"))
    if allowed_hours is None:
        return True
    tz_key = (tz_name if tz_name is not None else (env.get("DAILY_SUMMARY_TIMEZONE") or "UTC")).strip() or "UTC"
    try:
        tz = ZoneInfo(tz_key)
    except Exception:
        tz = timezone.utc
    current = (now or datetime.now(timezone.utc)).astimezone(tz)
    return current.hour in allowed_hours


def install_backend_hooks(environ: Mapping[str, str] | None = None) -> bool:
    """Configure Dream on-demand admission and prime the kill-switch cache for self-hosted stacks."""
    env = os.environ if environ is None else environ
    if not is_dream_enabled(env):
        return False

    if env is os.environ:
        os.environ.setdefault("DREAM_ON_DEMAND_ENABLED", "true")
        os.environ.setdefault("DREAM_HALF_HOUR_SWEEP_ENABLED", "true")

    import config.dream_agent as dream_agent_cfg

    explicit_allowlist = (env.get("DREAM_AGENT_UID_ALLOWLIST") or "").strip()
    if not explicit_allowlist and not getattr(dream_agent_cfg, "_selfhost_allowlist_installed", False):
        orig_allowlisted = dream_agent_cfg.allowlisted

        def _selfhost_allowlisted(uid: Any) -> bool:
            if (os.getenv("DREAM_AGENT_UID_ALLOWLIST") or "").strip():
                return bool(orig_allowlisted(uid))
            return isinstance(uid, str) and bool(uid.strip()) and not uid.startswith("dream-canary-")

        dream_agent_cfg.allowlisted = _selfhost_allowlisted
        dream_agent_cfg._selfhost_allowlist_installed = True

    try:
        from config import dream_control

        dream_control.refresh()
    except Exception as exc:
        logger.debug("event=dream_control_refresh_deferred error=%s", type(exc).__name__)

    return True


async def run_dream_sweep_once(
    *,
    force: bool = False,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    if not force and not is_dream_enabled(env):
        return {}
    if not force and not in_sweep_window(now=now, environ=env):
        return {}

    install_backend_hooks(env)
    try:
        from config import rollout_cohorts

        if hasattr(rollout_cohorts, "configure_rollout_runtime"):
            rollout_cohorts.configure_rollout_runtime()
    except Exception as exc:
        logger.debug("event=dream_rollout_configure_deferred error=%s", type(exc).__name__)

    try:
        from config import dream_control

        dream_control.refresh()
    except Exception as exc:
        logger.warning("event=dream_control_refresh_failed error=%s", type(exc).__name__)

    from utils import dream_agent, dream_telemetry

    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:00Z")
    sweep = {
        "retry_count": 0,
        "caller": "scheduler",
        "scheduled_at": ts,
    }
    reports = await dream_agent.drain(sweep=sweep)
    try:
        dream_telemetry.record_sweep(sweep, reports)
    except Exception as exc:
        logger.debug("event=dream_telemetry_ignored error=%s", type(exc).__name__)

    counts: dict[str, Any] = {
        "candidates": len(reports),
        **{
            status: sum(report.get("status") == status for report in reports if isinstance(report, dict))
            for status in ("complete", "failed", "not_admitted", "deadline", "waiting")
        },
    }
    failures = Counter(
        str(report.get("error_type", "unknown"))
        for report in reports
        if isinstance(report, dict) and report.get("status") == "failed"
    )
    if failures:
        counts["failure_types"] = dict(sorted(failures.items()))
    return counts
