from __future__ import annotations

import io
import wave
from types import SimpleNamespace
from typing import Any, List

import httpx
import numpy as np

from app.config import SpeechConfig
from app.diarizer import SpeakerDiarizer, SpeakerTurn, align_turns_to_segments


def _make_config(**overrides: Any) -> SpeechConfig:
    defaults: dict[str, Any] = dict(
        host="0.0.0.0",
        port=8080,
        role="all",
        stt_mode="local",
        stt_model="whisper-small",
        stt_device="cpu",
        stt_compute_type="int8",
        stt_cpu_threads=1,
        stt_vad_filter=False,
        stt_external_url="",
        stt_external_api_key="",
        stt_external_timeout_seconds=30.0,
        stt_external_response_format="verbose_json",
        stt_external_send_keyterms="auto",
        stt_max_concurrency=1,
        stt_live_first=True,
        stt_max_file_duration_seconds=0.0,
        lid_enabled=False,
        lid_model="whisper-base",
        lid_device="cpu",
        lid_external_url="",
        lid_max_inflight=2,
        lid_threshold=0.985,
        embedding_enabled=True,
        embedding_model_id="pyannote/wespeaker-voxceleb-resnet34-LM",
        embedding_model_revision="",
        embedding_external_url="",
        min_embedding_audio_duration=0.5,
        diarizer_mode="auto",
        diarizer_model_id="pyannote/speaker-diarization-community-1",
        diarizer_device="cpu",
        diarizer_external_url="",
        diarizer_external_api_key="",
        diarizer_external_timeout_seconds=15.0,
        speaker_ahc_threshold=0.64,
        speaker_max_speakers=20,
    )
    defaults.update(overrides)
    return SpeechConfig(**defaults)


def _dummy_wav(seconds: float = 2.0, sr: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.zeros(int(seconds * sr), dtype=np.int16).tobytes())
    return buf.getvalue()


def test_align_turns_splits_multi_speaker_segment_on_word_boundaries():
    segments = [
        {
            "start": 0.0,
            "end": 4.0,
            "text": "Hey did you grab milk Yes I put it away",
            "words": [
                {"text": "Hey", "start": 0.0, "end": 0.4},
                {"text": "did", "start": 0.4, "end": 0.8},
                {"text": "you", "start": 0.8, "end": 1.1},
                {"text": "grab", "start": 1.1, "end": 1.5},
                {"text": "milk", "start": 1.5, "end": 1.9},
                {"text": "Yes", "start": 2.1, "end": 2.4},
                {"text": "I", "start": 2.4, "end": 2.6},
                {"text": "put", "start": 2.6, "end": 3.0},
                {"text": "it", "start": 3.0, "end": 3.3},
                {"text": "away", "start": 3.3, "end": 3.9},
            ],
        }
    ]
    turns = [
        SpeakerTurn(start=0.0, end=2.0, speaker="SPK_B"),
        SpeakerTurn(start=2.0, end=4.0, speaker="SPK_A"),
    ]

    aligned = align_turns_to_segments(segments, turns)
    assert len(aligned) == 2
    assert aligned[0]["speaker"] == "SPEAKER_0"
    assert aligned[0]["text"] == "Hey did you grab milk"
    assert aligned[0]["start"] == 0.0
    assert aligned[0]["end"] == 1.9
    assert aligned[1]["speaker"] == "SPEAKER_1"
    assert aligned[1]["text"] == "Yes I put it away"
    assert aligned[1]["start"] == 2.1
    assert aligned[1]["end"] == 3.9


def test_align_turns_wordless_segments_use_max_overlap_and_nearest_fallback():
    segments = [
        {"start": 0.0, "end": 2.0, "text": "First speaker"},
        {"start": 2.1, "end": 2.2, "text": "Tiny gap word"},
        {"start": 2.5, "end": 5.0, "text": "Second speaker"},
    ]
    turns = [
        SpeakerTurn(start=0.0, end=2.0, speaker="A"),
        SpeakerTurn(start=2.4, end=5.0, speaker="B"),
    ]
    aligned = align_turns_to_segments(segments, turns)
    assert [s["speaker"] for s in aligned] == ["SPEAKER_0", "SPEAKER_0", "SPEAKER_1"]


