# Architecture & Upstream Patch Policy

Technical reference for the `reMIND` service topology, internal contracts, storage layout, and pinned upstream patch series.

## Service Topology

```mermaid
flowchart TD
  Client["Client / Mobile App"] -->|"HTTP & WS :8000"| Backend["omi-backend"]
  Backend -->|"/v4/listen WS"| Pusher["omi-pusher"]
  Backend -->|"Loopback Cloud Tasks shim"| Finalizer["omi-finalizer"]
  Scheduler["scheduler"] -->|"Outbox & cron HTTP"| Backend

  Backend & Pusher & Finalizer & Scheduler -->|"gRPC :6565"| Kor["kor"]
  Kor -->|"pgx / SQL :5432"| Postgres["postgres:16"]
  Backend & Pusher & Finalizer & Scheduler -->|":6379"| Redis["redis:7"]
  Backend & Scheduler -->|"HTTP :8108"| Typesense["typesense:27.1"]
  Backend & Scheduler -->|"HTTP :8090"| PineconeQdrant["pinecone-qdrant"]
  PineconeQdrant -->|"HTTP :6333"| Qdrant["qdrant:v1.13.4"]

  Backend & Finalizer & Scheduler -->|"OpenAI /v1 + /v1/files :8085"| LLMShim["llm-shim"]
  LLMShim -->|"OpenAI /v1"| UpstreamLLM["BYO Chat & Embeddings API"]

  Backend & Pusher & Finalizer -->|"HTTP & WS :8080"| Speech["speech"]
  Backend -->|"Gemini SSE :8095"| TTS["tts-kokoro"]
```

## Service Contracts

