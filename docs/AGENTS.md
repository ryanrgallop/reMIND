# External Agents

reMIND lets you route Ask-Agent chat and voice turns to external AI agent runtimes while keeping reMIND as your local audio capture, memory, history, and voice surface.

Two adapters are supported out of the box:

- **`openai`**: Works with any OpenAI-compatible SSE `/v1/chat/completions` server (Hermes API server, OpenWebUI, LangGraph, LiteLLM, n8n, Ollama).
- **`remind_agent`**: Speaks the open **reMIND Agent Contract** (`GET /agent.json`, `POST /turns`, `POST /tts/speak`) for harnesses that want live capability discovery, canonical multi-turn threads, tool/status streaming, portraits, and native voice pass-through.

Built-in reMIND chat remains available at all times and is untouched when no external agent is selected or configured as default.

## Single-Source-of-Truth Model

reMIND deliberately avoids duplicating configuration across two systems:

| Concern | Single Source of Truth | Where It Lives |
| --- | --- | --- |
| **Memory & data permissions** | Scoped MCP API keys (`/v1/mcp`) | `POST /v1/mcp/keys` ([docs/MCP.md](MCP.md)) |
| **Runtime agent features** | Live `GET /agent.json` manifest (cached in memory, 60 s TTL) | Your agent server |
| **Agent connection & overrides** | Encrypted server-side registry (`users/{uid}/external_agents/{id}`) | reMIND backend (Kor / Postgres) |

1. **Data access stays in MCP.** Give each external agent its own scoped MCP key (`Read-only`, `Triage`, `Full`, or `Custom`) from [docs/MCP.md](MCP.md). External agent registrations store only endpoint connection settings, never data scopes.
2. **Capabilities are discovered live.** For `remind_agent` entries, `omi-backend` fetches `GET /agent.json` on demand and caches the parsed capabilities in memory (60 s for valid manifests, 10 s on discovery errors; force-refresh with `?refresh=true` or `POST /v1/external-agents/{agent_id}/test`). Capability flags are never persisted as stale database columns.
3. **Credentials stay encrypted on the server.** Optional `auth_header` values are encrypted at rest using per-user AES-256-GCM keys derived via HKDF-SHA256 from `ENCRYPTION_SECRET`. API responses expose only `has_auth_header: true|false`, and error messages scrub credentials and internal URLs before reaching clients.

## Server-Side Registry API

All endpoints require a standard reMIND Bearer JWT (`Authorization: Bearer <token>`).

| Method & Path | Purpose |
| --- | --- |
| `GET /v1/external-agents?refresh=false` | List registered agents with live-discovered metadata and effective avatar/voice fields |
| `POST /v1/external-agents` | Register an external agent (`201 Created`) |
| `GET /v1/external-agents/{agent_id}?refresh=false` | Fetch a single agent with discovered metadata |
| `PATCH /v1/external-agents/{agent_id}` | Update fields, rotate `auth_header`, or pass `clear_auth_header: true` |
| `DELETE /v1/external-agents/{agent_id}` | Delete an agent and evict its caches (`204 No Content`) |
| `POST /v1/external-agents/{agent_id}/test` | Bypass cache, probe `/agent.json` (or `/v1/models` for `openai`), and return latency + discovered features |
| `GET /v1/external-agents/{agent_id}/avatar` | Fetch and cache a watch-safe 240x240 PNG thumbnail (forwards `auth_header` only on same-origin avatar URLs) |
| `POST /v1/external-agents/{agent_id}/voice-turn` | Transcribe an audio clip, run an Option A turn, and synthesize reply audio via 3-step TTS (SSE or JSON) |
| `GET /v1/external-agents/{agent_id}/voice-audio/{audio_id}` | Fetch synthesized audio bytes produced by `/voice-turn` (300 s cache TTL) |
| `POST /v1/external-agents/{agent_id}/approval-requests` | Enqueue an out-of-band external agent approval request (accepts user JWT or MCP API key) and ring the watch |
| `POST /v1/external-agents/{agent_id}/ring` | Send a proactive agent call/ring (`completed_work`, `callback_ready`, `approval_pending`, or `alert`, optional `speak: true` server-side TTS; accepts user JWT or MCP API key) |
| `GET /v1/approvals` | List approval requests (`?status=pending|approved|denied|expired|failed`) |
| `GET /v1/approvals/watch-inbox` | Fetch pending approvals and pending proactive rings for the phone and Wear OS companion bridge |
| `GET /v1/approvals/watch-inbox/stream` | Server-Sent Events stream pushing live `inbox` snapshots whenever a proactive ring or approval changes (zero-FCM delivery) |
| `POST /v1/approvals/{approval_id}/decision` | Resolve a pending approval with `allow_once` or `deny` (user JWT only; executes gated MCP mutation or delivers agent callback) |
| `POST /v1/agent-rings/{ring_id}/ack` | Mark a proactive watch ring as `acked` or `dismissed` |

