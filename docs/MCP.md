# reMIND MCP Server

reMIND ships a built-in [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server over Streamable HTTP so AI assistants and local agents can read, triage, and update your conversations, memories, action items, people, and speaker labels with per-agent permission boundaries.

## Endpoint

- **Streamable HTTP:** `http://localhost:8000/v1/mcp` (or `https://<your-host>/v1/mcp`)
- **Authentication:** `Authorization: Bearer omi_mcp_<token>`
- **Protocol:** Stateless JSON-RPC 2.0 over HTTP POST (`initialize`, `tools/list`, `tools/call`)

## Permission Presets

Create a separate API key for each agent in **Settings -> Developer -> MCP** (or via `POST /v1/mcp/keys`). Tools outside a key's granted scopes are omitted from `tools/list` and fail closed with JSON-RPC `-32003` (`Insufficient scope`) on `tools/call`.

| Preset | Intended Use | Included Capabilities | Excluded |
| --- | --- | --- | --- |
| **Read-only** | Search, Q&A, research assistants | Read conversations, transcripts, memories, tasks, goals, chat, screen activity, people, review queue | All writes, deletes, speaker tagging, voiceprint training |
| **Triage** | Daily assistant / speaker & task organizer | Read + create/edit memories, tasks, conversation titles/overviews, people, and speaker labels (`assign_speaker` without voice training) | Permanent deletes (`*.delete`), `people.cleanup`, `speakers.train` |
| **Full** | Trusted primary assistant | All scopes including permanent deletes, `people.cleanup`, and `speakers.train` | None |
| **Custom** | Least-privilege single-purpose bots | Any non-empty subset of supported scopes | Everything not selected |

## Scope Matrix

| Scope | Tools | Notes |
| --- | --- | --- |
| `conversations.read` | `get_conversations`, `get_conversation_by_id`, `get_conversations_by_ids`, `search_conversations`, `search_transcripts`, `get_deleted_conversations`, `get_daily_summaries`, `process_recent_conversations` | Read-only |
| `conversations.update` | `update_conversation` | Edit title, summary overview, or `discarded` flag |
| `conversations.delete` | `delete_conversation` | Destructive; records deletion tombstone and cleans search vectors |
| `memories.read` | `get_memories`, `search_memories`, `get_user_profile`, `get_x_posts`, `search_x_posts` | Read-only |
| `memories.create` | `create_memory`, `create_memories` | Create facts without granting edit or delete |
| `memories.update` | `edit_memory` | Edit existing facts |
| `memories.delete` | `delete_memory` | Destructive |
| `action_items.read` | `get_action_items`, `search_action_items` | Read-only |
| `action_items.create` | `create_action_item` | Idempotent by normalized description |
| `action_items.update` | `complete_action_item`, `update_action_item` | Complete/reopen or edit due date/description |
| `action_items.delete` | `delete_action_item` | Destructive |
| `people.read` | `get_people` | List saved people and sample utterances |
| `people.create` | `create_person` | Idempotent by normalized name/alias |
| `people.rename` | `rename_person` | Retains previous name as alias |
| `people.cleanup` | `dismiss_person` | Soft-dismiss false-positive people |
| `speakers.assign` | `assign_speaker` | Tag speaker clusters or segments without altering voiceprints |
| `speakers.train` | `assign_speaker` with `use_for_speech_training=true` | Opt-in gate for enrolling audio into speaker voiceprints |
| `review.read` | `get_review_items` | Read-only queue of unassigned speakers and pending tasks |
| `goals.read` | `get_goals` | Read-only |
| `chat.read` | `get_chat_messages` | Read-only |
| `screen_activity.read` | `get_screen_activity` | Read-only |
| `agents.notify` | `POST /v1/external-agents/{id}/ring`, `POST /v1/external-agents/{id}/approval-requests` | Opt-in proactive watch ring & external approval creation (excluded from `Read-only` and `Triage` presets) |

Legacy umbrella scopes (`memories.write`, `action_items.write`) remain supported and expand to their granular `.create`, `.update`, and `.delete` equivalents for backward compatibility with existing OAuth clients and keys.

## Dry-Run Previews

Every mutating tool accepts `"dry_run": true`. When set, the server validates all inputs and permissions, skips write rate-limit charges, performs zero database writes, and returns:

```json
{
  "dry_run": true,
  "would_apply": {
    "operation": "assign_speaker",
    "conversation_id": "...",
    "matched_segment_ids": ["..."],
    "matched_segment_count": 4,
    "is_user": false,
    "person_id": "...",
    "person_name": "Alex",
    "use_for_speech_training": false
  }
}
```

Recommended workflow for triage agents:
1. Call `get_review_items` to list recent unassigned speakers and pending tasks.
2. Call `assign_speaker` (or another write tool) with `dry_run: true` and present the preview to the user.
3. Re-run with `dry_run: false` after confirmation. Keep `use_for_speech_training: false` unless the audio is confirmed clean and the agent holds `speakers.train`.

## Client Configuration

### Claude Code / `.mcp.json`

```json
{
  "mcpServers": {
    "remind": {
      "type": "http",
      "url": "http://localhost:8000/v1/mcp",
      "headers": {
        "Authorization": "Bearer ${REMIND_MCP_TOKEN}"
      }
    }
  }
}
```

### OpenCode (`opencode.json`)

```json
{
  "mcp": {
    "remind": {
      "type": "remote",
      "url": "http://localhost:8000/v1/mcp",
      "headers": {
        "Authorization": "Bearer ${REMIND_MCP_TOKEN}"
      }
    }
  }
}
```

### Multi-Agent Example

Give each agent its own key with only the scopes it needs:
- **Research / Q&A agent:** `Read-only` preset (`conversations.read`, `memories.read`, `action_items.read`, `people.read`, `review.read`, ...)
- **Daily triage agent:** `Triage` preset (can label speakers, create/update tasks and memories, edit titles — cannot delete records or modify voiceprints)
- **Primary assistant:** `Full` preset (paired with agent instructions to run `dry_run: true` and confirm before deletes or `use_for_speech_training: true`)

### Creating Scoped Keys via API

```bash
curl -sS -X POST "http://localhost:8000/v1/mcp/keys" \
  -H "Authorization: Bearer <your-jwt>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "triage-agent",
    "scopes": [
      "conversations.read",
      "conversations.update",
      "memories.read",
      "memories.create",
      "memories.update",
      "action_items.read",
      "action_items.create",
      "action_items.update",
      "people.read",
      "people.create",
      "people.rename",
      "speakers.assign",
      "review.read"
    ]
  }'
```

## Server-Side Approval Queue (Phase 2)

Any MCP API key can optionally require human confirmation for selected mutating scopes via `approval_required_scopes` on `POST /v1/mcp/keys` or `PATCH /v1/mcp/keys/{key_id}/approval-scopes`:

```bash
curl -sS -X POST "http://localhost:8000/v1/mcp/keys" \
  -H "Authorization: Bearer <your-jwt>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "triage-with-approvals",
    "scopes": ["memories.read", "memories.delete", "speakers.assign", "speakers.train"],
    "approval_required_scopes": ["memories.delete", "speakers.train"]
  }'
```

When a key invokes a mutating tool whose scope is listed in `approval_required_scopes` (and `dry_run` is not `true`):
1. The server validates arguments via `dry_run`, performs **zero** live writes, and skips write rate-limit charges.
2. It enqueues a pending proposal in the server-side approval queue (`GET /v1/approvals`) with the exact proposed action and `would_apply` preview, and triggers a proactive watch ring.
3. The MCP tool returns `{"approval_required": true, "approval_id": "...", "status": "pending", "scope": "...", "expires_at": "...", "would_apply": {...}}`.
4. The agent can poll `GET /v1/approvals/{approval_id}` using its MCP key to observe `pending`, `approved`, `denied`, or `expired`.
5. Only the user (via user JWT in the Android phone app **Approvals** sheet, on the Wear OS watch **Allow once** / **Deny** card, or directly via `POST /v1/approvals/{approval_id}/decision`) can resolve pending approvals. `allow_once` re-verifies the MCP key is still active with the required scope and executes the validated mutation atomically once; replays return `409 Conflict`, expired items return `410 Gone`, and `"always"` is rejected (`422`). Direct REST MCP mutation routes (`/v1/mcp/memories`, `/v1/mcp/action-items`, `/v1/mcp/people/*`) also reject scopes listed in `approval_required_scopes` with `403` so callers cannot bypass approval gating.
6. Proactive watch rings (`POST /v1/external-agents/{agent_id}/ring`) and agent-initiated approval requests (`POST /v1/external-agents/{agent_id}/approval-requests`) require either a user JWT or an MCP API key explicitly granted the opt-in `agents.notify` scope (excluded from `Read-only` and `Triage` presets) and are rate-limited (`30/min` by default).