def test_diarizer_auto_mode_defaults_to_ahc_without_token(monkeypatch):
    for k in ("HF_TOKEN", "HUGGINGFACE_TOKEN", "HUGGINGFACE_HUB_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    diarizer = SpeakerDiarizer(_make_config(diarizer_mode="auto"))
    diarizer.load()
    assert diarizer.ready is True
    assert diarizer.active_backend == "ahc"


def test_diarizer_external_http_endpoint_and_ahc_fallback(monkeypatch):
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        return httpx.Response(
            200,
            json={
                "turns": [
                    {"start": 0.0, "end": 1.0, "speaker": "spk_0"},
                    {"start": 1.0, "end": 2.0, "speaker": "spk_1"},
                ]
            },
        )

    diarizer = SpeakerDiarizer(
        _make_config(
            diarizer_mode="auto",
            diarizer_external_url="http://diarizer.local:19085",
            diarizer_external_api_key="test-key",
        )
    )
    diarizer.load()
    assert diarizer.active_backend == "external"
    diarizer._client = httpx.Client(
        transport=httpx.MockTransport(_handler),
        headers={"Authorization": "Bearer test-key"},
    )

    result = {
        "text": "hi hello",
        "segments": [
            {"start": 0.0, "end": 0.9, "text": "hi"},
            {"start": 1.1, "end": 1.9, "text": "hello"},
        ],
    }
    out = diarizer.diarize(_dummy_wav(2.0), result, embedder=None)
    assert captured["url"] == "http://diarizer.local:19085/v1/diarize"
    assert captured["auth"] == "Bearer test-key"
    assert [s["speaker"] for s in out["segments"]] == ["SPEAKER_0", "SPEAKER_1"]

    # If external endpoint fails, gracefully falls back to AHC (or SPEAKER_0 when embedder=None).
    diarizer._client = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(503, text="down"))
    )
    fallback_out = diarizer.diarize(
        _dummy_wav(2.0),
        {"text": "hi", "segments": [{"start": 0.0, "end": 1.0, "text": "hi"}]},
        embedder=None,
    )
    assert fallback_out["segments"][0]["speaker"] == "SPEAKER_0"
    diarizer.close()


def test_diarizer_pyannote_prefers_exclusive_speaker_diarization(monkeypatch):
    import contextlib
    import sys

    class _FakeTensor:
        def __init__(self, arr):
            self.arr = arr

        def unsqueeze(self, _axis: int):
            return self

    class _FakeTorch:
        @staticmethod
        def from_numpy(arr):
            return _FakeTensor(arr)

        @staticmethod
        def inference_mode():
            return contextlib.nullcontext()

    if "torch" not in sys.modules:
        monkeypatch.setitem(sys.modules, "torch", _FakeTorch())

    class _FakeAnnotation:
        def __init__(self, rows: List[tuple[float, float, str]]):
            self._rows = rows

        def itertracks(self, yield_label: bool = False):
            for s, e, label in self._rows:
                yield SimpleNamespace(start=s, end=e), None, label

    class _FakePipeline:
        def __call__(self, inputs, **kwargs):
            return SimpleNamespace(
                exclusive_speaker_diarization=_FakeAnnotation([(0.0, 1.0, "SPEAKER_01"), (1.0, 2.0, "SPEAKER_00")]),
                speaker_diarization=_FakeAnnotation([(0.0, 2.0, "WRONG")]),
            )

    diarizer = SpeakerDiarizer(_make_config(diarizer_mode="pyannote"))
    diarizer.active_backend = "pyannote"
    diarizer.ready = True
    diarizer._pipeline = _FakePipeline()

    result = {
        "text": "one two",
        "segments": [
            {"start": 0.0, "end": 0.9, "text": "one"},
            {"start": 1.1, "end": 1.9, "text": "two"},
        ],
    }
    out = diarizer.diarize(_dummy_wav(2.0), result, embedder=None)
    assert [s["speaker"] for s in out["segments"]] == ["SPEAKER_0", "SPEAKER_1"]