### Registration Payload Fields

```json
{
  "name": "My Agent",
  "adapter": "remind_agent",
  "endpoint_url": "http://host.docker.internal:8765",
  "auth_header": "Bearer your-agent-token",
  "model": null,
  "is_default": false,
  "thread_mode": "main",
  "avatar_override_url": null,
  "voice_override_id": null
}
```

- `adapter`: `"openai"` or `"remind_agent"` (default `"openai"`).
- `endpoint_url`: `http://` or `https://` URL without embedded `user:pass@` credentials.
- `auth_header`: Either a raw `Authorization` value (`Bearer <token>`) or an explicit header pair (`X-API-Key: <token>`).
- `is_default`: At most one agent per user is marked default; setting `true` clears `is_default` on other agents for that user.
- `thread_mode`: `"main"`, `"dedicated"`, or `"new"` (default `"main"`).
- `avatar_override_url` / `voice_override_id`: Optional user overrides that take precedence over values discovered from `GET /agent.json`.

> **Docker networking note:** Because `omi-backend` runs inside Docker, `127.0.0.1` inside `endpoint_url` points to the `omi-backend` container itself. For an agent running on the Docker host, use `http://host.docker.internal:<port>` on Docker Desktop / Colima, or your host LAN IP / shared Compose service name on Linux.

## Generic OpenAI-Compatible SSE Setup (`adapter: "openai"`)

Use `adapter: "openai"` to connect any server exposing an OpenAI-compatible chat completions endpoint.

### URL & Request Behavior

