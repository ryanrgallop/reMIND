# Desktop App Architecture & Status (macOS)

This document covers what is already wired in `omi-selfhost` for the Omi macOS desktop app (`desktop/macos` in upstream `BasedHardware/omi`), and the remaining client-side patches required before a standalone self-hosted macOS build is packaged.

## 1. Backend Support (Ready Today via Compose Profile)

Upstream's macOS desktop client talks to two HTTP APIs:

1. **Main backend (`omi-backend`, `127.0.0.1:8000`)** — conversations, memories, transcripts, live audio streaming, native auth (`/v1/auth/*`), and `/_local/storage`.
2. **Desktop backend (`desktop-backend`, `127.0.0.1:8001`)** — FastAPI companion (`backend/desktop_backend.py`) serving desktop chat/proxy, desktop realtime hooks, screen-crisp endpoints, release manifests, and desktop feature flags.

`omi-selfhost` ships an opt-in Docker Compose profile (`desktop`) that runs `desktop-backend` out of the same `omi-selfhost-runtime:local` image using `services/scheduler/desktop_asgi_shim.py`:

```bash
docker compose --profile desktop up -d --wait
curl -fsS http://127.0.0.1:8001/healthz/live
```

Key behaviors of `desktop-backend` in `omi-selfhost`:

- **Native auth without Google ADC:** `desktop_asgi_shim.py` initializes Firebase Admin with the anonymous self-hosted credential bridge (`OMI_AUTH_MODE=native`), matching `omi-backend`, and mounts `/v1/auth/*` through `routers.auth`.
- **No accidental cloud LLM egress:** `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, and `DEEPGRAM_API_KEY` are blanked and `USE_VERTEX_AI=false`. OpenAI-compatible traffic routes through `omi-backend`'s embedded `llm-shim` (`http://omi-backend:8085/v1`).
- **Port override:** Bind host and port are controlled by `OMI_DESKTOP_BACKEND_BIND_HOST` (default `127.0.0.1`) and `OMI_DESKTOP_BACKEND_PORT` (default `8001`).

## 2. On-Device macOS Speech Cache (FluidAudio CoreML)

The macOS desktop client uses FluidAudio CoreML (`parakeet-tdt-0.6b-v2` for English and `parakeet-tdt-0.6b-v3` for 25 European languages) for local microphone/system-audio transcription.

To pre-seed the local cache under `~/Library/Application Support/FluidAudio/Models/` so the app does not fetch weights from Hugging Face at runtime:

```bash
python3 scripts/seed-fluidaudio.py
python3 scripts/seed-fluidaudio.py --check
```

When launching the desktop app, point `MODEL_REGISTRY_URL` at a closed loopback port (for example `http://127.0.0.1:19097`) so any cache miss fails locally and falls back to the self-hosted backend speech path instead of contacting Hugging Face.

## 3. Remaining Client Work for a Self-Hosted macOS App (`desktop/patches/`)

Upstream `desktop/macos` already supports a local profile (`OMI_DESKTOP_LOCAL_PROFILE=1`, `OMI_PYTHON_API_URL`, `OMI_DESKTOP_API_URL`, `OMI_AUTH_API_URL`), and builds on macOS using Apple's Command Line Tools SDK (`swift build --package-path Desktop -Xswiftc -emit-const-values`) when App Intents / Siri sources are compiled out on Swift 6.4.

To ship a self-hosted macOS client (`reMIND Desktop`) that works with `omi-selfhost` out of the box without running a Firebase Auth Emulator, the following Swift seams need a patch series under `desktop/patches/`:

| Area | Upstream File(s) | Change Needed for `omi-selfhost` |
| --- | --- | --- |
| Native `/v1/auth/*` login & token refresh | `desktop/macos/Desktop/Sources/AuthService.swift` | Replace the local-profile `identitytoolkit.googleapis.com` emulator REST call (`signInWithPasswordViaAuthEmulator`) with native `POST /v1/auth/login`, `POST /v1/auth/register`, and `POST /v1/auth/refresh` against `OMI_AUTH_API_URL`, plus an in-app server URL + email/password login sheet |
| Swift 6.4 CLI toolchain compatibility (no Xcode required) | `desktop/macos/Desktop/Package.swift`, `SiriIntegrationSettings.swift`, `desktop/macos/run.sh` | Gate App Intents / Siri targets behind an env toggle (for example `OMI_SELFHOST_NO_SIRI=1`) and allow host Homebrew `ffmpeg` fallback (`audit-desktop-bundle-deps.sh`) |
| Self-hosted provider & timeout defaults | `AIProvider.swift`, `ChatProvider.swift`, `APIClient+Memories.swift` | Hide cloud-only subscription/referral entries in self-hosted mode and raise managed synthesis timeout from 60s to 170s for local 14B–32B models |
| Local extension catalog & offline registry | `scripts/local-profile-env.sh`, `ExtensionCatalogService.swift` | Pass `MODEL_REGISTRY_URL` into the app bundle `.env` and allow pointing extension catalog lookups at a local mirror or disabling remote catalog fetches |
| Code signing for persistent macOS TCC grants | `desktop/macos/run.sh` | Document or automate a stable local signing identity (ad-hoc signing resets Screen Recording and Microphone TCC permissions on every rebuild) |

## 4. Non-Goals for v0.2

- **Windows desktop (`desktop/windows`)** is not yet scoped; the Electron client shares the same `desktop-backend` API contract and will follow once the macOS native-auth seam is verified.
- **Managed cloud agent VMs (`desktop_agent_vm`)** require GCP Compute Engine credentials and are intentionally inactive in `omi-selfhost`.
