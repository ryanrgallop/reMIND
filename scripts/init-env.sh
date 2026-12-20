#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() {
  cat <<'EOF'
Usage: scripts/init-env.sh [options]

Generate a .env file from .env.example with cryptographically random secrets
(OMI_ENCRYPTION_SECRET, OMI_AUTH_JWT_SECRET, POSTGRES_PASSWORD, TYPESENSE_API_KEY)
and a ready-to-use local, hybrid, or hosted-API provider configuration.

Refuses to overwrite an existing .env file unless --force is passed.

Options:
      --provider NAME  Base preset:
                         ollama     (default) Local Ollama LLM + embeddings, local CPU voice
                         vllm       Local vLLM LLM + embeddings, local CPU voice
                         openrouter OpenRouter LLM + local Ollama embeddings + local CPU voice
                         openai     Hosted OpenAI for all 4 layers (chat, embeddings, STT, TTS)
                         cloud      Hosted mix: OpenRouter chat, OpenAI embeddings, Groq STT, local Kokoro TTS
                         mlx        Apple Silicon Metal host-bridge (use with docker-compose.mlx.yml)
      --llm NAME       Override chat LLM layer: ollama | vllm | openrouter | openai | groq | mlx
      --embed NAME     Override embeddings layer: ollama | vllm | openai | openrouter | mlx
      --stt NAME       Override speech-to-text layer: local | openai | groq | mlx
      --tts NAME       Override text-to-speech layer: local | openai | mlx
      --low-ram        Disable local CPU LID and speaker-embedding models (for 2-4 GB VPS hosts)
  -o, --output PATH    Destination env file (default: ./.env)
  -f, --force          Overwrite existing destination file
  -h, --help           Show this help message
EOF
}

die() {
  printf '[init-env ERROR] %s\n' "$*" >&2
  exit 1
}

PROVIDER="ollama"
LLM_OVERRIDE=""
EMBED_OVERRIDE=""
STT_OVERRIDE=""
TTS_OVERRIDE=""
LOW_RAM=0
OUTPUT_FILE="$ROOT_DIR/.env"
FORCE=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --provider)
      [ "$#" -ge 2 ] || die "Missing argument for $1"
      PROVIDER="$2"
      shift 2
      ;;
    --provider=*)
      PROVIDER="${1#*=}"
      shift
      ;;
    --llm)
      [ "$#" -ge 2 ] || die "Missing argument for $1"
      LLM_OVERRIDE="$2"
      shift 2
      ;;
    --llm=*)
      LLM_OVERRIDE="${1#*=}"
      shift
      ;;
    --embed)
      [ "$#" -ge 2 ] || die "Missing argument for $1"
      EMBED_OVERRIDE="$2"
      shift 2
      ;;
    --embed=*)
      EMBED_OVERRIDE="${1#*=}"
      shift
      ;;
    --stt)
      [ "$#" -ge 2 ] || die "Missing argument for $1"
      STT_OVERRIDE="$2"
      shift 2
      ;;
    --stt=*)
      STT_OVERRIDE="${1#*=}"
      shift
      ;;
    --tts)
      [ "$#" -ge 2 ] || die "Missing argument for $1"
      TTS_OVERRIDE="$2"
      shift 2
      ;;
    --tts=*)
      TTS_OVERRIDE="${1#*=}"
      shift
      ;;
    --low-ram)
      LOW_RAM=1
      shift
      ;;
    -o|--output)
      [ "$#" -ge 2 ] || die "Missing argument for $1"
      OUTPUT_FILE="$2"
      shift 2
      ;;
    -f|--force)
      FORCE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown option: $1"
      ;;
  esac
done

case "$PROVIDER" in
  ollama|vllm|openrouter|openai|cloud|mlx) ;;
  *)
    die "Unsupported --provider '$PROVIDER' (expected ollama, vllm, openrouter, openai, cloud, or mlx)"
    ;;
esac

if [ -n "$LLM_OVERRIDE" ]; then
  case "$LLM_OVERRIDE" in
    ollama|vllm|openrouter|openai|groq|mlx) ;;
    *) die "Unsupported --llm '$LLM_OVERRIDE' (expected ollama, vllm, openrouter, openai, groq, or mlx)" ;;
  esac
