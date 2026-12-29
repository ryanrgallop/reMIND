#!/usr/bin/env python3
"""Smoke test for scripts/mock-agent-server.py covering both adapters and approvals."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _req(url: str, *, method: str = "GET", body: dict | None = None, token: str | None = None) -> tuple[int, bytes]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json, text/event-stream"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, resp.read()


def main() -> int:
    port = _pick_free_port()
    token = "smoke-secret-token"
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mock-agent-server.py")
    proc = subprocess.Popen(
        [
            sys.executable,
            script,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--auth-token",
            token,
            "--enable-approvals",
            "--chunk-delay-ms",
            "0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(40):
            try:
                status, _ = _req(f"{base}/health")
                if status == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("mock-agent-server did not become healthy")

        status, raw = _req(f"{base}/agent.json", token=token)
        assert status == 200
        manifest = json.loads(raw)
        assert manifest["capabilities"]["approvals"] is True
        assert manifest["capabilities"]["native_tts"] is True

        status, avatar = _req(f"{base}/avatar.png", token=token)
        assert status == 200 and avatar.startswith(b"\x89PNG")

        status, wav = _req(f"{base}/tts/speak", method="POST", body={"text": "Hello from smoke test"}, token=token)
        assert status == 200 and wav.startswith(b"RIFF")

        status, sse = _req(
            f"{base}/turns",
            method="POST",
            body={"prompt": "Please approve this action", "stream": True},
            token=token,
        )
        assert status == 200
        sse_text = sse.decode("utf-8")
        assert "event: approval_request" in sse_text
        assert "event: done" in sse_text

        status, raw = _req(
            f"{base}/v1/chat/completions",
            method="POST",
            body={"messages": [{"role": "user", "content": "Please approve this"}], "stream": False},
            token=token,
        )
        assert status == 200
        assert json.loads(raw)["choices"][0]["message"]["content"]

        # Streaming OpenAI chat completions with --enable-approvals must not crash with NameError.
        status, openai_sse = _req(
            f"{base}/v1/chat/completions",
            method="POST",
            body={"messages": [{"role": "user", "content": "Please approve this"}], "stream": True},
            token=token,
        )
        assert status == 200
        openai_text = openai_sse.decode("utf-8")
        assert "data: [DONE]" in openai_text
        assert "event: approval_request" not in openai_text

        print("mock-agent-server smoke test passed")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