- **Chat endpoint resolution:** `endpoint_url` can be a base URL (`http://host:port` -> `/v1/chat/completions`), a `/v1` base (`http://host:port/v1` -> `/v1/chat/completions`), or a full `/chat/completions` URL.
- **Health probe (`POST /test`):** Probes `/v1/models` (or `/models` matching the resolved path).
- **Outbound request:** Sends `POST` with `stream: true`, `messages` (including up to 20 recent mirrored turns from reMIND's session when `thread_mode != "new"` so stateless servers retain context), optional `model`, and `user`. Also sets `X-Session-Id` (set to `external_thread_id` or `chat_session_id`) and `X-User-Id`.
- **Streaming & fallback:** Parses standard SSE `choices[0].delta.content`, streams `reasoning_content` as thinking status and `tool_calls` names as tool status, and accepts non-streaming `application/json` responses as a fallback.
- **Thread ID propagation:** Reads `X-External-Thread-Id`, `X-Thread-Id`, `X-Conversation-Id`, or `X-Session-Id` response headers (or matching JSON body keys) and stores the thread ID on the mirrored session.

### Provider Examples

Register any of these via `POST /v1/external-agents`:

#### Hermes API Server

```json
{
  "name": "Hermes",
  "adapter": "openai",
  "endpoint_url": "http://host.docker.internal:8642/v1",
  "auth_header": "Bearer <hermes-api-key>",
  "model": "hermes-agent",
  "thread_mode": "main"
}
```

#### OpenWebUI

```json
{
  "name": "OpenWebUI",
  "adapter": "openai",
  "endpoint_url": "http://host.docker.internal:3000/api",
  "auth_header": "Bearer <openwebui-api-key>",
  "model": "your-workspace-model",
  "thread_mode": "dedicated"
}
```

If your OpenWebUI deployment exposes `/api/chat/completions` directly rather than `/v1/chat/completions`, pass the full URL `http://host.docker.internal:3000/api/chat/completions` as `endpoint_url`.

#### LangGraph (OpenAI-Compatible Gateway / Proxy)

```json
{
  "name": "LangGraph Assistant",
  "adapter": "openai",
  "endpoint_url": "http://host.docker.internal:8123/v1",
  "auth_header": "X-Api-Key: <langgraph-key>",
  "model": "assistant-graph",
  "thread_mode": "main"
}
```

#### LiteLLM Proxy

```json
{
  "name": "LiteLLM",
  "adapter": "openai",
  "endpoint_url": "http://host.docker.internal:4000/v1",
  "auth_header": "Bearer sk-litellm-virtual-key",
  "model": "agent-alias",
  "thread_mode": "dedicated"
}
```

#### n8n (OpenAI-Compatible Webhook Workflow)

Point `endpoint_url` at an n8n Webhook node that accepts OpenAI `messages` JSON and responds with either SSE chunks or a single JSON `chat.completion` object:

```json
{
  "name": "n8n Workflow",
  "adapter": "openai",
  "endpoint_url": "https://n8n.example.com/webhook/remind-agent/chat/completions",
  "auth_header": "X-Webhook-Token: <shared-secret>",
  "thread_mode": "dedicated"
}
```

#### Ollama

```json
{
  "name": "Ollama Qwen",
  "adapter": "openai",
  "endpoint_url": "http://host.docker.internal:11434/v1",
  "model": "qwen3:32b",
  "thread_mode": "dedicated"
}
```

## The reMIND Agent Contract (`adapter: "remind_agent"`)

Build a thin HTTP adapter speaking three endpoints when you want your agent harness to expose canonical threads, rich status/tool updates, avatars, and native voice synthesis.

All endpoints receive the agent's configured `auth_header` (if set). Redirects are disabled on manifest, turn, and TTS requests.

### 1. `GET /agent.json`

Returns capability metadata and optional display/voice defaults (max 256 KiB):

```json
{
  "display_name": "Research Agent",
  "avatar_url": "/avatar.png",
  "voice_id": "af_heart",
  "capabilities": {
    "chat": true,
    "streaming": true,
    "native_tts": true,
    "threads": true,
    "approvals": false
  }
}
```

- `avatar_url` may be relative to `endpoint_url` (resolved server-side) or an absolute `http(s)://` URL.
- `capabilities` may be a boolean map (shown above), a string list (e.g. `["streaming", "native_tts", "threads"]`), or top-level boolean keys.
- If `GET /agent.json` is unreachable or returns non-200, reMIND degrades safely to baseline `chat=true, streaming=false, native_tts=false` with `source="fallback"` and retries after 10 s.

### 2. `POST /turns`

Runs a single user turn and streams SSE events (or returns a single JSON object when `Content-Type: application/json`).

#### Request

Headers:
- `Content-Type: application/json`
- `Accept: text/event-stream, application/json`
- `X-Session-Id: <reMIND chat_session_id>`
- Configured `auth_header` (if set)

JSON body:

```json
{
  "prompt": "What did Alex ask me to send over yesterday?",
  "thread_mode": "main",
  "session_id": "2c8a7c7a-...",
  "external_thread_id": "thread-main",
  "metadata": {
    "uid": "user-id",
    "agent_id": "agent-id",
    "chat_session_id": "2c8a7c7a-...",
    "platform": "android"
  }
}
```

`external_thread_id` is omitted on the first turn of a session and whenever `thread_mode` is `"new"`.

#### SSE Response (`Content-Type: text/event-stream`)

You may also return `X-External-Thread-Id` (or `X-Thread-Id`) as an HTTP response header. Supported SSE event types:

| `event:` | JSON `data:` fields | Meaning |
| --- | --- | --- |
| `status` | `{"text": "Checking memories...", "external_thread_id": "..."}` | Intermediate thinking or status line |
| `tool` | `{"name": "search_memories", "status": "running", "text": "Searching memories"}` | Tool invocation progress |
| `approval_request` | `{"approval_id": "ext-42", "title": "Send invite", "summary": "...", "action_type": "calendar_invite", "arguments": {}, "callback_url": "/approvals/ext-42/decision"}` | Enqueues a pending server-side approval shown in the phone app (`Approvals` sheet) and rings the Wear OS watch |
| `delta` | `{"text": "Alex asked you to "}` | Incremental reply text chunk (also accepts `delta` or `content`) |
| `done` | `{"text": "<full reply>", "external_thread_id": "thread-main", "finish_reason": "stop"}` | Final event; if `text` is omitted, reMIND joins prior `delta` chunks |
| `error` | `{"code": "upstream_error", "message": "...", "retryable": false}` | Terminal failure (`code: "timeout"` and `"cancelled"` map to typed errors) |
| `cancelled` | `{}` | Upstream cancelled the turn |
| `ping` / `heartbeat` / `keepalive` | `{}` | Keep-alive frame (ignored) |

#### JSON Fallback Response (`Content-Type: application/json`)

```json
{
  "text": "Alex asked you to send the updated floor plan.",
  "external_thread_id": "thread-main",
  "finish_reason": "stop"
}
```

### 3. `POST /tts/speak` (Optional Native TTS)

Called only when `GET /agent.json` advertises `native_tts: true`.

#### Request

```json
{
  "text": "Alex asked you to send the updated floor plan.",
  "voice_id": "af_heart"
}
```

`voice_id` is omitted when neither a per-turn override, `voice_override_id`, nor manifest `voice_id` is set.

#### Response

- **`200 OK`** with `Content-Type: audio/wav`, `audio/mpeg`, `audio/ogg`, or `application/octet-stream` and raw audio bytes (up to 15 MiB).
- **`204 No Content`, `404 Not Found`, or `501 Not Implemented`**: Tells reMIND that native TTS is unavailable for this request and triggers automatic fallback to reMIND TTS.

### 4. `POST /approvals/{approval_id}/decision` (Optional Approval Callbacks)

When an agent advertises `capabilities.approvals: true` and emits an `approval_request` SSE event (or calls `POST /v1/external-agents/{agent_id}/approval-requests`), reMIND queues the proposed action and buzzes the user's watch Codec screen. Once the user taps **Allow once** or **Deny** (never "Always" from the watch), `omi-backend` posts the decision to `callback_url` (or `{endpoint_url}/approvals/{approval_id}/decision` by default, attaching `auth_header` only on same-origin callback URLs):

```json
{
  "approval_id": "ext-42",
  "remind_approval_id": "c7a1e8f0-...",
  "decision": "allow_once",
  "decided_via": "watch"
}
```

### 5. Proactive Agent-to-Phone & Watch Ring (`POST /v1/external-agents/{agent_id}/ring`)

Agents can proactively call the user's phone and wrist Codec screen when background work finishes (`completed_work` or `callback_ready`), an urgent alert hits (`alert`), or confirmation is needed (`approval_pending`). Authenticated with either a user JWT or an `omi_mcp_...` API key explicitly granted the opt-in `agents.notify` scope (rate-limited to `30/min` per user by default):

```json
{
  "reason": "callback_ready",
  "title": "Digest Ready",
  "message": "Summarized 4 calls from this afternoon.",
  "priority": "normal",
  "speak": true
}
```

- Set `"speak": true` (with optional `"voice_id"` and `"response_format": "mp3"|"wav"`) to have `omi-backend` synthesize `reply_text` (or `message`) through the agent's 3-step TTS pipeline and attach a server-relative `audio_url` automatically. If TTS fails transiently, the ring is still delivered as text.
- On self-hosted Android installs without Firebase/FCM, the phone companion maintains a lightweight SSE listener (`GET /v1/approvals/watch-inbox/stream`) that wakes both the phone (incoming-call notification with **Answer** / **Later**) and the paired Wear OS watch within a second. Answering on either device silences the other, plays the synthesized voice clip, and opens live hands-free voice chat.
- When `audio_url` is supplied manually, it must be a server-relative `/v1/external-agents/{agent_id}/voice-audio/{audio_id}` path matching the target agent; external URLs are rejected (`422`) so client Bearer tokens are never sent off-origin.

Approval **decisions** (`POST /v1/approvals/{approval_id}/decision`) strictly require a user JWT and reject MCP API keys so an external agent can never approve its own requests. Interactive **Allow once** / **Deny** approval cards are available in both the Android phone app (pending pill in the Chat header and **Settings -> Approvals**, with expandable arguments/preview and optional decision notes) and the Wear OS watch, plus REST API fallback for headless callers.

## Option A Thread Model & Chat/Voice Routing

reMIND uses **Option A (harness-canonical thread + local mirror)** so your external agent runtime owns its real conversation state while reMIND maintains fast local history:

1. On every external agent turn, `omi-backend` passes `thread_mode` (`main`, `dedicated`, or `new`) and the session's stored `external_thread_id` (omitted for `new`) to the adapter.
2. When the agent returns `external_thread_id` (in response headers, `done` frame, or JSON payload), reMIND updates the mirrored `chat_session` and both mirrored `messages` (human + AI) with `external_agent_id` and `external_thread_id`.
3. Subsequent turns in `main` or `dedicated` mode pass that `external_thread_id` back to the harness. For `openai` adapters, reMIND also loads up to 20 recent mirrored messages from the session so stateless servers keep multi-turn context.

### Thread Modes

| Mode | Behavior |
| --- | --- |
| `main` | Reuses the user's primary mirrored session and harness thread for that agent across surfaces (phone, watch, API). |
| `dedicated` | Binds each `chat_session_id` to its own `external_thread_id` on the harness. |
| `new` | Creates a fresh mirrored session and omits `external_thread_id` so the harness starts a new thread. |

### Routing Precedence on `/v2/messages` and `/v2/voice-messages`

Both `POST /v2/messages` (query params or JSON body) and `POST /v2/voice-messages` (query params or multipart form fields) accept optional `external_agent_id` and `thread_mode`:

1. `external_agent_id` is one of `builtin`, `built_in`, `built-in`, `remind`, `omi`, `none` -> forces built-in reMIND chat.
2. Explicit `external_agent_id` -> routes to that registered external agent (`404` if not found).
3. `plugin_id` or `app_id` is set -> routes to the built-in/app chat path.
4. `chat_session_id` already belongs to an `external_agent_id` -> continues routing to that external agent.
5. User has an external agent with `is_default: true` -> routes to that default external agent.
6. Otherwise -> routes to built-in reMIND chat.

### Voice Turn Endpoint (`POST /v1/external-agents/{agent_id}/voice-turn`)

Accepts an audio clip (`multipart/form-data` field `file`/`audio`/`files`, or raw request body in WAV, Ogg/Opus, WebM, or `encoding=linear16` PCM), transcribes it through reMIND's configured STT service, runs an Option A turn against the agent, and synthesizes the reply through 3-step TTS.

Optional query or form parameters:
- `stream`: `true` (or `Accept: text/event-stream`) returns SSE events (`transcript`, `status`, `tool`, `delta`, `audio`, `delegated`, `done`, `error`); `false` (default when `Accept` is JSON) returns a single JSON object.
- `include_audio`: `true` (default) embeds `audio_base64` alongside `audio_url`; `false` returns only `audio_url` (fetchable via `GET /v1/external-agents/{agent_id}/voice-audio/{audio_id}`).
- `frontdesk`: optional boolean override for the opt-in voice triage front-desk (`live` vs immediate background `delegate`).
- `detach_after_seconds`: seconds to wait for the first text `delta` before detaching the still-running turn to a background job that pre-synthesizes a `callback_ready` ring (`0` disables auto-detach; once text begins streaming, the reply finishes live instead of cutting off mid-sentence).
- `thread_mode`, `chat_session_id`, `language`, `voice_id`, `response_format` (`mp3` or `wav`, default `mp3`), `encoding`, `sample_rate`, `channels`.

The Flutter phone app also exposes a **Phone Voice Mode** sheet (waveform button in the Chat header for both built-in `reMIND` and external agents) with hands-free `AUTO` continuous calls, `HOLD` walkie-talkie mode, inline SSE MP3 playback, background detach, and an in-sheet callback banner.

## 3-Step Per-Agent Voice (TTS) Resolution

Whenever reMIND synthesizes spoken audio for an external agent reply (`backend/utils/external_agents/voice.py`), it walks three steps in order and reports the winning step in `tts_source` and `tts_voice_id`:

1. **`adapter_native` (Adapter Pass-Through):** If `discovered.native_tts` is `true`, calls `POST /tts/speak` on the agent with the resolved `voice_id` (per-turn `voice_id` -> agent `voice_override_id` -> manifest `discovered.voice_id`). If the agent returns `204`/`404`/`501` or errors, reMIND logs a warning and falls through to Step 2.
2. **`remind_agent_voice` (reMIND TTS with Agent Voice):** If an agent voice ID was resolved (`voice_override` / `voice_override_id` / `discovered.voice_id`), synthesizes via reMIND's configured TTS backend: external OpenAI-compatible `/v1/audio/speech` when `OMI_TTS_SPEECH_URL` (or `TTS_EXTERNAL_URL` with `TTS_MODE=external`) is set, otherwise bundled Kokoro TTS in `speech` (`OMI_GEMINI_TTS_URL`). If synthesis fails for that voice, falls through to Step 3.
3. **`remind_default_voice` (reMIND Global Default):** Synthesizes via reMIND's TTS backend using the global default voice (`TTS_EXTERNAL_VOICE` for external speech endpoints, the user's saved assistant voice preference, or the built-in default Kokoro voice).