fi

if [ -n "$EMBED_OVERRIDE" ]; then
  case "$EMBED_OVERRIDE" in
    ollama|vllm|openai|openrouter|mlx) ;;
    *) die "Unsupported --embed '$EMBED_OVERRIDE' (expected ollama, vllm, openai, openrouter, or mlx)" ;;
  esac
fi

if [ -n "$STT_OVERRIDE" ]; then
  case "$STT_OVERRIDE" in
    local|openai|groq|mlx) ;;
    *) die "Unsupported --stt '$STT_OVERRIDE' (expected local, openai, groq, or mlx)" ;;
  esac
fi

if [ -n "$TTS_OVERRIDE" ]; then
  case "$TTS_OVERRIDE" in
    local|openai|mlx) ;;
    *) die "Unsupported --tts '$TTS_OVERRIDE' (expected local, openai, or mlx)" ;;
  esac
fi

command -v python3 >/dev/null 2>&1 || die "python3 is required"

TEMPLATE_FILE="$ROOT_DIR/.env.example"
[ -f "$TEMPLATE_FILE" ] || die "Template file not found: $TEMPLATE_FILE"

if [ -e "$OUTPUT_FILE" ] && [ "$FORCE" -ne 1 ]; then
  die "$OUTPUT_FILE already exists; refusing to overwrite without --force"
fi

OUT_DIR="$(dirname "$OUTPUT_FILE")"
mkdir -p "$OUT_DIR"

TMP_FILE="$(mktemp "$OUT_DIR/.env.init.XXXXXX")"
chmod 600 "$TMP_FILE"
cleanup() {
  rm -f "$TMP_FILE"
}
trap cleanup EXIT

PLACEHOLDERS="$(python3 - "$TEMPLATE_FILE" "$TMP_FILE" "$PROVIDER" "$LLM_OVERRIDE" "$EMBED_OVERRIDE" "$STT_OVERRIDE" "$TTS_OVERRIDE" "$LOW_RAM" <<'PY'
from __future__ import annotations

import secrets
import sys
from pathlib import Path

template_path = Path(sys.argv[1])
out_path = Path(sys.argv[2])
provider = sys.argv[3]
llm_override = sys.argv[4]
embed_override = sys.argv[5]
stt_override = sys.argv[6]
tts_override = sys.argv[7]
low_ram = sys.argv[8] == "1"

PRESETS: dict[str, tuple[str, str, str, str]] = {
    "ollama": ("ollama", "ollama", "local", "local"),
    "vllm": ("vllm", "vllm", "local", "local"),
    "openrouter": ("openrouter", "ollama", "local", "local"),
    "openai": ("openai", "openai", "openai", "openai"),
    "cloud": ("openrouter", "openai", "groq", "local"),
    "mlx": ("mlx", "mlx", "mlx", "local"),
}

base_llm, base_embed, base_stt, base_tts = PRESETS[provider]
llm_choice = llm_override or base_llm
embed_choice = embed_override or base_embed
stt_choice = stt_override or base_stt
tts_choice = tts_override or base_tts

LLM_PROFILES: dict[str, dict[str, str]] = {
    "ollama": {
        "LLM_BASE_URL": "http://host.docker.internal:11434/v1",
        "LLM_API_KEY": "local",
        "LLM_MODEL": "qwen3:32b",
        "LLM_TIMEOUT_SECONDS": "300",
    },
    "vllm": {
        "LLM_BASE_URL": "http://host.docker.internal:8001/v1",
        "LLM_API_KEY": "local",
        "LLM_MODEL": "Qwen/Qwen3-32B-AWQ",
        "LLM_TIMEOUT_SECONDS": "300",
    },
    "openrouter": {
        "LLM_BASE_URL": "https://openrouter.ai/api/v1",
        "LLM_API_KEY": "sk-or-v1-your-key",
        "LLM_MODEL": "qwen/qwen3-32b",
        "LLM_TIMEOUT_SECONDS": "120",
    },
    "openai": {
        "LLM_BASE_URL": "https://api.openai.com/v1",
        "LLM_API_KEY": "sk-your-openai-key",
        "LLM_MODEL": "gpt-4o-mini",
        "LLM_TIMEOUT_SECONDS": "120",
    },
    "groq": {
        "LLM_BASE_URL": "https://api.groq.com/openai/v1",
        "LLM_API_KEY": "gsk_your-groq-key",
        "LLM_MODEL": "llama-3.3-70b-versatile",
        "LLM_TIMEOUT_SECONDS": "120",
    },
    "mlx": {
        "LLM_BASE_URL": "http://host.docker.internal:8800/v1",
        "LLM_API_KEY": "local",
        "LLM_MODEL": "mlx-community/Qwen3-30B-A3B-4bit",
        "LLM_TIMEOUT_SECONDS": "300",
    },
}

