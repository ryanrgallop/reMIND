"""Unit tests for reMIND granular MCP scopes, presets, dry_run, and triage tools."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from config.mcp_scopes import (
    MCP_DEFAULT_API_KEY_SCOPES,
    MCP_OPT_IN_SCOPES,
    MCP_SCOPE_ALIASES,
    MCP_SCOPE_PRESETS,
    MCP_SUPPORTED_SCOPES,
)
import database.mcp_api_key as mcp_api_key_db
from utils.mcp_memories import McpVerifiedAuth, build_mcp_default_memory_read_context, build_mcp_default_memory_write_context
from utils.mcp_scopes import expand_mcp_scopes, has_any_memory_write_scope, has_mcp_scope, validate_mcp_scopes
from utils.mcp_server import registry, transport
from utils.mcp_server.auth import MCPAuthContext
from utils.mcp_server.handlers import action_items as action_item_handlers
from utils.mcp_server.handlers import memories as memory_handlers
from utils.mcp_server.handlers import other as other_handlers
from utils.mcp_server.handlers import triage as triage_handlers
from utils.mcp_server.metadata import SCOPE_PERMISSION_TEXT


def _auth(scopes):
    return MCPAuthContext(
        uid="uid-1",
        auth_type="legacy_mcp_key",
        scopes=list(scopes),
        app_id="mcp-api",
        key_id="key-1",
        memory_context=build_mcp_default_memory_read_context(
            McpVerifiedAuth(uid="uid-1", app_id="mcp-api", key_id="key-1", scopes=tuple(scopes))
        ),
    )


def _tool_call(name, arguments=None, msg_id=1):
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def _tools_list(msg_id=1):
    return {"jsonrpc": "2.0", "id": msg_id, "method": "tools/list", "params": {}}


def test_presets_and_metadata_cover_all_supported_scopes():
    supported = set(MCP_SUPPORTED_SCOPES)
    for preset_name, preset_scopes in MCP_SCOPE_PRESETS.items():
        assert preset_scopes, preset_name
        assert validate_mcp_scopes(preset_scopes), preset_name
        assert set(preset_scopes).issubset(supported)
    for scope in MCP_SUPPORTED_SCOPES:
        assert scope in SCOPE_PERMISSION_TEXT, f"missing permission text for {scope}"
    for umbrella, expanded in MCP_SCOPE_ALIASES.items():
        assert umbrella in supported
        assert set(expanded).issubset(set(MCP_OPT_IN_SCOPES))
    assert "memories.delete" not in MCP_DEFAULT_API_KEY_SCOPES
    assert "speakers.train" not in MCP_DEFAULT_API_KEY_SCOPES


def test_umbrella_alias_expansion_and_granular_isolation():
    assert expand_mcp_scopes(["memories.write"]) == {
        "memories.write",
        "memories.create",
        "memories.update",
        "memories.delete",
    }
    assert has_mcp_scope(["memories.write"], "memories.write", granular_scope="memories.delete") is True
    assert has_mcp_scope(["memories.create"], "memories.write", granular_scope="memories.create") is True
    assert has_mcp_scope(["memories.create"], "memories.write", granular_scope="memories.delete") is False
    assert has_mcp_scope(["action_items.update"], "action_items.write", granular_scope="action_items.update") is True
    assert has_mcp_scope(["action_items.update"], "action_items.write", granular_scope="action_items.delete") is False


def test_memory_grant_spec_and_context_recognize_granular_memory_writes():
    grant_scopes, default_read, write = mcp_api_key_db._memory_grant_spec(["memories.read", "memories.create"])
    assert grant_scopes == ["memories.read", "memories.write"]
    assert default_read is True
    assert write is True
    assert has_any_memory_write_scope(["memories.update"]) is True
    assert has_any_memory_write_scope(["memories.read"]) is False

    ro_scopes, ro_read, ro_write = mcp_api_key_db._memory_grant_spec(["memories.read"])
    assert ro_scopes == ["memories.read"]
    assert ro_read is True
    assert ro_write is False

    ctx = build_mcp_default_memory_write_context(
        McpVerifiedAuth(uid="uid-1", app_id="mcp-api", key_id="key-1", scopes=("memories.create",))
    )
    assert ctx.scopes == ("memories.write",)


def test_tools_list_filters_strictly_by_preset():
    ro_tools = {t["name"] for t in transport.handle_mcp_message(_auth(MCP_SCOPE_PRESETS["read_only"]), _tools_list())["result"]["tools"]}
    assert "get_conversations" in ro_tools
    assert "get_review_items" in ro_tools
    for mutating in (
        "create_memory",
        "edit_memory",
        "delete_memory",
        "create_action_item",
        "delete_action_item",
        "create_person",
        "rename_person",
        "dismiss_person",
        "assign_speaker",
        "update_conversation",
        "delete_conversation",
    ):
        assert mutating not in ro_tools

    triage_tools = {t["name"] for t in transport.handle_mcp_message(_auth(MCP_SCOPE_PRESETS["triage"]), _tools_list())["result"]["tools"]}
    for allowed in (
        "create_memory",
        "edit_memory",
        "create_action_item",
        "update_action_item",
        "complete_action_item",
        "create_person",
        "rename_person",
        "assign_speaker",
        "update_conversation",
        "get_review_items",
    ):
        assert allowed in triage_tools
    for forbidden in ("delete_memory", "delete_action_item", "delete_conversation", "dismiss_person"):
        assert forbidden not in triage_tools

    full_tools = {t["name"] for t in transport.handle_mcp_message(_auth(MCP_SCOPE_PRESETS["full"]), _tools_list())["result"]["tools"]}
    for expected in ("delete_memory", "delete_action_item", "delete_conversation", "dismiss_person", "assign_speaker"):
        assert expected in full_tools


def test_granular_delete_denied_with_least_privilege_scope_hint():
    auth = _auth(MCP_SCOPE_PRESETS["triage"])
    resp = transport.handle_mcp_message(auth, _tool_call("delete_memory", {"memory_id": "m1"}))
    assert resp["error"]["code"] == -32003
    assert "memories.delete" in resp["error"]["message"]
    assert "memories.delete" in resp["error"]["data"]["_meta"]["mcp/www_authenticate"]


def test_assign_speaker_training_requires_speakers_train_scope(monkeypatch):
    monkeypatch.setattr(transport, "enforce_daily_cap", lambda _uid: None)
    called = []
    monkeypatch.setattr(triage_handlers, "commit_manual_assignment", lambda *a, **kw: called.append((a, kw)))

    triage_auth = _auth(["speakers.assign"])
    denied = transport.handle_mcp_message(
        triage_auth,
        _tool_call(
            "assign_speaker",
            {"conversation_id": "c1", "speaker_id": 1, "person_id": "p1", "use_for_speech_training": True},
        ),
    )
    assert denied["error"]["code"] == -32003
    assert "speakers.train" in denied["error"]["message"]
    assert 'scope="speakers.train"' in denied["error"]["data"]["_meta"]["mcp/www_authenticate"]
    assert called == []


def test_dry_run_skips_write_rate_limit_and_writes(monkeypatch):
    auth = _auth(["memories.create", "action_items.delete"])
    req = transport.McpRequestContext(auth_context=auth)
    assert transport._write_rate_policy(auth, _tool_call("create_memory", {"content": "fact", "dry_run": True}), req) is None
    assert transport._write_rate_policy(auth, _tool_call("create_memory", {"content": "fact", "dry_run": False}), req) == "memories:create"
    assert transport._write_rate_policy(auth, _tool_call("delete_action_item", {"action_item_id": "a1", "dry_run": True}), req) is None
    assert transport._write_rate_policy(auth, _tool_call("delete_action_item", {"action_item_id": "a1"}), req) == "action_items:write"

    monkeypatch.setattr(memory_handlers, "_require_memory_write_grant", lambda *_a, **_kw: None)
    create_mock = MagicMock()
    monkeypatch.setattr(memory_handlers, "_create_one_memory", create_mock)
    preview = memory_handlers.create_memory("uid-1", {"content": "Likes espresso", "category": "interesting", "dry_run": True}, auth.memory_context)
    assert preview["dry_run"] is True
    assert preview["would_apply"]["operation"] == "create_memory"
    assert preview["would_apply"]["category"] == "interesting"
    create_mock.assert_not_called()

    batch_preview = memory_handlers.create_memories(
        "uid-1",
        {"items": [{"content": "Fact A"}, {"content": "Fact A"}], "dry_run": True},
        auth.memory_context,
    )
    assert batch_preview["dry_run"] is True
    assert [i["status"] for i in batch_preview["would_apply"]["items"]] == ["would_create", "duplicate"]

    edit_preview = memory_handlers.edit_memory("uid-1", {"memory_id": "m1", "content": "Updated", "dry_run": True}, auth.memory_context)
    assert edit_preview["dry_run"] is True
    assert edit_preview["would_apply"] == {"operation": "edit_memory", "memory_id": "m1", "content": "Updated"}

    del_preview = memory_handlers.delete_memory("uid-1", {"memory_id": "m1", "dry_run": True}, auth.memory_context)
    assert del_preview["dry_run"] is True
    assert del_preview["would_apply"] == {"operation": "delete_memory", "memory_id": "m1"}


def test_action_items_and_people_dry_run(monkeypatch):
    monkeypatch.setattr(
        action_item_handlers.mcp_action_items,
        "_require_unlocked",
        lambda uid, aid: {"id": aid, "description": "Call lender", "completed": False},
    )
    delete_mock = MagicMock()
    monkeypatch.setattr(action_item_handlers.mcp_action_items, "delete_action_item", delete_mock)

    res = action_item_handlers.create_action_item("uid-1", {"description": "Send docs", "due_at": "2026-12-30", "dry_run": True})
    assert res["dry_run"] is True
    assert res["would_apply"]["description"] == "Send docs"

    res_done = action_item_handlers.complete_action_item("uid-1", {"action_item_id": "a1", "dry_run": True})
    assert res_done["dry_run"] is True
    assert res_done["would_apply"]["previous_completed"] is False

    res_upd = action_item_handlers.update_action_item("uid-1", {"action_item_id": "a1", "description": "Call CPA", "dry_run": True})
    assert res_upd["dry_run"] is True
    assert res_upd["would_apply"]["changes"]["description"] == "Call CPA"

    res_del = action_item_handlers.delete_action_item("uid-1", {"action_item_id": "a1", "dry_run": True})
    assert res_del["dry_run"] is True
    delete_mock.assert_not_called()

    monkeypatch.setattr(other_handlers.users_db, "get_person", lambda uid, pid: {"id": pid, "name": "Alex"})
    rename_mock = MagicMock()
    monkeypatch.setattr(other_handlers.users_db, "update_person", rename_mock)
    dismiss_mock = MagicMock()
    monkeypatch.setattr(other_handlers.users_db, "dismiss_person", dismiss_mock)

    r_ren = other_handlers.rename_person("uid-1", {"person_id": "p1", "name": "Alexander", "dry_run": True})
    assert r_ren["dry_run"] is True
    assert r_ren["would_apply"]["previous_name"] == "Alex"
    rename_mock.assert_not_called()

    r_dis = other_handlers.dismiss_person("uid-1", {"person_id": "p1", "dry_run": True})
    assert r_dis["dry_run"] is True
    dismiss_mock.assert_not_called()


def test_triage_tools_end_to_end(monkeypatch):
    # 1. get_review_items (purely read-only)
    conv = {
        "id": "conv-1",
        "started_at": datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc),
        "structured": {"title": "Morning check-in", "overview": "Discussed schedule"},
        "discarded": False,
        "transcript_segments": [
            {"id": "s1", "speaker_id": 0, "is_user": True, "text": "Hey there", "start": 0.0, "end": 2.0},
            {"id": "s2", "speaker_id": 1, "is_user": False, "person_id": None, "text": "Sounds good to me", "start": 2.5, "end": 6.5},
            {"id": "s3", "speaker_id": 1, "is_user": False, "person_id": None, "text": "See you at five", "start": 7.0, "end": 10.0},
        ],
    }
    monkeypatch.setattr(triage_handlers.conversations_db, "get_conversations", lambda uid, **kw: [conv])
    review = triage_handlers.get_review_items("uid-1", {"kinds": ["unassigned_speakers"], "days": 7, "limit": 10})
    assert len(review["unassigned_speakers"]) == 1
    cluster = review["unassigned_speakers"][0]
    assert cluster["conversation_id"] == "conv-1"
    assert cluster["speaker_id"] == 1
    assert cluster["segment_ids"] == ["s2", "s3"]
    assert cluster["speech_seconds"] == 7.0

    # 2. create_person (dry_run, create, idempotent existing)
    created_people = {}
    monkeypatch.setattr(triage_handlers.users_db, "get_person_by_name", lambda uid, name: created_people.get(name.lower()))
    monkeypatch.setattr(triage_handlers.users_db, "create_person", lambda uid, data: created_people.setdefault(data["name"].lower(), data))

    dry_p = triage_handlers.create_person("uid-1", {"name": "Jordan", "dry_run": True})
    assert dry_p["dry_run"] is True
    assert created_people == {}

    new_p = triage_handlers.create_person("uid-1", {"name": "Jordan"})
    assert new_p["created"] is True
    pid = new_p["person"]["id"]

    dup_p = triage_handlers.create_person("uid-1", {"name": "Jordan"})
    assert dup_p["created"] is False
    assert dup_p["already_exists"] is True
    assert dup_p["person"]["id"] == pid

    # 3. assign_speaker (dry_run + default no-train + explicit train)
    monkeypatch.setattr(triage_handlers.conversations_db, "get_conversation", lambda uid, cid: conv if cid == "conv-1" else None)
    monkeypatch.setattr(triage_handlers.users_db, "get_person", lambda uid, p: {"id": p, "name": "Jordan"} if p == pid else None)

    dry_a = triage_handlers.assign_speaker("uid-1", {"conversation_id": "conv-1", "speaker_id": 1, "person_id": pid, "dry_run": True})
    assert dry_a["dry_run"] is True
    assert dry_a["would_apply"]["matched_segment_ids"] == ["s2", "s3"]
    assert dry_a["would_apply"]["use_for_speech_training"] is False

    captured_assign = []

    def fake_commit(uid, cid, **kw):
        captured_assign.append(kw)
        if kw.get("use_for_speech_training") and kw.get("background_tasks"):
            kw["background_tasks"].add_task(lambda: None)
        return conv, ["s2", "s3"], [], {}

    monkeypatch.setattr(triage_handlers, "commit_manual_assignment", fake_commit)
    monkeypatch.setattr(triage_handlers, "submit_with_context", lambda _ex, fn, *a, **kw: fn(*a, **kw))

    res_no_train = triage_handlers.assign_speaker("uid-1", {"conversation_id": "conv-1", "speaker_id": 1, "person_id": pid})
    assert res_no_train["use_for_speech_training"] is False
    assert res_no_train["learning_scheduled"] is False
    assert captured_assign[-1]["use_for_speech_training"] is False

    res_train = triage_handlers.assign_speaker(
        "uid-1",
        {"conversation_id": "conv-1", "speaker_id": 1, "person_id": pid, "use_for_speech_training": True},
    )
    assert res_train["use_for_speech_training"] is True
    assert res_train["learning_scheduled"] is True

    # 4. update_conversation (dry_run + write)
    title_mock = MagicMock()
    summary_mock = MagicMock(return_value="ok")
    update_mock = MagicMock(return_value=True)
    monkeypatch.setattr(triage_handlers.conversations_db, "update_conversation_title", title_mock)
    monkeypatch.setattr(triage_handlers.conversations_db, "update_conversation_summary", summary_mock)
    monkeypatch.setattr(triage_handlers.conversations_db, "update_conversation", update_mock)

    dry_u = triage_handlers.update_conversation("uid-1", {"conversation_id": "conv-1", "title": "Renamed", "dry_run": True})
    assert dry_u["dry_run"] is True
    title_mock.assert_not_called()

    res_u = triage_handlers.update_conversation("uid-1", {"conversation_id": "conv-1", "title": "Renamed", "discarded": True})
    assert res_u["updated_fields"] == ["title", "discarded"]
    title_mock.assert_called_once_with("uid-1", "conv-1", "Renamed")
    update_mock.assert_called_once_with("uid-1", "conv-1", {"discarded": True})

    # 5. delete_conversation (dry_run + write)
    tombstone_mock = MagicMock()
    delete_conv_mock = MagicMock()
    monkeypatch.setattr(triage_handlers.conversation_tombstones, "record_deletion", tombstone_mock)
    monkeypatch.setattr(triage_handlers, "delete_conversation_screen_frames", MagicMock())
    monkeypatch.setattr(triage_handlers.conversations_db, "delete_conversation", delete_conv_mock)
    monkeypatch.setattr(triage_handlers, "delete_vector", MagicMock())
    monkeypatch.setattr(triage_handlers, "delete_transcript_chunk_vectors", MagicMock())

    dry_d = triage_handlers.delete_conversation("uid-1", {"conversation_id": "conv-1", "dry_run": True})
    assert dry_d["dry_run"] is True
    tombstone_mock.assert_not_called()
    delete_conv_mock.assert_not_called()

    res_d = triage_handlers.delete_conversation("uid-1", {"conversation_id": "conv-1"})
    assert res_d["deleted"] is True
    tombstone_mock.assert_called_once_with("uid-1", "conv-1")
    delete_conv_mock.assert_called_once_with("uid-1", "conv-1")
