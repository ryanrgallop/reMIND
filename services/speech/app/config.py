from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return float(raw.strip())


@dataclass(frozen=True)
class SpeechConfig:
    host: str
    port: int
    role: str
    stt_mode: str
    stt_model: str
    stt_device: str
    stt_compute_type: str
    stt_cpu_threads: int
    stt_vad_filter: bool
    stt_external_url: str
    stt_external_api_key: str
    stt_external_timeout_seconds: float
    stt_external_response_format: str
    stt_external_send_keyterms: str
    stt_max_concurrency: int
    stt_live_first: bool
    stt_max_file_duration_seconds: float
    lid_enabled: bool
    lid_model: str
    lid_device: str
    lid_external_url: str
    lid_max_inflight: int
    lid_threshold: float
    embedding_enabled: bool
    embedding_model_id: str
    embedding_model_revision: str
    embedding_external_url: str
    min_embedding_audio_duration: float
    diarizer_mode: str
    diarizer_model_id: str
    diarizer_device: str
    diarizer_external_url: str
    diarizer_external_api_key: str
    diarizer_external_timeout_seconds: float
    speaker_ahc_threshold: float
    speaker_max_speakers: int

    @classmethod
    def from_env(cls) -> "SpeechConfig":
        role = os.getenv("SPEECH_ROLE", "all").strip().lower()
        if role not in {"all", "stt", "embedding", "lid"}:
            raise ValueError(f"SPEECH_ROLE must be all|stt|embedding|lid, got {role!r}")

        stt_mode = os.getenv("STT_MODE", "local").strip().lower()
        if stt_mode not in {"local", "external"}:
            raise ValueError(f"STT_MODE must be 'local' or 'external', got {stt_mode!r}")

        stt_external_url = os.getenv("STT_EXTERNAL_URL", "").strip().rstrip("/")
        if role in {"all", "stt"} and stt_mode == "external" and not stt_external_url:
            raise ValueError("STT_EXTERNAL_URL is required when STT_MODE=external")

        stt_external_send_keyterms = os.getenv("STT_EXTERNAL_SEND_KEYTERMS", "auto").strip().lower() or "auto"
        if stt_external_send_keyterms not in {"auto", "true", "false"}:
            raise ValueError(
                f"STT_EXTERNAL_SEND_KEYTERMS must be auto|true|false, got {stt_external_send_keyterms!r}"
            )
        stt_external_response_format = (
            os.getenv("STT_EXTERNAL_RESPONSE_FORMAT", "verbose_json").strip() or "verbose_json"
        )

        diarizer_mode = os.getenv("DIARIZER_MODE", "auto").strip().lower() or "auto"
        if diarizer_mode not in {"auto", "pyannote", "external", "ahc"}:
            raise ValueError(f"DIARIZER_MODE must be auto|pyannote|external|ahc, got {diarizer_mode!r}")

        diarizer_device = os.getenv("DIARIZER_DEVICE", "auto").strip().lower() or "auto"
        if diarizer_device not in {"auto", "cpu", "cuda"}:
            raise ValueError(f"DIARIZER_DEVICE must be auto|cpu|cuda, got {diarizer_device!r}")

        diarizer_external_url = os.getenv("DIARIZER_EXTERNAL_URL", "").strip().rstrip("/")
        if role in {"all", "stt"} and diarizer_mode == "external" and not diarizer_external_url:
            raise ValueError("DIARIZER_EXTERNAL_URL is required when DIARIZER_MODE=external")

        default_concurrency = 1 if stt_mode == "local" else 2
        return cls(
            host=os.getenv("SPEECH_HOST", "0.0.0.0").strip() or "0.0.0.0",
            port=_env_int("SPEECH_PORT", 8080),
            role=role,
            stt_mode=stt_mode,
            stt_model=os.getenv("STT_MODEL", "whisper-small").strip() or "whisper-small",
            stt_device=os.getenv("STT_DEVICE", "auto").strip().lower() or "auto",
            stt_compute_type=os.getenv("STT_COMPUTE_TYPE", "auto").strip().lower() or "auto",
            stt_cpu_threads=_env_int("STT_CPU_THREADS", 0),
            stt_vad_filter=_env_bool("STT_VAD_FILTER", False),
            stt_external_url=stt_external_url,
            stt_external_api_key=os.getenv("STT_EXTERNAL_API_KEY", "").strip(),
            stt_external_timeout_seconds=_env_float("STT_EXTERNAL_TIMEOUT_SECONDS", 120.0),
            stt_external_response_format=stt_external_response_format,
            stt_external_send_keyterms=stt_external_send_keyterms,
            stt_max_concurrency=max(1, _env_int("SPEECH_MAX_CONCURRENCY", default_concurrency)),
            stt_live_first=_env_bool("SPEECH_LIVE_FIRST", True),
            stt_max_file_duration_seconds=_env_float("SPEECH_MAX_FILE_DURATION", 0.0),
            lid_enabled=_env_bool("LID_ENABLED", True),
            lid_model=os.getenv("LID_MODEL", "whisper-base").strip().lower() or "whisper-base",
            lid_device=os.getenv("LID_DEVICE", "auto").strip().lower() or "auto",
            lid_external_url=os.getenv("LID_EXTERNAL_URL", "").strip().rstrip("/"),
            lid_max_inflight=max(1, _env_int("LID_MAX_INFLIGHT", 4)),
            lid_threshold=_env_float("LID_THRESHOLD", 0.985),
            embedding_enabled=_env_bool("EMBEDDING_ENABLED", True),
            embedding_model_id=os.getenv(
                "EMBEDDING_MODEL_ID", "pyannote/wespeaker-voxceleb-resnet34-LM"
            ).strip(),
            embedding_model_revision=os.getenv(
                "EMBEDDING_MODEL_REVISION", "837717ddb9ff5507820346191109dc79c958d614"
            ).strip(),
            embedding_external_url=os.getenv("SPEAKER_EMBEDDING_EXTERNAL_URL", "").strip().rstrip("/"),
            min_embedding_audio_duration=_env_float("MIN_EMBEDDING_AUDIO_DURATION", 0.5),
            diarizer_mode=diarizer_mode,
            diarizer_model_id=os.getenv(
                "DIARIZER_MODEL_ID", "pyannote/speaker-diarization-community-1"
            ).strip()
            or "pyannote/speaker-diarization-community-1",
            diarizer_device=diarizer_device,
            diarizer_external_url=diarizer_external_url,
            diarizer_external_api_key=os.getenv("DIARIZER_EXTERNAL_API_KEY", "").strip(),
            diarizer_external_timeout_seconds=_env_float("DIARIZER_EXTERNAL_TIMEOUT_SECONDS", 120.0),
            speaker_ahc_threshold=_env_float("SPEAKER_AHC_THRESHOLD", 0.64),
            speaker_max_speakers=max(1, _env_int("SPEAKER_CLUSTERING_MAX_SPEAKERS", 20)),
        )

    @property
    def mounts_stt(self) -> bool:
        return self.role in {"all", "stt"}

    @property
    def mounts_lid(self) -> bool:
        return self.role in {"all", "lid"} and self.lid_enabled

    @property
    def mounts_embedding(self) -> bool:
        return self.role in {"all", "embedding"} and self.embedding_enabled
