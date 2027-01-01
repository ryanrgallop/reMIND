# Bring Your Own APIs & Hybrid Setups

You do not need a GPU or a high-RAM server to self-host **reMIND**.

Your server always owns the stateful core: PostgreSQL (`kor`, `pgvector` embeddings, and `pg_trgm` FTS search), Redis, local signed audio storage (`/_local/storage`), and native user auth. The four AI inference layers are independently configurable in `.env`, so you can self-host all four locally, offload all four to hosted APIs on a 4 GB VPS, or mix and match per layer.

## The Four Independent AI Layers

| Layer | `.env` Controls | Self-Hosted Options | Hosted API Options |
| --- | --- | --- | --- |
| **Chat / Memory LLM** | `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | Ollama, vLLM, oMLX, LM Studio, llama.cpp | OpenAI, OpenRouter, Groq, Together, Fireworks, Gemini OpenAI-compat |
| **Embeddings** | `EMBED_BASE_URL`, `EMBED_API_KEY`, `EMBED_MODEL`, `EMBED_DIMS` | Ollama (`nomic-embed-text`), vLLM (`bge-base`), MLX | OpenAI (`text-embedding-3-small`), OpenRouter, Voyage/Together OpenAI-compat |
| **Speech-to-Text (STT)** | `STT_MODE`, `STT_EXTERNAL_URL`, `STT_EXTERNAL_API_KEY`, `STT_MODEL` | Bundled `faster-whisper` (`local` CPU/CUDA), host MLX (`parakeet-mlx` / `qwen3-asr`) | OpenAI (`whisper-1`, `gpt-4o-transcribe`), Groq (`whisper-large-v3-turbo`), Fireworks |
| **Text-to-Speech (TTS)** | `TTS_MODE`, `TTS_EXTERNAL_URL`, `TTS_EXTERNAL_API_KEY`, `TTS_EXTERNAL_MODEL`, `TTS_EXTERNAL_VOICE` | Bundled `kokoro-onnx` (`local` CPU, ~350 MB RAM), host MLX Kokoro | OpenAI (`/v1/audio/speech`, `tts-1` / `gpt-4o-mini-tts`) |

> **Vector dimensions (`EMBED_DIMS`):** `pgvector` validates stored embeddings against `EMBED_DIMS` per `PINECONE_INDEX_NAME` (`768` for `nomic-embed-text`, `1536` for OpenAI `text-embedding-3-small`, `3072` for `Qwen3-Embedding-8B`). Pick your embedding provider before your first startup, or set a new `PINECONE_INDEX_NAME` / clear `omi_vectors` rows for that index and re-embed if you change dimensions later.

## Common Hardware & Deployment Recipes

### 1. Low-Spec VPS or Mini PC (4 GB RAM, No GPU) — Hosted OpenAI

Runs every AI layer through OpenAI while keeping your database, transcripts, memories, search indexes, and audio files on your own server:

```bash
./scripts/init-env.sh --provider openai
# Set LLM_API_KEY, EMBED_API_KEY, STT_EXTERNAL_API_KEY, TTS_EXTERNAL_API_KEY in .env
docker compose up -d --build --wait
```

For a **2 GB RAM VPS** where you also want to skip local CPU speaker diarization (WeSpeaker) and language detection (Whisper-base), add `--low-ram`:

```bash
./scripts/init-env.sh --provider openai --low-ram
```

### 2. Low-Cost Cloud Mix (OpenRouter + OpenAI Embeddings + Groq Whisper + Local Kokoro TTS)

Uses OpenRouter for flexible chat models, OpenAI for cheap embeddings, Groq for fast hosted Whisper STT, and bundled CPU Kokoro for free local TTS:

```bash
./scripts/init-env.sh --provider cloud
# Set LLM_API_KEY (OpenRouter), EMBED_API_KEY (OpenAI), STT_EXTERNAL_API_KEY (Groq) in .env
docker compose up -d --build --wait
```

### 3. Hybrid Local Voice + Hosted LLM (CPU Box, Zero Voice API Costs)

Keeps raw audio local on your own CPU (`faster-whisper` + `kokoro-onnx`) while using OpenRouter or OpenAI only for text summarization, memory extraction, and chat:

```bash
./scripts/init-env.sh --provider openrouter --embed openai --stt local --tts local
```

### 4. Mix and Match Any Layer Explicitly

Override any individual layer on top of any preset with `--llm`, `--embed`, `--stt`, `--tts`, and `--low-ram`:

```bash
# Example: Local Ollama LLM & embeddings, Groq cloud STT, local Kokoro TTS
./scripts/init-env.sh --provider ollama --stt groq

