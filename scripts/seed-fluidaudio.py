#!/usr/bin/env python3
"""Pre-seed macOS FluidAudio CoreML Parakeet models into the local Application Support cache.

The upstream macOS desktop client uses FluidAudio (`AsrModels.downloadAndLoad`) for on-device
speech recognition. When every required file is already present under:
  ~/Library/Application Support/FluidAudio/Models/<folder>
FluidAudio skips network downloads. Combined with pointing MODEL_REGISTRY_URL at a closed
loopback port, the desktop app stays offline during transcription and falls back to the
self-hosted backend speech path on any cache miss.

Usage:
  python3 scripts/seed-fluidaudio.py          # download missing files and verify sizes
  python3 scripts/seed-fluidaudio.py --check  # verify cache only, exit 1 if incomplete
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import urllib.request

CACHE = os.path.expanduser("~/Library/Application Support/FluidAudio/Models")
HF = "https://huggingface.co"

MODELS = {
    "parakeet-tdt-0.6b-v2": (
        "FluidInference/parakeet-tdt-0.6b-v2-coreml",
        [
            "Preprocessor.mlmodelc",
            "Encoder.mlmodelc",
            "Decoder.mlmodelc",
            "JointDecision.mlmodelc",
            "parakeet_vocab.json",
            "config.json",
        ],
    ),
    "parakeet-tdt-0.6b-v3": (
        "FluidInference/parakeet-tdt-0.6b-v3-coreml",
        [
            "Preprocessor.mlmodelc",
            "Encoder.mlmodelc",
            "Decoder.mlmodelc",
            "JointDecisionv3.mlmodelc",
            "parakeet_vocab.json",
            "config.json",
        ],
    ),
}


def wanted(repo: str, items: list[str]) -> list[dict]:
    with urllib.request.urlopen(f"{HF}/api/models/{repo}/tree/main?recursive=true", timeout=60) as resp:
        tree = json.load(resp)
    return [
        entry
        for entry in tree
        if entry.get("type") == "file"
        and any(entry["path"] == item or entry["path"].startswith(item + "/") for item in items)
    ]


def fetch(repo: str, path: str, dest: str) -> None:
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), prefix=".part-")
    try:
        with os.fdopen(fd, "wb") as out, urllib.request.urlopen(f"{HF}/{repo}/resolve/main/{path}", timeout=300) as resp:
            while chunk := resp.read(1 << 20):
                out.write(chunk)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    missing = 0
    for folder, (repo, items) in MODELS.items():
        files = wanted(repo, items)
        total = 0
        for entry in files:
            dest = os.path.join(CACHE, folder, entry["path"])
            size = int(entry["size"])
            total += size
            if os.path.isfile(dest) and os.path.getsize(dest) == size:
                continue
            if check_only:
                missing += 1
                print(f"missing {folder}/{entry['path']}")
                continue
            print(f"fetch {folder}/{entry['path']} ({size} bytes)")
            fetch(repo, entry["path"], dest)
            if os.path.getsize(dest) != size:
                sys.stderr.write(f"size mismatch after download: {dest}\n")
                return 1
        print(f"{folder}: {len(files)} files, {total / 1e6:.0f} MB")
    if missing:
        sys.stderr.write(f"{missing} files missing\n")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