## Self-Testing with `scripts/mock-agent-server.py`

The repository includes a zero-dependency stdlib reference server implementing both the reMIND Agent Contract and OpenAI-compatible SSE chat completions.

### 1. Start the Mock Server

```bash
python3 scripts/mock-agent-server.py --port 8765 --auth-token dev-secret
```

Useful flags:
- `--no-native-tts`: Advertises `native_tts: false` and returns `501` on `POST /tts/speak` so you can verify Step 2 (`remind_agent_voice`) and Step 3 (`remind_default_voice`) fallback.
- `--enable-approvals`: Advertises `capabilities.approvals: true`, emits an `approval_request` SSE event whenever a prompt contains `"approve"`, and accepts decision callbacks at `POST /approvals/{approval_id}/decision` (inspect recorded callbacks via `GET /approvals`).
- `--voice-id af_heart`: Sets the manifest `voice_id` (any Kokoro voice ID such as `af_heart`, `am_michael`, `am_puck`, or `af_kore`).
- `--name "Lab Agent"`: Customizes `display_name` in `/agent.json`.
- `--auth-header "X-Agent-Key: secret"`: Tests custom header authentication instead of `Authorization: Bearer`.

### 2. Register, Test, Chat, and Run a Voice Turn

Assuming your stack is running on `http://127.0.0.1:8000` and `$TOKEN` holds a native-auth JWT from `POST /v1/auth/login` (or `/v1/auth/register`):