# Example: Groq Llama 3.3 chat, OpenAI embeddings, OpenAI Whisper STT, OpenAI TTS
./scripts/init-env.sh --provider openai --llm groq

# Example: Apple Silicon Mac (local MLX LLM + STT) with OpenAI embeddings
./scripts/init-env.sh --provider mlx --embed openai
```

## Manual `.env` Examples for Cloud Providers

### OpenAI (Chat, Embeddings, STT, TTS)

```env
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=sk-your-openai-key
LLM_MODEL=gpt-4o-mini
LLM_TIMEOUT_SECONDS=120

EMBED_BASE_URL=https://api.openai.com/v1
EMBED_API_KEY=sk-your-openai-key
EMBED_MODEL=text-embedding-3-small
EMBED_DIMS=1536

STT_MODE=external
STT_EXTERNAL_URL=https://api.openai.com/v1/audio/transcriptions
STT_EXTERNAL_API_KEY=sk-your-openai-key
STT_MODEL=whisper-1
# For gpt-4o-transcribe / gpt-4o-mini-transcribe (which return json instead of verbose_json):
# STT_MODEL=gpt-4o-mini-transcribe
# STT_EXTERNAL_RESPONSE_FORMAT=json

TTS_MODE=external
TTS_EXTERNAL_URL=https://api.openai.com/v1/audio/speech
TTS_EXTERNAL_API_KEY=sk-your-openai-key
TTS_EXTERNAL_MODEL=tts-1
TTS_EXTERNAL_VOICE=alloy
```

### Groq (Fast Hosted Whisper STT & Llama Chat)

```env
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=gsk_your-groq-key
LLM_MODEL=llama-3.3-70b-versatile
LLM_TIMEOUT_SECONDS=120

STT_MODE=external
STT_EXTERNAL_URL=https://api.groq.com/openai/v1/audio/transcriptions
STT_EXTERNAL_API_KEY=gsk_your-groq-key
STT_MODEL=whisper-large-v3-turbo
```

### OpenRouter (Chat & Embeddings)

```env
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_API_KEY=sk-or-v1-your-key
LLM_MODEL=qwen/qwen3-32b
LLM_TIMEOUT_SECONDS=120

EMBED_BASE_URL=https://openrouter.ai/api/v1
EMBED_API_KEY=sk-or-v1-your-key
EMBED_MODEL=openai/text-embedding-3-small
EMBED_DIMS=1536
```

## External STT & TTS Compatibility Notes

- **Cloud STT `keyterms` handling (`STT_EXTERNAL_SEND_KEYTERMS=auto`):** Local MLX STT servers accept a `keyterms` form field, while strict cloud OpenAI-compatible APIs reject unknown fields with `400`. In `auto` mode (default), `speech` sends `keyterms` to local/host endpoints and passes them through the standard OpenAI `prompt` field on public cloud hosts, with an automatic fallback retry if an endpoint rejects `keyterms` or `verbose_json`.
- **Cloud TTS voice mapping (`TTS_EXTERNAL_VOICE`):** Local Kokoro uses voice IDs such as `af_heart`. Set `TTS_EXTERNAL_VOICE` (for example `alloy`, `nova`, or `onyx`) when pointing `TTS_EXTERNAL_URL` at OpenAI `/v1/audio/speech`.
- **Disabling local CPU voice helpers (`LID_ENABLED` / `EMBEDDING_ENABLED`):** Even with `STT_MODE=external`, the `speech` container runs lightweight local WeSpeaker speaker diarization and Whisper-base language ID by default (~400 MB RAM). Set `LID_ENABLED=false` and `EMBEDDING_ENABLED=false` (or pass `--low-ram` to `init-env.sh`) on memory-constrained hosts if you want zero local ML weights loaded.