- **`omi-backend` (`omi-selfhost-runtime:local`):** Runs `asgi_shim:app` (wrapping Omi's `main:app` with HMAC-SHA256 task-route auth and loopback Cloud Tasks dispatch for `audio-merge`). Serves REST APIs, native authentication (`/v1/auth/mode`, `/v1/auth/login`, `/v1/auth/register`, `/v1/auth/refresh`, `/v1/auth/logout`, `/v1/auth/change-password`), and authenticated local object storage (`/_local/storage` via signed URLs or owner Bearer JWTs).
- **`omi-pusher` (`omi-selfhost-backend:local`):** Runs `pusher.main:app` on port `8080` for live audio WebSocket streaming, transcript windowing, and speech profile forwarding.
- **`omi-finalizer` (`omi-selfhost-runtime:local`):** Runs `asgi_shim:app` with `OMI_ROLE=workers` and `LISTEN_FINALIZATION_DISPATCH_MODE=cloud_tasks` (loopback `127.0.0.1` queue for `conversation-finalization`).
- **`scheduler` (`omi-selfhost-runtime:local`):** Bootstraps the Typesense `conversations` schema (`services/scheduler/typesense_bootstrap.py`) and `memory_control/global_read_gate` in Kor, initializes `/data/omi-state` permissions, and runs periodic loops for memory maintenance, enrichment outbox drain, v3 conversation reconciliation, and daily summaries. See [services/scheduler/README.md](../services/scheduler/README.md).
- **`kor` (`omi-selfhost-kor:local`):** Firestore gRPC wire server backed by PostgreSQL 16 (`omelas-tech/kor`), applying and backfilling composite indexes from `services/kor/firestore.indexes.json` on startup (`KOR_APPLY_INDEXES=true`).
- **`pinecone-qdrant` (`omi-selfhost-pinecone-qdrant:local`):** Implements Pinecone `2025-04` control-plane and data-plane endpoints over Qdrant, preserving namespace isolation and metadata filtering. See [services/pinecone-qdrant/README.md](../services/pinecone-qdrant/README.md).
- **`llm-shim` (`omi-selfhost-llm-shim:local`):** Normalizes Omi chat and embedding requests for any OpenAI-compatible provider and implements a local `/v1/files` API (PDF text + JPEG page rendering, DOCX, XLSX, PPTX, HTML, ODT, RTF, TXT, MD). See [services/llm-shim/README.md](../services/llm-shim/README.md).
- **`speech` (`omi-selfhost-speech:local`):** Provides STT (`/v1/transcribe`, `/v2/transcribe`, `/v1/audio/transcriptions`, `WS /v3/stream`), WeSpeaker speaker embedding and AHC diarization (`/v2/embedding`), and Whisper-base language gating (`/v2/language`), with `STT_MODE=local` or `STT_MODE=external`. See [services/speech/README.md](../services/speech/README.md).
- **`tts-kokoro` (`omi-selfhost-tts-kokoro:local`):** Exposes Gemini `:streamGenerateContent?alt=sse` and OpenAI `/v1/audio/speech`, backed by local `kokoro-onnx` or an external `/v1/audio/speech` server. See [services/tts-kokoro/README.md](../services/tts-kokoro/README.md).

## Shared Local Storage

`omi-backend`, `omi-pusher`, `omi-finalizer`, and `scheduler` mount the shared `omi_state` volume at `/data/omi-state`. Local blob buckets live under `/data/omi-state/storage` and are served internally at `http://omi-backend:8080/_local/storage` and rewritten for mobile playback using `OMI_LOCAL_STORAGE_PHONE_HOSTS`.

## Pinned Upstream Patch Inventory

### BasedHardware/omi (`patches/upstream.env`)

- **Pinned commit:** `ffa1426a0f64551837f35cf261c4758c14b10b31`
- **Backend seams (`patches/backend/`):**
  - `0001-selfhost-seams.patch`: Local storage backend, LLM gateway routing, self-hosted STT/embedding/LID/TTS endpoints, offline sync backfill, and storage purge support.
  - `0002-local-storage-auth-and-proxy.patch`: Fail-closed `/_local/storage` auth (signed URLs + Bearer JWTs) and `X-Forwarded-Proto` HTTPS link rewriting.
  - `0003-hybrid-bm25-stopwords.patch`: Filters common English stopwords in hybrid BM25 scoring so stopword-only matches do not invert vector relevance in `rrf_rerank`.
  - `0004-device-calendar.patch`: Self-hosted native Android Device Calendar integration seams.
  - `0005-selfhost-inline-conversation-audio-merge.patch`: Inline v3 conversation audio merge without Cloud Tasks.
  - `0006-selfhost-sync-speaker-resolution-and-prompts.patch`: Offline sync speaker resolution and identification prompts.
  - `0007-selfhost-local-backfill-delivery.patch`: Reliable local backfill delivery for batch-synced wearables.
  - `0008-selfhost-speaker-teaching-selection.patch`: Self-hosted speaker sample selection and voiceprint enrollment fixes.
  - `0009-selfhost-mcp-granular-scopes.patch`: Granular per-agent MCP scopes, presets, `dry_run` previews, and triage tools ([docs/MCP.md](MCP.md)).
  - `0010-selfhost-external-agents.patch`: External agent registry, encrypted `auth_header` store, OpenAI SSE + Agent Contract adapters, Option-A thread routing, 3-step TTS, and `/voice-turn` ([docs/AGENTS.md](AGENTS.md)).
  - `0011-selfhost-approval-queue.patch`: Server-side approval queue, gated MCP mutations, and proactive watch ring inbox.
  - `0012-selfhost-external-agent-chat-isolation.patch`: Per-agent chat session history isolation.
  - `0013-selfhost-voice-frontdesk-and-callbacks.patch`: Opt-in Voice Front-Desk triage, async detach, and `callback_ready` audio ring delivery.
  - `0014-selfhost-agents-hardening.patch`: SSRF guard (`models/external_agent_net_safety.py`), strict `audio_url` path enforcement, `agents.notify` scope & rate limits, REST MCP approval-gate parity, disk-backed multi-worker voice audio store, atomic Lua Redis claim lock, MCP key revocation re-check, SSE approval validation, and interactive STT surface header.
  - `0015-selfhost-proactive-voice-rings.patch`: Proactive spoken voice rings, watch-inbox SSE stream (55 s keepalive, per-user subscriber cap, periodic auth re-check), and off-loop voice audio storage.
  - `0016-selfhost-sync-speaker-matching.patch`: Complete-link acoustic `voice_groups` (`< 0.55`) in `utils/sync/speaker_identity.py` so over-split synced chunks of the same person do not self-contend as `ambiguous` or `duplicate_person`.
  - `0017-selfhost-parakeet-caller-import.patch`: Import `current_parakeet_caller` in `utils/stt/pre_recorded.py` so `diarize=False` interactive voice turns set `X-Omi-STT-Surface: interactive` without raising `NameError`.
- **Native auth & hardening (`patches/auth/`):**
  - `0001-native-selfhost-auth.patch`: Email/password registration, login, refresh token rotation, and JWT verification stored in Kor/Postgres in place of Firebase Auth.
  - `0002-selfhost-unlimited.patch`: Opt-in `OMI_SELFHOST_UNLIMITED` paywall and free-tier quota bypass.
  - `0003-auth-hardening.patch`: Fail-closed secret validation, sliding-window auth rate limiting, and `/v1/auth/change-password` + operator reset hooks.
  - `0004-oauth-capability-flag.patch`: Exposes `google_oauth_configured` in `/v1/auth/mode`.
  - `0005-selfhost-unlimited-data-layer.patch`: Unlimited data-layer helpers for self-hosted accounts.
  - `0006-companion-background-session.patch`: Independent rotating companion refresh-token family for background phone/watch sync.
  - `0007-refresh-grace-and-prune.patch`: `critical_executor` routing for `/v1/auth/refresh` & `/companion-session`, 30 s rotation grace window, family-scoped replay revocation, and automatic pruning of old refresh token docs.
- **Mobile (`mobile/patches/`):**
  - `0001`–`0008` + `apply_home_auth.py`: Native self-hosted auth, runtime `API_BASE_URL`, `reMIND` visual identity & navbar, Android Device Calendar sync, integrations polish, and external telemetry/SDK isolation.
  - `0009`–`0011`: Wear OS DataLayer companion bridge, auth refresh, and speaker review people refresh.
  - `0012`–`0013`, `0016`: Scoped MCP key presets UI, Ask-Agent bar, chat agent switcher, Settings Agents page, and per-agent chat history isolation.
  - `0014`–`0015`, `0017`–`0021`: Android Wear Codec & approval/ring bridge, Phone Voice Mode (`AUTO`/`HOLD`), safe `audio_url` checks, in-app Phone Approvals sheet (`ApprovalsProvider`, `ApprovalsSheet`, Chat header pill, Settings `Approvals` row), phone proactive call listener (90 s SSE read timeout, lockscreen redaction, Background Agent Calls toggle), self-hosted server URL persistence + host-switch sign-out recovery, and self-hosted token refresh stability (fresh JWT reuse + single-flight refresh).

### omelas-tech/kor (`services/kor/upstream.env`)

- **Pinned commit:** `376abea79931c0d68893b9b699674ac092344b80`
- **Patches (`services/kor/patches/`):**
  - `0001-scope-collection-indexes-by-parent.patch`
  - `0002-txn-queries-and-aggregations.patch`
  - `0003-name-cursor-encoding.patch`
  - `0004-list-documents-and-recursive-delete.patch`
  - `0005-truncate-index-keys-1500-bytes.patch`
