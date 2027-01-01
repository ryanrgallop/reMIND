<p align="center">
  <img src="docs/assets/remind-banner.jpg" alt="reMIND — Self-hosted personal memory stack, Android app, and Wear OS companion" width="100%" />
</p>

# reMIND

[![CI](https://github.com/ryanrgallop/reMIND/actions/workflows/ci.yml/badge.svg)](https://github.com/ryanrgallop/reMIND/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Self-hosted personal memory backend, Android client (**reMIND**), and Wear OS watch companion built on the Omi ecosystem. Runs entirely on your own hardware with your own LLM, embeddings, speech-to-text, and local storage, with zero Firebase, Google Cloud, or telemetry dependencies.

## What's Included

| Component | Path | Summary |
| --- | --- | --- |
| **Backend stack** | `docker-compose.yml`, `services/`, `patches/` | FastAPI backend, native email/password auth, Kor (Firestore on Postgres), Redis, Typesense, Qdrant, local signed audio storage, inline v3 audio merge, WeSpeaker diarization, Kokoro TTS, and scheduler |
| **Android app (`reMIND`)** | `mobile/`, `scripts/build-android.sh` | Self-hosted Android client with runtime server URL, native auth, Ask-Agent chat & Phone Voice Mode (`AUTO`/`HOLD`), in-app Approvals sheet, Android Device Calendar sync, on-device Whisper STT, Omi BLE pendant support, and multi-device recording switcher |
| **Wear OS companion** | `wear/`, `scripts/build-wear.sh` | Standalone Wear OS 3-6 watch recorder + Codec hands-free voice call UI (`AUTO`/`HOLD`), full-screen callback ringing, and wrist approval cards ([docs/WEAR_OS.md](docs/WEAR_OS.md)) |
| **MCP server** | `/v1/mcp`, [docs/MCP.md](docs/MCP.md) | Built-in Streamable HTTP MCP server with per-agent granular CRUD/speaker/triage scopes, permission presets, and `dry_run` previews |
| **External agents** | `/v1/external-agents`, [docs/AGENTS.md](docs/AGENTS.md) | Route Ask-Agent chat and voice turns to OpenAI-compatible SSE servers or custom reMIND Agent Contract adapters (`scripts/mock-agent-server.py`) with 3-step per-agent TTS |
| **Hardware overlays** | `docker-compose.gpu.yml`, `docker-compose.mlx.yml` | Optional Linux NVIDIA CUDA ([docs/GPU.md](docs/GPU.md)) and Apple Silicon Metal host-bridge ([docs/APPLE_SILICON.md](docs/APPLE_SILICON.md)) acceleration |

## App Preview

<table>
  <tr>
    <td align="center" width="33%">
      <img src="docs/assets/phone-agents.png" alt="reMIND External Agents settings screen" width="240" /><br />
      <sub><b>External Agents</b><br />reMIND Agent Contract &amp; OpenAI SSE</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/assets/phone-voice-mode.png" alt="reMIND Phone Voice Mode sheet" width="240" /><br />
      <sub><b>Phone Voice Mode</b><br />Hands-free AUTO &amp; Hold-to-Talk</sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/assets/phone-approvals.png" alt="reMIND Phone Approvals sheet with dry-run preview" width="240" /><br />
      <sub><b>In-App Approvals</b><br />Allow once / Deny with dry-run preview</sub>
    </td>
  </tr>
</table>

<table>
  <tr>
    <td align="center" width="25%">
      <img src="docs/assets/watch-home.png" alt="Wear OS home screen with capture dial and agent card" width="180" /><br />
      <sub><b>Watch Home</b><br />Silero VAD dial &amp; agent card</sub>
    </td>
    <td align="center" width="25%">
      <img src="docs/assets/watch-codec.png" alt="Wear OS Codec hands-free voice call screen" width="180" /><br />
      <sub><b>Wrist Codec</b><br />Continuous AUTO voice calls</sub>
    </td>
    <td align="center" width="25%">
      <img src="docs/assets/watch-ring.png" alt="Wear OS full-screen incoming callback ring" width="180" /><br />
      <sub><b>Callback Ring</b><br />Async work calls back when ready</sub>
    </td>
    <td align="center" width="25%">
      <img src="docs/assets/watch-approval.png" alt="Wear OS wrist approval card with Allow and Deny" width="180" /><br />
      <sub><b>Wrist Approvals</b><br />One-tap Allow once / Deny</sub>
    </td>
  </tr>
</table>

## Architecture

```mermaid
flowchart LR
  Watch["Wear OS Watch (wear/)"] -->|"Bluetooth DataLayer"| Mobile["reMIND Android APK (mobile/)"]
  Pendant["Omi BLE Pendant"] -->|"BLE Audio"| Mobile
  Mobile -->|"HTTP / WebSocket :8000"| Backend["omi-backend (:8080)"]
  Backend -->|"WS proxy"| Pusher["omi-pusher (:8080)"]
  Backend -->|"HTTP / loopback queue"| Finalizer["omi-finalizer (:8080)"]
  Scheduler["scheduler (:8099)"] -->|"Outbox & cron loops"| Backend

  Backend & Pusher & Finalizer & Scheduler --> Kor["kor (:6565, Firestore wire)"]
  Kor --> Postgres["postgres:16 (:5432)"]
  Backend & Pusher & Finalizer & Scheduler --> Redis["redis:7 (:6379)"]
  Backend & Scheduler --> Typesense["typesense:27.1 (:8108)"]
  Backend & Scheduler --> PineconeQdrant["pinecone-qdrant (:8090)"]
  PineconeQdrant --> Qdrant["qdrant:v1.13.4 (:6333)"]

  Backend & Finalizer & Scheduler --> LLMShim["llm-shim (:8085)"]
  LLMShim -->|"OpenAI /v1 chat & embeddings"| BYOLLM["BYO LLM (Ollama / vLLM / OpenRouter / MLX)"]

  Backend & Pusher & Finalizer --> Speech["speech (:8080, STT + WeSpeaker + LID)"]
  Speech -.->|"STT_MODE=external"| HostSTT["External / MLX STT"]

  Backend --> TTS["tts-kokoro (:8095)"]
  TTS -.->|"TTS_MODE=external"| HostTTS["External / MLX TTS"]
```

For service-by-service contracts, data flows, storage layout, and patch details, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

### Compose Services

| Service | Internal Port | Host Port | Role |
| --- | --- | --- | --- |
| `omi-backend` | `8080` | `127.0.0.1:8000` | Main FastAPI API, native auth (`/v1/auth/*`), local blob storage (`/_local/storage`) |
| `omi-pusher` | `8080` | - | Live audio streaming and transcript ingestion worker |
| `omi-finalizer` | `8080` | - | Conversation finalization worker (loopback Cloud Tasks shim) |
| `scheduler` | `8099` | - | Typesense bootstrap, memory maintenance, enrichment pull, v3 reconcile, daily summaries |
| `kor` | `6565` | - | Firestore gRPC wire server backed by PostgreSQL with idempotent index bootstrap |
| `postgres` | `5432` | - | PostgreSQL 16 storage for Kor documents and native auth |
| `redis` | `6379` | - | Session state, sync jobs, and locks |
| `typesense` | `8108` | - | Full-text conversation search |
| `pinecone-qdrant` | `8090` | - | Pinecone REST adapter backed by Qdrant |
| `qdrant` | `6333` | - | Vector storage for memory embeddings |
| `llm-shim` | `8085` | - | OpenAI chat and embeddings adapter plus local `/v1/files` document extraction |
| `speech` | `8080` | - | Local or external STT, WeSpeaker speaker embeddings/diarization, Whisper LID |
| `tts-kokoro` | `8095` | - | Gemini-shaped SSE TTS backed by local `kokoro-onnx` or external `/v1/audio/speech` |
| `desktop-backend` | `8080` | `127.0.0.1:8001` | Optional (`--profile desktop`) FastAPI companion for desktop clients ([docs/DESKTOP.md](docs/DESKTOP.md)) |

## Prerequisites

- Docker Engine 24+ and Docker Compose v2 (`docker compose`)
- **4 GB RAM (no GPU required)** when offloading LLM/STT to hosted APIs (see [docs/BYO_APIS.md](docs/BYO_APIS.md)); **32 GB+ unified RAM** (or **16–24 GB VRAM + 16 GB system RAM**) when running the full stack locally with a consumer-tier LLM (see [Memory & Hardware Sizing](#memory--hardware-sizing))
- Python 3 (stdlib only) to run `scripts/verify-stack.py`
- On Colima/Lima with bridged host builds, Compose already sets `network: host` on build steps; pass `--network=host` if invoking manual `docker build` commands

## Memory & Hardware Sizing

Total memory depends on which AI layers you run locally versus offload. The 13 core Docker services use roughly **2.8 GB** steady (**4–6 GB** peak, including bundled `tts-kokoro` and WeSpeaker).

### Suggested Memory Tiers

| Setup | Suggested RAM / VRAM | What Fits |
| --- | --- | --- |
| **Hosted AI APIs** ([docs/BYO_APIS.md](docs/BYO_APIS.md)) | **4–8 GB RAM**, no GPU | All 13 core containers, local storage/search, and `tts-kokoro`; LLM, embeddings, and STT run via OpenAI-compatible APIs |
| **Lean all-local home box** | **32 GB unified RAM** (or **16 GB VRAM + 16 GB RAM**) | Core stack + lightweight embeddings (`0.5–1.5 GB`) + compact STT (`1.5–2.5 GB`) + `tts-kokoro` (`0.2 GB`) + a **14B–27B 4-bit LLM** (tight at 27B; comfortable at 14B) |
| **Full local home stack (reference)** | **64 GB unified RAM** (or **24–32 GB VRAM + 32 GB RAM**) | Core stack + high-accuracy local STT (`Qwen3-ASR-1.7B`) + `Qwen3-Embedding-8B` (idle-unloaded) + `pyannote` diarizer + optional neural TTS + a **27B–35B 4-bit LLM** (e.g., Qwen 27B/35B or Inkling-2-Mini) |
| **Heavy context / multi-chat local** | **96–128 GB unified RAM** | Full local stack with 32K–64K context windows, concurrent agent sessions, and zero swap pressure |

### Reference Full-Featured Home Stack vs. Lighter Alternatives

Numbers below reflect steady/peak footprints measured on Apple Silicon unified memory (4-bit LLM estimates shown where hardware varies):

| Layer | Reference Home Stack | Steady / Peak | Lighter Local Alternative | Lighter Footprint |
| --- | --- | --- | --- | --- |
| **Core Docker stack (13 containers)** | `docker-compose.yml` (`omi-backend`, `kor`, Postgres, Redis, Typesense, Qdrant, `speech`, `tts-kokoro`, etc.) | **~2.8 GB / ~5 GB** | Same (`--low-ram` disables bundled local STT weights) | **~2.5 GB** |
| **LLM (chat & memory extraction)** | 27B–35B 4-bit consumer LLM (e.g., Qwen 27B/35B, Inkling-2-Mini) | **~16–22 GB / ~24–30 GB** | 14B 4-bit model (e.g., `qwen2.5:14b`, `qwen3:14b`; 14B+ recommended for reliable JSON extraction) | **~9–12 GB** |
| **STT (transcription)** | `Qwen3-ASR-1.7B` (MLX host bridge) | **~6.1 GB / ~8.6 GB** | `parakeet-tdt-0.6b-v3` (MLX), `whisper-small` (CPU), or `whisper-large-v3-turbo` (GPU) | **~1.5–2.5 GB** |
| **Embeddings** | `Qwen3-Embedding-8B` FP16 (MLX, idle-unloaded after 10 min) | **~0.4 GB idle / ~16 GB peak** | `nomic-embed-text`, `bge-base-en-v1.5`, or `Qwen3-Embedding-0.6B` / 4-bit quant | **~0.5–4 GB** |
| **Speaker diarization** | External `pyannote/speaker-diarization-community-1` (MPS/CUDA) | **~1–2 GB** | Bundled WeSpeaker inside `speech` container (default) | **0 GB extra** |
| **TTS (voice replies)** | Optional external neural TTS (e.g., Chatterbox Turbo) | **~1.5–2.5 GB** | Bundled `tts-kokoro` (`kokoro-v1.0.int8.onnx`, default) | **~0.2 GB** (included in core) |
| **External agent hub (optional)** | Local multi-agent gateway + bridge | **~0.8 GB** | Direct OpenAI-compatible agent endpoint | **0 GB extra** |

- **Practical minimum for a full local stack with a 27B–35B 4-bit LLM:** **48–64 GB unified RAM** with the lighter STT/embedding/TTS swaps (~6–9 GB non-LLM + ~22–28 GB LLM + ~6 GB OS), or **32 GB** if stepping down to a 14B 4-bit LLM (~6–9 GB non-LLM + ~10–12 GB LLM + ~6 GB OS).
- **Idle-unload tip:** Embeddings only run during indexing and search; unloading an 8B FP16 embedding server after 10 minutes idle keeps normal memory use ~15 GB lower while keeping 3072-dim search quality.

## Quickstart

1. **Clone the repository and generate `.env`:**

```bash
git clone https://github.com/ryanrgallop/reMIND.git
cd reMIND
./scripts/init-env.sh
```

`scripts/init-env.sh` writes `.env` (`0600`) with random secrets (`OMI_ENCRYPTION_SECRET`, `OMI_AUTH_JWT_SECRET`, `POSTGRES_PASSWORD`, `TYPESENSE_API_KEY`) and configures a provider preset (`--provider ollama` by default, or `vllm`, `openrouter`, `openai`, `cloud`, `mlx`). You can also mix and match local vs. hosted APIs independently per layer with `--llm`, `--embed`, `--stt`, `--tts`, and `--low-ram`. `omi-backend` fails closed on startup if placeholder (`change-me-*`) or short secrets remain.

For hosted-API and low-RAM VPS setups (no GPU required), see [docs/BYO_APIS.md](docs/BYO_APIS.md). For manual overrides, see [BYO Provider `.env` Examples](#byo-provider-env-examples).

2. **Validate Compose configuration and start the stack:**

Standard CPU / remote-LLM stack (uses `STT_MODEL=whisper-small` on CPU by default):

```bash
docker compose config > /dev/null
docker compose up -d --build --wait
```

Optional hardware-acceleration overlays:

- **Linux NVIDIA GPU (CUDA):** `docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build --wait` (see [docs/GPU.md](docs/GPU.md))
- **Apple Silicon Metal host bridge:** `./scripts/init-env.sh --provider mlx --force && docker compose -f docker-compose.yml -f docker-compose.mlx.yml up -d --wait` (see [docs/APPLE_SILICON.md](docs/APPLE_SILICON.md))

On first boot, `speech` downloads WeSpeaker and `openai/whisper-base` (plus the configured `faster-whisper` model when `STT_MODE=local`), and `tts-kokoro` downloads `kokoro-v1.0.int8.onnx` and `voices-v1.0.bin`. Watch download and startup readiness with:

```bash
docker compose logs -f speech tts-kokoro omi-backend
```

3. **Verify health and run the automated checks:**

```bash
# Public-repo hygiene check
bash ./scripts/hygiene.sh

# Backend health check
curl -fsS http://127.0.0.1:8000/v1/health

# Isolated 6-proof E2E verification with the built-in mock LLM
python3 scripts/verify-stack.py --llm-mode mock --build

# Automated backup and clean-volume restore drill
./scripts/restore-drill.sh

# Or run the 6-proof E2E suite against your already-running configured stack
COMPOSE_PROJECT_NAME=omi-selfhost python3 scripts/verify-stack.py --use-running
```

`scripts/verify-stack.py` verifies live `/v4/listen` finalization, offline `/v2/sync-local-files` with Opus frames, speaker enrollment and 2-speaker diarization, Typesense + Qdrant search, Ask-Agent chat with PDF attachment + Kokoro TTS, and daily summary + full account storage purge.

4. **Set up HTTPS reverse proxy (for physical phones):**

`omi-backend` binds `127.0.0.1:8000` by default. Put Caddy, Nginx, or Tailscale Serve in front of it and set `OMI_PUBLIC_URL=https://omi.example.com` in `.env` before connecting mobile devices over LAN or the internet. See [docs/REVERSE_PROXY.md](docs/REVERSE_PROXY.md).

5. **Build and sideload the Android and Wear OS APKs:**

   The fastest path is running the unified GitHub Actions workflow (`.github/workflows/build-android.yml`) from a fork, which builds both the **reMIND** phone APK and the matching Wear OS companion APK with a shared signing certificate and verifies DataLayer parity automatically.

   To build locally instead:

```bash
# Universal Phone APK (enter your server URL in-app on first launch)
./scripts/build-android.sh

# Or pre-configure a default server URL and sign with your own keystore
./scripts/build-android.sh --api-url https://omi.example.com --keystore-dir /path/to/keystore

# Optional: Wear OS companion APK (must use the same keystore as the phone APK)
./scripts/build-wear.sh --key-props /path/to/keystore/key.properties
```

This outputs `dist/omi-selfhost-dev-release.apk` (`arm64` release build by default) and optionally `dist/remind-wear-release.apk`, each with a `.sha256` checksum. Sideload onto your devices:

- **Phone via ADB (USB or wireless debugging):**
  ```bash
  adb install dist/omi-selfhost-dev-release.apk
  ```
  Use `adb install -r` to upgrade an existing install signed with the same keystore. For local emulator or USB debugging against `http://127.0.0.1:8000`, run `adb reverse tcp:8000 tcp:8000` and enter `http://127.0.0.1:8000` in the app (or pass `--api-url http://127.0.0.1:8000`).
- **Phone via direct file transfer:** Copy the APK to your phone, open it in the Android Files app, allow **Install unknown apps** when prompted, and confirm install.
- **Wear OS watch (optional):** Enable **Developer options -> Wireless debugging** on your watch, pair via `adb pair` / `adb connect`, and run `adb install -r dist/remind-wear-release.apk`. Both APKs must share the same `applicationId` and signing certificate for Wear OS Bluetooth DataLayer sync.
- Launch **reMIND**, verify or enter your server URL, register or sign in with email and password against `/v1/auth/*`, and complete onboarding.

See [mobile/README.md](mobile/README.md) for custom release keystores, GitHub Secrets release signing, and `.github/workflows/build-android.yml`, and [docs/WEAR_OS.md](docs/WEAR_OS.md) for the Wear OS companion guide.

## BYO Provider `.env` Examples

Every AI layer (chat LLM, embeddings, STT, TTS) can be run locally or pointed at a hosted OpenAI-compatible API independently. See [docs/BYO_APIS.md](docs/BYO_APIS.md) for full hosted-API and mix-and-match recipes (OpenAI, OpenRouter, Groq, low-RAM VPS). Do not change `EMBED_DIMS` on an existing Qdrant volume without recreating `qdrant_data` or switching `PINECONE_INDEX_NAME`.

### Ollama (Local or LAN)

```env
LLM_BASE_URL=http://host.docker.internal:11434/v1
LLM_API_KEY=local
LLM_MODEL=qwen3:32b
LLM_TIMEOUT_SECONDS=300

EMBED_BASE_URL=http://host.docker.internal:11434/v1
EMBED_API_KEY=local
EMBED_MODEL=nomic-embed-text
EMBED_DIMS=768
```

If Ollama runs on the same Linux/macOS host, ensure it listens on an interface reachable from containers (`OLLAMA_HOST=0.0.0.0:11434` when required by your Docker runtime) and raise its context window to at least **32K** (`OLLAMA_CONTEXT_LENGTH=32768`). Ollama's default 4096-token context silently truncates chat tool/attachment prompts and memory extraction. Use a **14B+ instruction-following model** (for example `qwen2.5:14b` or `qwen3:32b`; smaller 7B models can fail strict JSON parsing on memory extraction).

### vLLM

Run vLLM on a port other than `8000` (for example `8001` for chat and `8002` for embeddings, or change `OMI_BACKEND_PORT` in `.env`) if co-located on the same host as `omi-backend`:

```env
LLM_BASE_URL=http://host.docker.internal:8001/v1
LLM_API_KEY=local
LLM_MODEL=Qwen/Qwen3-32B-AWQ
LLM_TIMEOUT_SECONDS=300

EMBED_BASE_URL=http://host.docker.internal:8002/v1
EMBED_API_KEY=local
EMBED_MODEL=BAAI/bge-base-en-v1.5
EMBED_DIMS=768
```

### OpenRouter

Pair OpenRouter chat completions with local Ollama embeddings (or an external OpenAI-compatible embeddings provider such as `https://api.openai.com/v1` with `text-embedding-3-small` and `EMBED_DIMS=1536`):

```env
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_API_KEY=sk-or-v1-your-key
LLM_MODEL=qwen/qwen3-32b
LLM_TIMEOUT_SECONDS=120

EMBED_BASE_URL=http://host.docker.internal:11434/v1
EMBED_API_KEY=local
EMBED_MODEL=nomic-embed-text
EMBED_DIMS=768
```

### Apple Silicon MLX (macOS Metal Host-Bridge)

Use `docker-compose.mlx.yml` to run LLM (`oMLX` on `:8800` or Ollama on `:11434`), STT (`voxtral-asr`, `mlx_asr` / `parakeet-mlx`, or `mlx-audio` on `:19081`), and optional TTS (`mlx-audio` Kokoro on `:8081`) natively on macOS Metal while keeping the rest of the stack in Docker:

```env
MLX_LLM_BASE_URL=http://host.docker.internal:8800/v1
MLX_LLM_API_KEY=local
MLX_LLM_MODEL=mlx-community/Qwen3-30B-A3B-4bit

MLX_EMBED_BASE_URL=http://host.docker.internal:11434/v1
MLX_EMBED_API_KEY=local
MLX_EMBED_MODEL=nomic-embed-text
EMBED_DIMS=768

MLX_STT_MODE=external
MLX_STT_URL=http://host.docker.internal:19081
MLX_STT_MODEL=mlx-community/parakeet-tdt-0.6b-v3
```

Start with the overlay:

```bash
docker compose -f docker-compose.yml -f docker-compose.mlx.yml up -d --wait
```

See [docs/APPLE_SILICON.md](docs/APPLE_SILICON.md) for host server commands, port plan, unified memory sizing, and smoke checks.

### Linux NVIDIA GPU (CUDA)

Use `docker-compose.gpu.yml` on Linux hosts with NVIDIA Container Toolkit to run `faster-whisper` (`whisper-large-v3-turbo` `float16`), WeSpeaker, and Whisper-base LID on CUDA:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build --wait
```

See [docs/GPU.md](docs/GPU.md) for `cu126`/`cu128` flavor selection, multi-GPU pinning, VRAM sizing, and measured CPU vs GPU STT benchmarks.

## Native Auth & Remote Access

- **Native auth (`OMI_AUTH_MODE=native`):** Accounts and refresh tokens are stored in Kor/Postgres and signed with `OMI_AUTH_JWT_SECRET`. Startup fails closed if placeholder or short secrets are configured, and login/registration endpoints enforce sliding-window rate limits.
- **Signup & password management:** Set `OMI_AUTH_ALLOW_SIGNUP=false` after creating your user(s) to close open registration, or set `OMI_AUTH_SINGLE_USER=true` for a single-owner deployment. Signed-in users can rotate passwords via `/v1/auth/change-password`, and operators can reset a locked-out account via `./scripts/reset-password.sh <email>`.
- **Unlimited self-hosted access (`OMI_SELFHOST_UNLIMITED=true`):** Enabled by default in `docker-compose.yml` so paywall prompts and free-tier quotas are bypassed for self-hosted users.
- **Authenticated `/_local/storage` & reverse proxy:** `/_local/storage` rejects unsigned requests (`401`/`403`) and serves audio via HMAC-signed URLs (`?exp=...&sig=...`) or owner Bearer JWTs. Put Caddy, Nginx, or Tailscale Serve in front of `127.0.0.1:8000` (`deploy/Caddyfile.example`, `deploy/nginx.conf.example`) and set `OMI_PUBLIC_URL=https://omi.example.com` so rewritten storage links use `https://`. See [docs/REVERSE_PROXY.md](docs/REVERSE_PROXY.md).
- **Offline firmware release checks by default (`SELFHOST_GITHUB_RELEASES_FILE`):** `docker-compose.yml` points `SELFHOST_GITHUB_RELEASES_FILE` at an empty local snapshot (`/app/selfhost-releases.json`) so pairing a pendant makes zero outbound calls to GitHub. Mount your own local snapshot JSON to serve offline OTA zips, or set `SELFHOST_GITHUB_RELEASES_FILE=""` in `.env` to opt in to live GitHub release checks.

## Backup, Restore & Upgrade

- **Backup:** `./scripts/backup.sh --archive` creates a checksummed archive of Postgres (`pg_dump -Fc`), Qdrant snapshots, Typesense snapshots, Redis RDB, `omi_state`, and `llm_shim_files`.
- **Restore:** `./scripts/restore.sh --verify-only <archive>` verifies integrity; `./scripts/restore.sh <archive>` restores onto a clean or existing stack.
- **Restore drill:** `./scripts/restore-drill.sh` boots an isolated stack, seeds audio/memories/files, backs up, wipes volumes, restores, and compares outputs byte-for-byte.
- **Upgrade:** `./scripts/upgrade.sh --pull` takes a pre-upgrade backup, pulls updated base images, rebuilds local services, and brings the stack up cleanly.

See [docs/OPERATIONS.md](docs/OPERATIONS.md) for the full operations runbook.

## Pinned Upstream Revision Policy

`reMIND` builds against exact upstream commit SHAs rather than floating branches so every patch series (`git apply --check`) and build remains reproducible:

| Upstream | Repository | Pinned Commit | Pin File | Patch Series |
| --- | --- | --- | --- | --- |
| Omi backend & mobile | `https://github.com/BasedHardware/omi.git` | `ffa1426a0f64551837f35cf261c4758c14b10b31` | [patches/upstream.env](patches/upstream.env) | `patches/backend/`, `patches/auth/`, `mobile/patches/` |
| Kor (Firestore on Postgres) | `https://github.com/omelas-tech/kor.git` | `376abea79931c0d68893b9b699674ac092344b80` | [services/kor/upstream.env](services/kor/upstream.env) | `services/kor/patches/` |

When bumping a pinned upstream SHA:

1. Update `OMI_UPSTREAM_SHA` in [patches/upstream.env](patches/upstream.env) (and `OMI_INDEXES_SOURCE_SHA` / `KOR_UPSTREAM_SHA` in [services/kor/upstream.env](services/kor/upstream.env) if changed).
2. Verify all patches apply cleanly against the new SHA with `git apply --check` and rebase any conflicting hunks.
3. Rebuild images (`docker compose build`), run `bash ./scripts/hygiene.sh`, `python3 scripts/verify-stack.py --llm-mode mock --build`, `./scripts/restore-drill.sh`, and `./scripts/build-android.sh --api-url https://omi.example.com`.

## Troubleshooting

- **`speech` or `tts-kokoro` reports unhealthy (`503`) on first boot:** Both containers download model weights into persistent volumes (`speech_hf_cache` and `kokoro_cache`) on first start. Inspect download progress with `docker compose logs -f speech tts-kokoro`.
- **`llm-shim` fails with `Connection refused` to `host.docker.internal`:** Verify the host LLM server is running and bound to an address reachable by Docker (`0.0.0.0` for Colima/Linux bridges, or `127.0.0.1` for Docker Desktop/OrbStack), and check host firewall rules.
- **Qdrant vector dimension error after changing `EMBED_MODEL` or `EMBED_DIMS`:** Qdrant fixes collection vector dimensions at creation. Either switch `PINECONE_INDEX_NAME` to a new name or recreate the `qdrant_data` volume and re-embed.
- **Port `8000` already in use:** Set `OMI_BACKEND_PORT=8010` in `.env` and update `OMI_LOCAL_STORAGE_PHONE_HOSTS` accordingly, or move co-located vLLM / oMLX servers to another port (such as `8800`).
- **Docker build DNS failures on Colima:** Pass `--network=host` to manual `docker build` commands (`docker-compose.yml` and `scripts/build-android.sh` already set this).
- **Android APK build OOM or slowness on macOS / `<8 GiB` Docker VMs:** The builder container targets `linux/amd64`. On Apple Silicon Macs, R8 minification under x86_64 emulation can OOM in a `6 GiB` Docker VM. Allocate at least `8 GiB` RAM to your Docker VM, run `.github/workflows/build-android.yml` on `ubuntu-latest`, or build natively with Flutter `3.44.5` (see [mobile/README.md](mobile/README.md)).

## Features & Limitations

`reMIND` is verified end-to-end against both the built-in mock LLM and live OpenAI-compatible providers (`scripts/verify-stack.py`), the automated clean-volume restore drill (`scripts/restore-drill.sh`), backend/Flutter/Wear unit tests in CI, and sideloaded Android phone + Wear OS devices running against a local Compose stack.

| Capability | Status | Notes |
| --- | --- | --- |
| Core backend, Kor/Postgres, Redis, Typesense, Qdrant | Supported | Single `docker compose up -d --build --wait` stack with healthchecks and `scheduler` background loops |
| Native auth, rate limiting, password reset | Supported | Email/password `/v1/auth/*` with JWT rotation, fail-closed secrets, `./scripts/init-env.sh`, `./scripts/reset-password.sh` |
| Unlimited plan / paywall bypass | Supported | `OMI_SELFHOST_UNLIMITED=true` enabled by default (`Plan & Usage` shows active access with no paywall) |
| Authenticated `/_local/storage`, inline audio merge & HTTPS proxy | Supported | Fail-closed signed URLs / Bearer JWTs, inline v3 conversation audio merge (no Cloud Tasks required), and `X-Forwarded-Proto` rewriting (`docs/REVERSE_PROXY.md`) |
| BYO LLM & embeddings + local document Q&A | Supported | OpenAI-compatible `/v1` via `llm-shim` (Ollama, vLLM, OpenRouter, MLX) + local `/v1/files` extraction |
| Local or external STT, speaker diarization, LID, TTS | Supported | CPU `whisper-small` default (`speech`), CUDA overlay (`docs/GPU.md`), Apple Silicon Metal overlay (`docs/APPLE_SILICON.md`), Kokoro TTS |
| Streamable HTTP MCP server & scoped keys | Supported | Granular CRUD/speaker/triage/`agents.notify` scopes, presets, `dry_run` previews, and approval-gated writes ([docs/MCP.md](docs/MCP.md)) |
| External agents, Voice Mode & async callbacks | Supported | OpenAI SSE + reMIND Agent Contract adapters, Option-A thread routing, 3-step per-agent TTS, Phone Voice Mode (`AUTO`/`HOLD`), and async `callback_ready` rings ([docs/AGENTS.md](docs/AGENTS.md)) |
| Interactive action approvals (Phone & Watch) | Supported | Server-side queue for gated MCP mutations and external agent actions with `Allow once` / `Deny` cards on both Android phone and Wear OS watch (plus REST fallback) |
| Backup, restore, upgrade & restore drill | Supported | `./scripts/backup.sh`, `./scripts/restore.sh`, `./scripts/upgrade.sh`, `./scripts/restore-drill.sh` (`docs/OPERATIONS.md`) |
| Android mobile client (`mobile/`) | Supported (Android only) | `reMIND` APK builder (`./scripts/build-android.sh` + CI), native auth, runtime Server URL, Ask-Agent chat & Phone Voice Mode, in-app Approvals sheet, Android Device Calendar sync, on-device Whisper STT, signed playback, firmware 3.0.21 ring parser |
| Wear OS watch companion (`wear/`) | Supported (Wear OS 3-6) | Silero VAD-gated Opus flash-buffered watch recorder (`./scripts/build-wear.sh` + unified CI), hands-free Codec voice calls with full-screen callback ringing, wrist approval cards, charging-only upload toggle, coexists with Omi pendant ([docs/WEAR_OS.md](docs/WEAR_OS.md)) |
| iOS mobile client | Not supported yet | Android-only currently; no iOS build or TestFlight packaging yet |
| Push notifications (FCM) | Disabled by design | Firebase, Crashlytics, PostHog, Intercom, Upgrader, and Google/Apple Sign-In SDKs are removed from the mobile build; local alerts stay on-device |
| Dream background agent sweeps | Opt-in (`DREAM_AGENT_ENABLED=true`) | Runs in `scheduler` during `DREAM_SWEEP_HOURS` (`1,2,3,4` local by default) on your BYO LLM (14B+/32K+ recommended) |
| macOS desktop app | Backend ready (`--profile desktop`); client planned | `desktop-backend` Compose profile + offline FluidAudio CoreML seeder ready; see [docs/DESKTOP.md](docs/DESKTOP.md) for remaining Swift native-auth seams |
| Maps/geocoding | Not included yet | No bundled maps/geocoding service yet |

## License

[MIT](LICENSE)