EMBED_PROFILES: dict[str, dict[str, str]] = {
    "ollama": {
        "EMBED_BASE_URL": "http://host.docker.internal:11434/v1",
        "EMBED_API_KEY": "local",
        "EMBED_MODEL": "nomic-embed-text",
        "EMBED_DIMS": "768",
    },
    "vllm": {
        "EMBED_BASE_URL": "http://host.docker.internal:8002/v1",
        "EMBED_API_KEY": "local",
        "EMBED_MODEL": "BAAI/bge-base-en-v1.5",
        "EMBED_DIMS": "768",
    },
    "openai": {
        "EMBED_BASE_URL": "https://api.openai.com/v1",
        "EMBED_API_KEY": "sk-your-openai-key",
        "EMBED_MODEL": "text-embedding-3-small",
        "EMBED_DIMS": "1536",
    },
    "openrouter": {
        "EMBED_BASE_URL": "https://openrouter.ai/api/v1",
        "EMBED_API_KEY": "sk-or-v1-your-key",
        "EMBED_MODEL": "openai/text-embedding-3-small",
        "EMBED_DIMS": "1536",
    },
    "mlx": {
        "EMBED_BASE_URL": "http://host.docker.internal:11434/v1",
        "EMBED_API_KEY": "local",
        "EMBED_MODEL": "nomic-embed-text",
        "EMBED_DIMS": "768",
    },
}

STT_PROFILES: dict[str, dict[str, str]] = {
    "local": {
        "STT_MODE": "local",
        "STT_EXTERNAL_URL": "http://host.docker.internal:19081",
        "STT_EXTERNAL_API_KEY": "",
        "STT_MODEL": "whisper-small",
    },
    "openai": {
        "STT_MODE": "external",
        "STT_EXTERNAL_URL": "https://api.openai.com/v1/audio/transcriptions",
        "STT_EXTERNAL_API_KEY": "sk-your-openai-key",
        "STT_MODEL": "whisper-1",
    },
    "groq": {
        "STT_MODE": "external",
        "STT_EXTERNAL_URL": "https://api.groq.com/openai/v1/audio/transcriptions",
        "STT_EXTERNAL_API_KEY": "gsk_your-groq-key",
        "STT_MODEL": "whisper-large-v3-turbo",
    },
    "mlx": {
        "STT_MODE": "external",
        "STT_EXTERNAL_URL": "http://host.docker.internal:19081",
        "STT_EXTERNAL_API_KEY": "",
        "STT_MODEL": "mlx-community/parakeet-tdt-0.6b-v3",
    },
}

TTS_PROFILES: dict[str, dict[str, str]] = {
    "local": {
        "TTS_MODE": "local",
        "TTS_EXTERNAL_URL": "http://host.docker.internal:8081/v1/audio/speech",
        "TTS_EXTERNAL_API_KEY": "",
        "TTS_EXTERNAL_MODEL": "kokoro",
    },
    "openai": {
        "TTS_MODE": "external",
        "TTS_EXTERNAL_URL": "https://api.openai.com/v1/audio/speech",
        "TTS_EXTERNAL_API_KEY": "sk-your-openai-key",
        "TTS_EXTERNAL_MODEL": "tts-1",
        "TTS_EXTERNAL_VOICE": "alloy",
    },
    "mlx": {
        "TTS_MODE": "external",
        "TTS_EXTERNAL_URL": "http://host.docker.internal:8081/v1/audio/speech",
        "TTS_EXTERNAL_API_KEY": "",
        "TTS_EXTERNAL_MODEL": "kokoro",
    },
}

