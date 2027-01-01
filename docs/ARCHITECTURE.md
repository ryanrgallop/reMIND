# Architecture & Upstream Patch Policy

Technical reference for the `reMIND` service topology, internal contracts, storage layout, and pinned upstream patch series.

## Service Topology

```mermaid
flowchart TD
  Client["Client / Mobile App"] -->|"HTTP & WS :8000"| Backend["omi-backend (API + pusher + finalizer + scheduler + llm-shim :8085 + pgvector :8090)"]

  Backend -->|"gRPC :6565"| Kor["kor"]
  Kor -->|"pgx / SQL :5432"| Postgres["postgres:16 + pgvector + FTS"]
  Backend -->|"pgvector + FTS SQL :5432"| Postgres
  Backend -->|":6379"| Redis["redis:7"]

  Backend -->|"OpenAI /v1"| UpstreamLLM["BYO Chat & Embeddings API"]

  Backend -->|"HTTP & WS :8080 (STT + LID + WeSpeaker + Kokoro TTS)"| Speech["speech"]
```

## Service Contracts

- **`omi-backend` (`omi-selfhost-runtime:local`):** Unified backend runtime launched via `/opt/scheduler/entrypoint.py` (which fixes `/data/omi-state` and `/data/files` ownership and drops privileges to uid/gid `10001` before `exec`ing `uvicorn asgi_shim:app`). Serves REST APIs, native authentication (`/v1/auth/*`), authenticated local object storage (`/_local/storage`), the live audio pusher WebSocket (`/v1/trigger/listen`), loopback Cloud Tasks queues (`sync-jobs`, `conversation-finalization`, `audio-merge`), search/Kor startup bootstrap, embedded periodic scheduler loops, the embedded `llm-shim` OpenAI/embeddings + `/v1/files` document extraction adapter (`:8085`), the embedded Pinecone-compatible `pgvector` adapter (`:8090`), and Postgres FTS/`pg_trgm` keyword search (`SEARCH_BACKEND=postgres`). See [services/scheduler/README.md](../services/scheduler/README.md) and [services/llm-shim/README.md](../services/llm-shim/README.md).
- **`postgres` (`omi-selfhost-postgres:local`):** PostgreSQL 16 Alpine with `pgvector v0.8.0` and `pg_trgm`, storing Kor documents, native auth, vector embeddings (`omi_vectors`), and full-text search indexes (`omi_search_documents`).
- **`kor` (`omi-selfhost-kor:local`):** Firestore gRPC wire server backed by PostgreSQL 16 (`omelas-tech/kor`), applying and backfilling composite indexes from `services/kor/firestore.indexes.json` on startup (`KOR_APPLY_INDEXES=true`).
- **`redis` (`redis:7-alpine`):** Persistent AOF store for sync jobs, auth rate limits, locks, and session state.
- **`speech` (`omi-selfhost-speech:local`):** Provides STT (`/v1/transcribe`, `/v2/transcribe`, `/v1/audio/transcriptions`, `WS /v3/stream`), WeSpeaker speaker embedding and AHC diarization (`/v2/embedding`), Whisper-base language gating (`/v2/language`), and Gemini SSE / OpenAI `/v1/audio/speech` TTS (`TTS_ENABLED=true`, backed by local `kokoro-onnx` or external `/v1/audio/speech`). See [services/speech/README.md](../services/speech/README.md) and [services/tts-kokoro/README.md](../services/tts-kokoro/README.md).

## Shared Local Storage

`omi-backend` (and optional `desktop-backend`) mounts the `omi_state` volume at `/data/omi-state`. Local blob buckets live under `/data/omi-state/storage` and are served internally at `http://omi-backend:8080/_local/storage` and rewritten for mobile playback using `OMI_LOCAL_STORAGE_PHONE_HOSTS`.

## Repository Layout & Upstream Lineage

### Vendored Backend (`backend/`) and Android App (`app/`)

Originally derived from `BasedHardware/omi` at commit `ffa1426a0f64551837f35cf261c4758c14b10b31` (MIT License) and flattened directly into this repository with all self-hosted capabilities baked in:

- **Backend (`backend/`):**
  - Local storage (`/_local/storage` with signed URLs + Bearer JWTs and `X-Forwarded-Proto` HTTPS link rewriting), LLM gateway routing, self-hosted STT/embedding/LID/TTS endpoints, inline v3 conversation audio merge, and auto-vocabulary keyterms.
  - Native email/password auth (`/v1/auth/*` with JWT rotation, 30 s rotation grace window, companion background sessions, fail-closed secrets, and `OMI_SELFHOST_UNLIMITED`).
  - Complete-link acoustic speaker matching (`voice_groups`), speaker sample teaching selection, and reliable local offline backfill delivery.
  - Granular per-agent MCP server scopes, presets, `dry_run` previews, and approval-gated mutations ([docs/MCP.md](MCP.md)).
  - External agent registry + built-in `reMIND` (`builtin-remind`) voice-turn target, sentence-streaming TTS (`SentenceStreamSplitter` + Kokoro TTS in `speech`), `/warm` pre-warming, Voice Front-Desk triage, async detach, and proactive spoken voice rings ([docs/AGENTS.md](AGENTS.md)).
- **Android Mobile App (`app/`, `mobile/`):**
  - All Firebase, Crashlytics, FCM, PostHog, Intercom, Upgrader, Google Sign-In, and Apple Sign-In SDKs removed from `pubspec.yaml`, Gradle, AndroidManifest, and Dart code.
  - Native self-hosted auth, runtime Server URL persistence and host switching, `reMIND` visual identity, Android Device Calendar sync, Wear OS DataLayer companion bridge, Ask-Agent chat & built-in/external-agent Phone Voice Mode (`AUTO`/`HOLD`), in-app Approvals sheet, and proactive SSE incoming-call listener.

### omelas-tech/kor (`services/kor/upstream.env`)

- **Pinned commit:** `376abea79931c0d68893b9b699674ac092344b80`
- **Patches (`services/kor/patches/`):**
  - `0001-scope-collection-indexes-by-parent.patch`
  - `0002-txn-queries-and-aggregations.patch`
  - `0003-name-cursor-encoding.patch`
  - `0004-list-documents-and-recursive-delete.patch`
  - `0005-truncate-index-keys-1500-bytes.patch`
