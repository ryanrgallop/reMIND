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

## Repository Layout & Upstream Lineage

### Vendored Backend (`backend/`) and Android App (`app/`)

Originally derived from `BasedHardware/omi` at commit `ffa1426a0f64551837f35cf261c4758c14b10b31` (MIT License) and flattened directly into this repository with all self-hosted capabilities baked in:

- **Backend (`backend/`):**
  - Local storage (`/_local/storage` with signed URLs + Bearer JWTs and `X-Forwarded-Proto` HTTPS link rewriting), LLM gateway routing, self-hosted STT/embedding/LID/TTS endpoints, inline v3 conversation audio merge, and auto-vocabulary keyterms.
  - Native email/password auth (`/v1/auth/*` with JWT rotation, 30 s rotation grace window, companion background sessions, fail-closed secrets, and `OMI_SELFHOST_UNLIMITED`).
  - Complete-link acoustic speaker matching (`voice_groups`), speaker sample teaching selection, and reliable local offline backfill delivery.
  - Granular per-agent MCP server scopes, presets, `dry_run` previews, and approval-gated mutations ([docs/MCP.md](MCP.md)).
  - External agent registry + built-in `reMIND` (`builtin-remind`) voice-turn target, sentence-streaming TTS (`SentenceStreamSplitter` + `tts-kokoro`), `/warm` pre-warming, Voice Front-Desk triage, async detach, and proactive spoken voice rings ([docs/AGENTS.md](AGENTS.md)).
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
