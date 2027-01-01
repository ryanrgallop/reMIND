"""Speaker, person, conversation mutation, and review-triage MCP handlers."""

import asyncio
import inspect
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import database.candidates as candidates_db
import database.conversation_tombstones as conversation_tombstones
import database.conversations as conversations_db
import database.users as users_db
from database.person_aliases import normalized_person_alias
from database.vector_db import delete_transcript_chunk_vectors, delete_vector
from models.candidate import CandidateAction, CandidateStatus, CandidateSubjectKind
from utils.executors import postprocess_executor, submit_with_context
from utils.mcp_memories import parse_mcp_bool, parse_mcp_int, parse_optional_mcp_bool
from utils.mcp_server.errors import ToolExecutionError
from utils.memory.product_authorization import ProductAuthorizationContext
from utils.screen_frames.store import delete_conversation_screen_frames
from utils.speaker_assignment_teaching import commit_manual_assignment

logger = logging.getLogger(__name__)

_REVIEW_KINDS = frozenset({"unassigned_speakers", "pending_tasks"})
_MAX_TITLE_CHARS = 200
_MAX_OVERVIEW_CHARS = 4000
_MAX_EXCERPT_CHARS = 300


class _McpBackgroundTasks:
    """Collect follow-up tasks from sync MCP handlers and dispatch them asynchronously."""

    def __init__(self) -> None:
        self.calls: List[Tuple[Callable[..., Any], Tuple[Any, ...], Dict[str, Any]]] = []

    def add_task(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        self.calls.append((func, args, kwargs))

    def dispatch(self) -> int:
        scheduled = 0
        for func, args, kwargs in self.calls:
            try:
                submit_with_context(postprocess_executor, _run_background_callable, func, args, kwargs)
                scheduled += 1
            except Exception as exc:  # noqa: BLE001 - best-effort post-commit follow-up
                logger.warning("mcp background task dispatch failed error=%s", type(exc).__name__)
        return scheduled


def _run_background_callable(func: Callable[..., Any], args: Tuple[Any, ...], kwargs: Dict[str, Any]) -> None:
    try:
        if inspect.iscoroutinefunction(func):
            asyncio.run(func(*args, **kwargs))
        else:
            result = func(*args, **kwargs)
            if inspect.isawaitable(result):
                asyncio.run(result)
    except Exception:
        logger.exception("mcp background task failed func=%s", getattr(func, "__name__", repr(func)))


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        return value
    return None


def _one_line(text: Any, limit: int = _MAX_EXCERPT_CHARS) -> str:
    if not isinstance(text, str):
        return ""
    return " ".join(text.split())[:limit]


def _unassigned_speaker_clusters(conversation: Dict[str, Any]) -> List[Dict[str, Any]]:
    segments = conversation.get("transcript_segments") or []
    grouped: Dict[int, List[Dict[str, Any]]] = {}
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        if seg.get("is_user") or seg.get("person_id"):
            continue
        raw_sid = seg.get("speaker_id")
        if raw_sid is None:
            continue
        try:
            sid = int(raw_sid)
        except (TypeError, ValueError):
            continue
        grouped.setdefault(sid, []).append(seg)

    title = ((conversation.get("structured") or {}).get("title") or "").strip()
    started_at = _iso(conversation.get("started_at") or conversation.get("created_at"))
    clusters: List[Dict[str, Any]] = []
    for sid in sorted(grouped):
        segs = grouped[sid]
        seg_ids = [str(s["id"]) for s in segs if s.get("id")]
        speech_seconds = 0.0
        best_text = ""
        for s in segs:
            try:
                start = float(s.get("start") or 0.0)
                end = float(s.get("end") or start)
                if end > start:
                    speech_seconds += end - start
            except (TypeError, ValueError):
                pass
            candidate_text = _one_line(s.get("text"))
            if len(candidate_text) > len(best_text):
                best_text = candidate_text
        clusters.append(
            {
                "conversation_id": str(conversation.get("id") or ""),
                "conversation_title": title,
                "started_at": started_at,
                "speaker_id": sid,
                "speaker_label": f"Speaker {sid}",
                "segment_ids": seg_ids,
                "segment_count": len(segs),
                "speech_seconds": round(speech_seconds, 1),
                "sample_excerpt": best_text,
            }
        )
    return clusters


def get_review_items(
    uid: str,
    arguments: Dict[str, Any],
    auth_context: Optional[ProductAuthorizationContext] = None,
) -> Dict[str, Any]:
    """Read-only triage queue of unassigned speakers and pending task candidates."""
    raw_kinds = arguments.get("kinds")
    if raw_kinds is None:
        kinds = set(_REVIEW_KINDS)
    elif isinstance(raw_kinds, list) and all(isinstance(k, str) and k in _REVIEW_KINDS for k in raw_kinds):
        kinds = set(raw_kinds)
    else:
        raise ToolExecutionError(
            "kinds must be an array containing 'unassigned_speakers' and/or 'pending_tasks'",
            code=-32602,
        )

    try:
        days = parse_mcp_int(arguments.get("days"), "days", default=7, minimum=1, maximum=30)
        limit = parse_mcp_int(arguments.get("limit"), "limit", default=20, minimum=1, maximum=50)
    except ValueError as exc:
        raise ToolExecutionError(str(exc), code=-32602) from exc

    unassigned_speakers: List[Dict[str, Any]] = []
    scanned_conversations = 0
    if "unassigned_speakers" in kinds:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        convs = conversations_db.get_conversations(
            uid,
            limit=limit,
            start_date=since,
            include_discarded=False,
        )
        scanned_conversations = len(convs)
        for conv in convs:
            unassigned_speakers.extend(_unassigned_speaker_clusters(conv))

    pending_tasks: List[Dict[str, Any]] = []
    if "pending_tasks" in kinds:
        try:
            from database.task_intelligence_control import get_task_workflow_control

            control = get_task_workflow_control(uid)
            records = candidates_db.list_candidates(
                uid,
                status=CandidateStatus.pending,
                account_generation=control.account_generation,
                limit=limit,
                offset=0,
            )
            now = datetime.now(timezone.utc)
            for candidate in records:
                if (
                    candidate.subject_kind != CandidateSubjectKind.task
                    or candidate.proposed_action != CandidateAction.create
                    or candidate.task_change is None
                    or candidates_db.candidate_has_lapsed(candidate, now=now)
                ):
                    continue
                pending_tasks.append(
                    {
                        "candidate_id": candidate.candidate_id,
                        "description": candidate.task_change.description,
                        "due_at": _iso(candidate.task_change.due_at),
                        "created_at": _iso(candidate.created_at),
                    }
                )
        except Exception as exc:  # noqa: BLE001 - optional feature table may be absent on minimal installs
            logger.debug("get_review_items pending_tasks skipped error=%s", type(exc).__name__)

    return {
        "unassigned_speakers": unassigned_speakers,
        "pending_tasks": pending_tasks,
        "window_days": days,
        "scanned_conversations": scanned_conversations,
    }


def create_person(
    uid: str,
    arguments: Dict[str, Any],
    auth_context: Optional[ProductAuthorizationContext] = None,
) -> Dict[str, Any]:
    """Create a saved person idempotently by normalized name."""
    name = arguments.get("name")
    if not isinstance(name, str):
        raise ToolExecutionError("name is required and must be a string", code=-32602)
    normalized_name = normalized_person_alias(name)
    if normalized_name is None:
        raise ToolExecutionError("name must contain 1 to 128 characters", code=-32602)
    try:
        dry_run = parse_mcp_bool(arguments.get("dry_run"), "dry_run", default=False)
    except ValueError as exc:
        raise ToolExecutionError(str(exc), code=-32602) from exc

    existing = users_db.get_person_by_name(uid, normalized_name)
    if existing is not None:
        person_payload = {"id": str(existing["id"]), "name": str(existing.get("name") or normalized_name)}
        if dry_run:
            return {
                "dry_run": True,
                "would_apply": {
                    "operation": "create_person",
                    "name": normalized_name,
                    "already_exists": True,
                    "existing_person": person_payload,
                },
            }
        return {"success": True, "created": False, "already_exists": True, "person": person_payload}

    if dry_run:
        return {
            "dry_run": True,
            "would_apply": {
                "operation": "create_person",
                "name": normalized_name,
                "already_exists": False,
            },
        }

    now = datetime.now(timezone.utc)
    person_id = str(uuid.uuid4())
    data = {
        "id": person_id,
        "name": normalized_name,
        "created_at": now,
        "updated_at": now,
        "speech_samples": [],
        "speech_samples_version": 2,
    }
    users_db.create_person(uid, data)
    return {
        "success": True,
        "created": True,
        "already_exists": False,
        "person": {"id": person_id, "name": normalized_name},
    }


def assign_speaker(
    uid: str,
    arguments: Dict[str, Any],
    auth_context: Optional[ProductAuthorizationContext] = None,
) -> Dict[str, Any]:
    """Assign a speaker cluster or explicit segment IDs to the owner or a saved person.

    ``use_for_speech_training`` defaults to False so speaker tagging never enrolls
    voiceprints unless explicitly requested and authorized by ``speakers.train``.
    """
    conversation_id = arguments.get("conversation_id")
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ToolExecutionError("conversation_id is required and must be a string", code=-32602)
    conversation_id = conversation_id.strip()

    raw_speaker_id = arguments.get("speaker_id")
    speaker_id: Optional[int] = None
    if raw_speaker_id is not None:
        if isinstance(raw_speaker_id, bool) or not isinstance(raw_speaker_id, int):
            raise ToolExecutionError("speaker_id must be an integer", code=-32602)
        speaker_id = raw_speaker_id

    raw_segment_ids = arguments.get("segment_ids")
    segment_ids: Optional[List[str]] = None
    if raw_segment_ids is not None:
        if (
            not isinstance(raw_segment_ids, list)
            or not raw_segment_ids
            or not all(isinstance(s, str) and s.strip() for s in raw_segment_ids)
        ):
            raise ToolExecutionError("segment_ids must be a non-empty array of strings", code=-32602)
        segment_ids = [s.strip() for s in raw_segment_ids]

    if speaker_id is None and segment_ids is None:
        raise ToolExecutionError("Provide speaker_id or segment_ids", code=-32602)

    try:
        is_user = parse_mcp_bool(arguments.get("is_user"), "is_user", default=False)
        use_for_speech_training = parse_mcp_bool(
            arguments.get("use_for_speech_training"), "use_for_speech_training", default=False
        )
        dry_run = parse_mcp_bool(arguments.get("dry_run"), "dry_run", default=False)
    except ValueError as exc:
        raise ToolExecutionError(str(exc), code=-32602) from exc

    person_id = arguments.get("person_id")
    if person_id is not None:
        if not isinstance(person_id, str) or not person_id.strip():
            raise ToolExecutionError("person_id must be a non-empty string when provided", code=-32602)
        person_id = person_id.strip()

    if is_user and person_id:
        raise ToolExecutionError("is_user=true and person_id are mutually exclusive", code=-32602)

    conversation = conversations_db.get_conversation(uid, conversation_id)
    if not conversation:
        raise ToolExecutionError("Conversation not found", code=-32001, http_status=404)

    person_name: Optional[str] = None
    if person_id:
        person = users_db.get_person(uid, person_id)
        if not person:
            raise ToolExecutionError("Person not found", code=-32001, http_status=404)
        person_name = person.get("name")

    segments = conversation.get("transcript_segments") or []
    matched_ids: List[str] = []
    if segment_ids is not None:
        requested = set(segment_ids)
        matched_ids = [str(seg["id"]) for seg in segments if isinstance(seg, dict) and seg.get("id") in requested]
    elif speaker_id is not None:
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            try:
                seg_sid = int(seg.get("speaker_id")) if seg.get("speaker_id") is not None else None
            except (TypeError, ValueError):
                seg_sid = None
            if seg_sid == speaker_id and seg.get("id"):
                matched_ids.append(str(seg["id"]))

    if not matched_ids:
        raise ToolExecutionError("No matching transcript segments found", code=-32602)

    if dry_run:
        return {
            "dry_run": True,
            "would_apply": {
                "operation": "assign_speaker",
                "conversation_id": conversation_id,
                "matched_segment_ids": matched_ids,
                "matched_segment_count": len(matched_ids),
                "is_user": is_user,
                "person_id": person_id,
                "person_name": person_name,
                "use_for_speech_training": use_for_speech_training,
            },
        }

    tasks = _McpBackgroundTasks()
    _raw, resolved, _removed, _before = commit_manual_assignment(
        uid,
        conversation_id,
        person_id=person_id,
        is_user=is_user,
        segment_ids=segment_ids,
        speaker_id=speaker_id if segment_ids is None else None,
        use_for_speech_training=use_for_speech_training,
        background_tasks=tasks,
    )
    dispatched = tasks.dispatch()
    return {
        "success": True,
        "conversation_id": conversation_id,
        "assigned_segment_ids": list(resolved),
        "assigned_count": len(resolved),
        "is_user": is_user,
        "person_id": person_id,
        "use_for_speech_training": use_for_speech_training,
        "learning_scheduled": bool(use_for_speech_training and resolved and dispatched > 0),
    }


def update_conversation(
    uid: str,
    arguments: Dict[str, Any],
    auth_context: Optional[ProductAuthorizationContext] = None,
) -> Dict[str, Any]:
    """Update a conversation's title, overview, or discarded flag."""
    conversation_id = arguments.get("conversation_id")
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ToolExecutionError("conversation_id is required and must be a string", code=-32602)
    conversation_id = conversation_id.strip()

    title = arguments.get("title")
    overview = arguments.get("overview")
    try:
        discarded = parse_optional_mcp_bool(arguments.get("discarded"), "discarded")
        dry_run = parse_mcp_bool(arguments.get("dry_run"), "dry_run", default=False)
    except ValueError as exc:
        raise ToolExecutionError(str(exc), code=-32602) from exc

    changes: Dict[str, Any] = {}
    if title is not None:
        if not isinstance(title, str) or not title.strip():
            raise ToolExecutionError("title must be a non-empty string", code=-32602)
        cleaned_title = title.strip()
        if len(cleaned_title) > _MAX_TITLE_CHARS:
            raise ToolExecutionError(f"title is too long (max {_MAX_TITLE_CHARS} characters)", code=-32602)
        changes["title"] = cleaned_title

    if overview is not None:
        if not isinstance(overview, str) or not overview.strip():
            raise ToolExecutionError("overview must be a non-empty string", code=-32602)
        cleaned_overview = overview.strip()
        if len(cleaned_overview) > _MAX_OVERVIEW_CHARS:
            raise ToolExecutionError(f"overview is too long (max {_MAX_OVERVIEW_CHARS} characters)", code=-32602)
        changes["overview"] = cleaned_overview

    if discarded is not None:
        changes["discarded"] = discarded

    if not changes:
        raise ToolExecutionError("Provide at least one of title, overview, or discarded", code=-32602)

    conversation = conversations_db.get_conversation(uid, conversation_id)
    if not conversation:
        raise ToolExecutionError("Conversation not found", code=-32001, http_status=404)

    structured = conversation.get("structured") or {}
    if dry_run:
        return {
            "dry_run": True,
            "would_apply": {
                "operation": "update_conversation",
                "conversation_id": conversation_id,
                "before": {
                    "title": structured.get("title"),
                    "overview": structured.get("overview"),
                    "discarded": bool(conversation.get("discarded", False)),
                },
                "changes": changes,
            },
        }

    updated_fields: List[str] = []
    if "title" in changes:
        conversations_db.update_conversation_title(uid, conversation_id, changes["title"])
        updated_fields.append("title")
    if "overview" in changes:
        status = conversations_db.update_conversation_summary(uid, conversation_id, None, changes["overview"])
        if status == "not_found":
            raise ToolExecutionError("Conversation not found", code=-32001, http_status=404)
        updated_fields.append("overview")
    if "discarded" in changes:
        conversations_db.update_conversation(uid, conversation_id, {"discarded": changes["discarded"]})
        updated_fields.append("discarded")

    return {
        "success": True,
        "conversation_id": conversation_id,
        "updated_fields": updated_fields,
    }


def delete_conversation(
    uid: str,
    arguments: Dict[str, Any],
    auth_context: Optional[ProductAuthorizationContext] = None,
) -> Dict[str, Any]:
    """Delete a conversation, recording its deletion tombstone and cleaning vectors."""
    conversation_id = arguments.get("conversation_id")
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ToolExecutionError("conversation_id is required and must be a string", code=-32602)
    conversation_id = conversation_id.strip()

    try:
        dry_run = parse_mcp_bool(arguments.get("dry_run"), "dry_run", default=False)
    except ValueError as exc:
        raise ToolExecutionError(str(exc), code=-32602) from exc

    conversation = conversations_db.get_conversation(uid, conversation_id)
    if not conversation:
        raise ToolExecutionError("Conversation not found", code=-32001, http_status=404)

    structured = conversation.get("structured") or {}
    if dry_run:
        return {
            "dry_run": True,
            "would_apply": {
                "operation": "delete_conversation",
                "conversation_id": conversation_id,
                "title": structured.get("title"),
                "started_at": _iso(conversation.get("started_at") or conversation.get("created_at")),
                "segment_count": len(conversation.get("transcript_segments") or []),
            },
        }

    conversation_tombstones.record_deletion(uid, conversation_id)
    try:
        delete_conversation_screen_frames(uid, conversation_id)
    except Exception as exc:  # noqa: BLE001 - best-effort frame cleanup on minimal installs
        logger.warning("mcp delete_conversation screen frame cleanup failed id=%s error=%s", conversation_id, type(exc).__name__)
    conversations_db.delete_conversation(uid, conversation_id)
    try:
        delete_vector(uid, conversation_id)
        delete_transcript_chunk_vectors(uid, conversation_id)
    except Exception as exc:  # noqa: BLE001 - best-effort vector cleanup
        logger.warning("mcp delete_conversation vector cleanup failed id=%s error=%s", conversation_id, type(exc).__name__)

    return {"success": True, "conversation_id": conversation_id, "deleted": True}