```bash
# Register the mock agent (use host.docker.internal so omi-backend reaches the host)
AGENT_ID=$(curl -fsS -X POST "http://127.0.0.1:8000/v1/external-agents" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Mock Reference Agent",
    "adapter": "remind_agent",
    "endpoint_url": "http://host.docker.internal:8765",
    "auth_header": "Bearer dev-secret",
    "thread_mode": "main"
  }' | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")

# Probe live discovery and latency
curl -fsS -X POST "http://127.0.0.1:8000/v1/external-agents/$AGENT_ID/test" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# Fetch watch-safe 240x240 PNG thumbnail
curl -fsS "http://127.0.0.1:8000/v1/external-agents/$AGENT_ID/avatar" \
  -H "Authorization: Bearer $TOKEN" -o /tmp/mock-agent-avatar.png

# Turn 1 and Turn 2 via /v2/messages (verifies Option A thread continuity)
curl -fsSN -X POST "http://127.0.0.1:8000/v2/messages" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"text\":\"First check-in\",\"external_agent_id\":\"$AGENT_ID\"}"

curl -fsSN -X POST "http://127.0.0.1:8000/v2/messages" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"text\":\"Follow-up check-in\",\"external_agent_id\":\"$AGENT_ID\"}"

# Voice turn with a 16 kHz mono WAV clip (returns transcript, reply, tts_source, and audio)
curl -fsS -X POST "http://127.0.0.1:8000/v1/external-agents/$AGENT_ID/voice-turn" \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@sample.wav;type=audio/wav" | python3 -m json.tool
```

