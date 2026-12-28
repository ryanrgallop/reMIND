#!/usr/bin/env python3
"""Minimal stdlib reference server implementing the reMIND Agent Contract.

Zero third-party dependencies. Intended for local self-testing and as a
starting point for custom agent adapters.

Implements:
  - GET  /health               Unauthenticated liveness probe
  - GET  /agent.json           reMIND Agent Contract capability manifest
  - GET  /avatar.png           Generated 64x64 PNG avatar
  - POST /turns                reMIND Agent Contract SSE + JSON turn endpoint
  - POST /tts/speak            Native WAV speech synthesis (optional)
  - GET  /v1/models            OpenAI-compatible model listing (for adapter="openai")
  - POST /v1/chat/completions  OpenAI-compatible SSE + JSON chat completions

Examples:
  python3 scripts/mock-agent-server.py --port 8765
  python3 scripts/mock-agent-server.py --port 8765 --auth-token test-secret
  python3 scripts/mock-agent-server.py --port 8765 --no-native-tts --voice-id af_heart
"""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import signal
import struct
import sys
import threading
import time
from typing import Any, Optional
from urllib.parse import urlparse
import uuid
import wave
import zlib


def _build_avatar_png(size: int = 64) -> bytes:
    """Generate a valid RGBA PNG badge using only Python stdlib."""
    rows: list[bytes] = []
    center = (size - 1) / 2.0
    outer_r = size * 0.45
    inner_r = size * 0.22

    for y in range(size):
        row = bytearray([0])
        dy = y - center
        for x in range(size):
            dx = x - center
            dist = math.hypot(dx, dy)
            if dist <= inner_r:
                row.extend((56, 189, 248, 255))
            elif dist <= outer_r:
                row.extend((15, 23, 42, 255))
            else:
                row.extend((226, 232, 240, 255))
        rows.append(bytes(row))

    raw = b"".join(rows)

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(raw, level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _synthesize_wav(text: str, *, sample_rate: int = 16000) -> bytes:
    """Generate a short deterministic 16-bit mono PCM WAV tone for testing."""
    duration_s = min(0.6, max(0.25, 0.2 + len(text) * 0.004))
    n_samples = int(sample_rate * duration_s)
    fade_samples = min(int(sample_rate * 0.02), n_samples // 4)
    freq_hz = 440.0 + (sum(ord(ch) for ch in text[:16]) % 5) * 40.0

    pcm = bytearray()
    for i in range(n_samples):
        env = 1.0
        if i < fade_samples:
            env = i / max(1, fade_samples)
        elif i >= n_samples - fade_samples:
            env = (n_samples - 1 - i) / max(1, fade_samples)
        sample = int(0.25 * env * 32767 * math.sin(2.0 * math.pi * freq_hz * i / sample_rate))
        pcm.extend(struct.pack("<h", max(-32768, min(32767, sample))))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def _split_chunks(text: str, chunk_size: int = 24) -> list[str]:
    if not text:
        return []
    return [text[i : i + chunk_size] for i in range(0, len(text), chunk_size)]


class MockAgentState:
    def __init__(
        self,
        *,
        display_name: str,
        voice_id: str,
        native_tts: bool,
        model: str,
        auth_header_name: Optional[str],
        auth_header_value: Optional[str],
        chunk_delay_s: float,
        simulate_tool: bool,
        enable_approvals: bool = False,
    ) -> None:
        self.display_name = display_name
        self.voice_id = voice_id
        self.native_tts = native_tts
        self.model = model
        self.auth_header_name = auth_header_name
        self.auth_header_value = auth_header_value
        self.chunk_delay_s = chunk_delay_s
        self.simulate_tool = simulate_tool
        self.enable_approvals = enable_approvals
        self.avatar_png = _build_avatar_png(64)
        self._lock = threading.Lock()
        self.threads: dict[str, list[dict[str, str]]] = {}
        self.approval_decisions: dict[str, dict[str, Any]] = {}

    def manifest(self) -> dict[str, Any]:
        return {
            "display_name": self.display_name,
            "avatar_url": "/avatar.png",
            "voice_id": self.voice_id,
            "capabilities": {
                "chat": True,
                "streaming": True,
                "native_tts": self.native_tts,
                "threads": True,
                "approvals": self.enable_approvals,
            },
        }

    def check_auth(self, headers: Any) -> bool:
        if not self.auth_header_name or self.auth_header_value is None:
            return True
        actual = headers.get(self.auth_header_name)
        return actual is not None and actual.strip() == self.auth_header_value

    def record_turn(
        self,
        prompt: str,
        *,
        thread_mode: str = "main",
        external_thread_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> tuple[str, str]:
        mode = (thread_mode or "main").strip().lower()
        existing_tid = external_thread_id.strip() if isinstance(external_thread_id, str) and external_thread_id.strip() else None

        if mode == "new":
            thread_id = f"mock-thread-{uuid.uuid4().hex[:12]}"
        elif existing_tid:
            thread_id = existing_tid
        elif mode == "dedicated":
            suffix = (session_id or uuid.uuid4().hex[:8]).strip()
            thread_id = f"mock-dedicated-{suffix}"
        else:
            thread_id = "mock-thread-main"

        with self._lock:
            history = self.threads.setdefault(thread_id, [])
            prior_prompt = history[-1]["prompt"] if history else None
            turn_number = len(history) + 1
            reply = f"[{self.display_name} | thread={thread_id} | turn={turn_number}] Received: {prompt}"
            if prior_prompt:
                snippet = prior_prompt[:40]
                reply += f" (previous: {snippet})"
            history.append({"prompt": prompt, "reply": reply})

        return thread_id, reply

    def thread_count(self) -> int:
        with self._lock:
            return len(self.threads)


class MockAgentServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], state: MockAgentState) -> None:
        self.state = state
        super().__init__(server_address, MockAgentHandler)


class MockAgentHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[mock-agent] {self.address_string()} - {format % args}\n")

    def _state(self) -> MockAgentState:
        return self.server.state  # type: ignore[attr-defined]

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> Optional[dict[str, Any]]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
            return None
        if length < 0 or length > 2 * 1024 * 1024:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Request body too large"})
            return None
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Malformed JSON body"})
            return None
        if not isinstance(parsed, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON body must be an object"})
            return None
        return parsed

    def _require_auth(self) -> bool:
        if self._state().check_auth(self.headers):
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
        return False

    def _wants_sse(self, *, default: bool = True) -> bool:
        accept = (self.headers.get("Accept") or "").lower()
        if "text/event-stream" in accept:
            return True
        if "application/json" in accept and "text/event-stream" not in accept:
            return False
        return default

    def _start_sse(self, *, extra_headers: Optional[dict[str, str]] = None) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()

    def _write_sse(self, event: Optional[str], data: Any) -> None:
        lines: list[str] = []
        if event:
            lines.append(f"event: {event}")
        payload = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"))
        for line in payload.splitlines() or [""]:
            lines.append(f"data: {line}")
        frame = ("\n".join(lines) + "\n\n").encode("utf-8")
        self.wfile.write(frame)
        self.wfile.flush()

    def do_GET(self) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        state = self._state()

        if path == "/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "display_name": state.display_name,
                    "native_tts": state.native_tts,
                    "threads_count": state.thread_count(),
                },
            )
            return

        if not self._require_auth():
            return

        if path == "/agent.json":
            self._send_json(HTTPStatus.OK, state.manifest())
            return

        if path == "/avatar.png":
            self._send_bytes(HTTPStatus.OK, state.avatar_png, "image/png")
            return

        if path == "/v1/models":
            self._send_json(
                HTTPStatus.OK,
                {
                    "object": "list",
                    "data": [{"id": state.model, "object": "model", "owned_by": "mock-agent"}],
                },
            )
            return

        if path == "/approvals":
            with state._lock:
                decisions = dict(state.approval_decisions)
            self._send_json(HTTPStatus.OK, {"decisions": decisions})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        if not self._require_auth():
            return

        if path == "/turns":
            self._handle_remind_turn()
            return

        if path == "/tts/speak":
            self._handle_tts_speak()
            return

        if path.startswith("/approvals/") and path.endswith("/decision"):
            self._handle_approval_decision(path)
            return

        if path == "/v1/chat/completions":
            self._handle_openai_chat_completions()
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def _handle_remind_turn(self) -> None:
        body = self._read_json_body()
        if body is None:
            return
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "prompt is required"})
            return

        state = self._state()
        thread_mode = str(body.get("thread_mode") or "main")
        external_thread_id = body.get("external_thread_id")
        session_id = body.get("session_id") or self.headers.get("X-Session-Id")
        thread_id, reply = state.record_turn(
            prompt.strip(),
            thread_mode=thread_mode,
            external_thread_id=external_thread_id if isinstance(external_thread_id, str) else None,
            session_id=session_id if isinstance(session_id, str) else None,
        )

        extra_headers = {"X-External-Thread-Id": thread_id}
        if not self._wants_sse(default=True):
            self._send_json(
                HTTPStatus.OK,
                {
                    "text": reply,
                    "external_thread_id": thread_id,
                    "finish_reason": "stop",
                },
                extra_headers=extra_headers,
            )
            return

        self._start_sse(extra_headers=extra_headers)
        try:
            self._write_sse("status", {"text": "Thinking...", "external_thread_id": thread_id})
            if state.chunk_delay_s > 0:
                time.sleep(state.chunk_delay_s)

            if state.simulate_tool:
                self._write_sse(
                    "tool",
                    {
                        "name": "mock_context_lookup",
                        "status": "running",
                        "text": "Checking thread context",
                        "external_thread_id": thread_id,
                    },
                )
                if state.chunk_delay_s > 0:
                    time.sleep(state.chunk_delay_s)

            if state.enable_approvals and "approve" in prompt.lower():
                ext_appr_id = f"mock-appr-{uuid.uuid4().hex[:8]}"
                self._write_sse(
                    "approval_request",
                    {
                        "approval_id": ext_appr_id,
                        "title": "Confirm proposed action",
                        "summary": f"Execute requested action for: {prompt.strip()[:120]}",
                        "action_type": "mock_confirmed_action",
                        "arguments": {"prompt": prompt.strip()[:80]},
                        "callback_url": f"/approvals/{ext_appr_id}/decision",
                        "external_thread_id": thread_id,
                    },
                )
                if state.chunk_delay_s > 0:
                    time.sleep(state.chunk_delay_s)

            for piece in _split_chunks(reply, chunk_size=24):
                self._write_sse("delta", {"text": piece, "external_thread_id": thread_id})
                if state.chunk_delay_s > 0:
                    time.sleep(state.chunk_delay_s)

            self._write_sse(
                "done",
                {
                    "text": reply,
                    "external_thread_id": thread_id,
                    "finish_reason": "stop",
                },
            )
        except (BrokenPipeError, ConnectionResetError):
            return

    def _handle_tts_speak(self) -> None:
        state = self._state()
        if not state.native_tts:
            self._send_json(HTTPStatus.NOT_IMPLEMENTED, {"error": "Native TTS is disabled on this mock server"})
            return

        body = self._read_json_body()
        if body is None:
            return
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "text is required"})
            return

        wav_bytes = _synthesize_wav(text.strip())
        self._send_bytes(HTTPStatus.OK, wav_bytes, "audio/wav")

    def _handle_approval_decision(self, path: str) -> None:
        body = self._read_json_body()
        if body is None:
            return
        parts = [p for p in path.split("/") if p]
        approval_id = parts[1] if len(parts) >= 3 else str(body.get("approval_id") or "")
        decision = str(body.get("decision") or "").strip()
        if decision not in ("allow_once", "deny"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "decision must be allow_once or deny"})
            return
        record = {
            "approval_id": approval_id,
            "decision": decision,
            "decided_via": body.get("decided_via") or "api",
            "remind_approval_id": body.get("remind_approval_id"),
            "received_at": int(time.time()),
        }
        state = self._state()
        with state._lock:
            state.approval_decisions[approval_id] = record
        self._send_json(HTTPStatus.OK, {"ok": True, **record})

    def _handle_openai_chat_completions(self) -> None:
        body = self._read_json_body()
        if body is None:
            return
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "messages list is required"})
            return

        last_user = ""
        for item in reversed(messages):
            if isinstance(item, dict) and item.get("role") == "user":
                content = item.get("content")
                if isinstance(content, str) and content.strip():
                    last_user = content.strip()
                    break

        state = self._state()
        model = str(body.get("model") or state.model)
        session_id = self.headers.get("X-Session-Id") or f"openai-{uuid.uuid4().hex[:8]}"
        reply = f"[{state.display_name} | openai | messages={len(messages)}] Received: {last_user}"
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())
        extra_headers = {"X-External-Thread-Id": session_id}

        if not bool(body.get("stream", False)):
            self._send_json(
                HTTPStatus.OK,
                {
                    "id": completion_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "external_thread_id": session_id,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply},
                            "finish_reason": "stop",
                        }
                    ],
                },
                extra_headers=extra_headers,
            )
            return

        self._start_sse(extra_headers=extra_headers)
        try:
            if state.enable_approvals and "approve" in prompt.lower():
                ext_appr_id = f"mock-appr-{uuid.uuid4().hex[:8]}"
                self._write_sse(
                    "approval_request",
                    {
                        "approval_id": ext_appr_id,
                        "title": "Confirm proposed action",
                        "summary": f"Execute requested action for: {prompt.strip()[:120]}",
                        "action_type": "mock_confirmed_action",
                        "arguments": {"prompt": prompt.strip()[:80]},
                        "callback_url": f"/approvals/{ext_appr_id}/decision",
                        "external_thread_id": thread_id,
                    },
                )
                if state.chunk_delay_s > 0:
                    time.sleep(state.chunk_delay_s)

            for piece in _split_chunks(reply, chunk_size=24):
                chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "external_thread_id": session_id,
                    "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
                }
                self._write_sse(None, chunk)
                if state.chunk_delay_s > 0:
                    time.sleep(state.chunk_delay_s)

            final_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "external_thread_id": session_id,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            self._write_sse(None, final_chunk)
            self._write_sse(None, "[DONE]")
        except (BrokenPipeError, ConnectionResetError):
            return