replacements: dict[str, str] = {
    "OMI_ENCRYPTION_SECRET": secrets.token_hex(32),
    "OMI_AUTH_JWT_SECRET": secrets.token_hex(32),
    "POSTGRES_PASSWORD": secrets.token_hex(24),
    "TYPESENSE_API_KEY": secrets.token_hex(24),
}
replacements.update(LLM_PROFILES[llm_choice])
replacements.update(EMBED_PROFILES[embed_choice])
replacements.update(STT_PROFILES[stt_choice])
replacements.update(TTS_PROFILES[tts_choice])

if low_ram:
    replacements["LID_ENABLED"] = "false"
    replacements["EMBEDDING_ENABLED"] = "false"

extra_lines: list[str] = []
if provider == "mlx" or "mlx" in {llm_choice, embed_choice, stt_choice, tts_choice}:
    extra_lines = [
        "",
        "# --- Apple Silicon MLX Overlay (docker-compose.mlx.yml) ---",
        f"MLX_LLM_BASE_URL={replacements['LLM_BASE_URL']}",
        f"MLX_LLM_API_KEY={replacements['LLM_API_KEY']}",
        f"MLX_LLM_MODEL={replacements['LLM_MODEL']}",
        f"MLX_EMBED_BASE_URL={replacements['EMBED_BASE_URL']}",
        f"MLX_EMBED_API_KEY={replacements['EMBED_API_KEY']}",
        f"MLX_EMBED_MODEL={replacements['EMBED_MODEL']}",
        f"MLX_STT_MODE={replacements['STT_MODE']}",
        f"MLX_STT_URL={replacements['STT_EXTERNAL_URL']}",
        f"MLX_STT_MODEL={replacements['STT_MODEL']}",
    ]

header = (
    f"# Generated by scripts/init-env.sh "
    f"(provider={provider}, llm={llm_choice}, embed={embed_choice}, stt={stt_choice}, tts={tts_choice}"
    f"{', low-ram' if low_ram else ''})"
)
lines = template_path.read_text(encoding="utf-8").splitlines()
out_lines: list[str] = [header]
seen: set[str] = set()

for idx, line in enumerate(lines):
    if idx < 2 and line.startswith("# "):
        continue
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in line:
        key = line.split("=", 1)[0].strip()
        if key in replacements:
            out_lines.append(f"{key}={replacements[key]}")
            seen.add(key)
            continue
    out_lines.append(line)

for key, val in replacements.items():
    if key not in seen:
        out_lines.append(f"{key}={val}")

out_lines.extend(extra_lines)
out_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

placeholder_keys = [
    k for k in ("LLM_API_KEY", "EMBED_API_KEY", "STT_EXTERNAL_API_KEY", "TTS_EXTERNAL_API_KEY")
    if "your-" in replacements.get(k, "")
]
print(" ".join(placeholder_keys))
PY
)"

chmod 600 "$TMP_FILE"
mv -f "$TMP_FILE" "$OUTPUT_FILE"
chmod 600 "$OUTPUT_FILE"

printf 'Generated %s (provider=%s, permissions=0600).\n' "$OUTPUT_FILE" "$PROVIDER"
printf 'Keep OMI_ENCRYPTION_SECRET and OMI_AUTH_JWT_SECRET backed up in a safe vault.\n'
if [ -n "$PLACEHOLDERS" ]; then
  printf 'Next: replace placeholder API key(s) in %s before starting: %s\n' "$OUTPUT_FILE" "$PLACEHOLDERS"
fi
if [ "$PROVIDER" = "mlx" ] || [ "$LLM_OVERRIDE" = "mlx" ] || [ "$STT_OVERRIDE" = "mlx" ] || [ "$TTS_OVERRIDE" = "mlx" ]; then
  printf 'Start with: docker compose -f docker-compose.yml -f docker-compose.mlx.yml up -d --wait\n'
fi