## Configuration Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENCRYPTION_SECRET` | Required (>=32 bytes) | Single master key used with HKDF-SHA256 to encrypt per-user `auth_header` secrets at rest (preserve across upgrades; rotating invalidates existing stored agent secrets) |
| `OMI_EXTERNAL_AGENTS_ALLOW_PRIVATE_NETS` | Auto (`true` only when `OMI_AUTH_SINGLE_USER=true`, `false` otherwise) | Permit external agents on RFC1918 LAN, tailnet, or `host.docker.internal` (cloud metadata including Azure WireServer, loopback, non-canonical numeric IP hosts, and internal Compose services stay blocked) |
| `OMI_EXTERNAL_AGENTS_ALLOW_LOOPBACK` | `false` | Opt-in loopback access (mainly for local integration tests) |
| `EXTERNAL_AGENT_VOICE_FRONTDESK_ENABLED` | `false` | Opt-in fast LLM classifier (`live` vs immediate `delegate`) for `/voice-turn` |
| `EXTERNAL_AGENT_VOICE_DETACH_SECONDS` | `0` | Optional auto-detach timer in seconds before handing a slow voice turn off to a background `callback_ready` ring (`0` = manual detach button only; set `> 0` to auto-detach) |
| `EXTERNAL_AGENT_DISCOVERY_TTL_SECONDS` | `60` | In-memory cache TTL for successful `GET /agent.json` manifests |
| `EXTERNAL_AGENT_AVATAR_TTL_SECONDS` | `300` | In-memory cache TTL for proxied 240x240 PNG avatar thumbnails (HTTP redirects are not followed to prevent cross-origin SSRF/auth leakage) |
| `EXTERNAL_AGENT_VOICE_AUDIO_TTL_SECONDS` | `300` | Disk-backed TTL for `/v1/external-agents/{agent_id}/voice-audio/{audio_id}` clips |
| `EXTERNAL_AGENT_CALLBACK_AUDIO_TTL_SECONDS` | `1800` | Disk-backed TTL for pre-synthesized `callback_ready` audio clips (shared across workers, 128 MiB default budget via `EXTERNAL_AGENT_VOICE_AUDIO_MAX_BYTES`) |
| `OMI_AGENT_NOTIFY_RATE_LIMIT_MAX` | `30` | Per-user sliding-window request cap for `/ring` and `/approval-requests` (window configured by `OMI_AGENT_NOTIFY_RATE_LIMIT_WINDOW_SECONDS`, default `60`) |
| `OMI_TTS_SPEECH_URL` | Unset | Optional OpenAI-compatible `/v1/audio/speech` override for Steps 2 and 3 |
| `TTS_EXTERNAL_URL` | Unset | External TTS base URL used when `TTS_MODE=external` (or `OMI_GEMINI_TTS_URL` is unset) |
| `TTS_EXTERNAL_API_KEY` | Unset | Optional Bearer token sent to external `/v1/audio/speech` |
| `TTS_EXTERNAL_MODEL` | `kokoro` | `model` field sent to external `/v1/audio/speech` |
| `TTS_EXTERNAL_VOICE` | Unset | Global fallback voice for Step 3 when using an external `/v1/audio/speech` endpoint |

> **Multi-tenant deployment note:** Outbound agent requests run DNS checks off the event loop and disable HTTP redirects (`follow_redirects=False`), but if you host an untrusted multi-user instance on a cloud VPC, pair application-level SSRF checks with an egress firewall / network policy to defend against DNS rebinding.