def _parse_auth_config(auth_token: Optional[str], auth_header: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if auth_header:
        if ":" not in auth_header:
            raise SystemExit("--auth-header must use 'Header-Name: Value' format")
        name, value = auth_header.split(":", 1)
        return name.strip(), value.strip()
    if auth_token:
        return "Authorization", f"Bearer {auth_token.strip()}"
    return None, None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reference mock server implementing the reMIND Agent Contract and OpenAI SSE chat completions."
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--name", default="Mock Agent", help="display_name advertised in /agent.json")
    parser.add_argument("--voice-id", default="af_heart", help="voice_id advertised in /agent.json (default: af_heart)")
    parser.add_argument(
        "--no-native-tts",
        action="store_true",
        help="Advertise native_tts=false and return 501 from POST /tts/speak to test reMIND TTS fallback",
    )
    parser.add_argument("--model", default="mock-agent-v1", help="Model ID for /v1/models and /v1/chat/completions")
    parser.add_argument("--auth-token", default=None, help="Require Authorization: Bearer <token> on requests")
    parser.add_argument("--auth-header", default=None, help="Require a custom header ('Header-Name: Value')")
    parser.add_argument(
        "--chunk-delay-ms",
        type=float,
        default=15.0,
        help="Delay in milliseconds between streamed SSE frames (default: 15)",
    )
    parser.add_argument(
        "--no-simulate-tool",
        action="store_true",
        help="Skip emitting the simulated tool SSE event on POST /turns",
    )
    parser.add_argument(
        "--enable-approvals",
        action="store_true",
        help="Advertise capabilities.approvals=true and emit approval_request when prompt includes 'approve'",
    )
    args = parser.parse_args(argv)

    auth_name, auth_value = _parse_auth_config(args.auth_token, args.auth_header)
    state = MockAgentState(
        display_name=args.name,
        voice_id=args.voice_id,
        native_tts=not args.no_native_tts,
        model=args.model,
        auth_header_name=auth_name,
        auth_header_value=auth_value,
        chunk_delay_s=max(0.0, args.chunk_delay_ms / 1000.0),
        simulate_tool=not args.no_simulate_tool,
        enable_approvals=args.enable_approvals,
    )

    server = MockAgentServer((args.host, args.port), state)

    def _shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    sys.stderr.write(
        f"[mock-agent] listening on http://{args.host}:{args.port} "
        f"(name={state.display_name!r}, native_tts={state.native_tts}, voice_id={state.voice_id!r}, "
        f"auth={'enabled' if auth_name else 'none'})\n"
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
