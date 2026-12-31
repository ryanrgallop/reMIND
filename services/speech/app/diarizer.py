from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import httpx
import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage

from .audio import TARGET_SAMPLE_RATE, decode_mono_float32, ensure_pcm16_wav_16k, slice_wav_bytes
from .config import SpeechConfig
from .embedding import SpeakerEmbedder

logger = logging.getLogger("speech.diarizer")

MIN_SEGMENT_DURATION = 1.0
FALLBACK_MIN_SEGMENT_DURATION = 0.6
DEFAULT_AHC_THRESHOLD = 0.64


@dataclass(frozen=True)
class SpeakerTurn:
    start: float
    end: float
    speaker: str


def _resolve_hf_token() -> Optional[str]:
    for key in ("HF_TOKEN", "HUGGINGFACE_TOKEN", "HUGGINGFACE_HUB_TOKEN"):
        val = (os.getenv(key) or "").strip()
        if val:
            return val
    return None


def _to_valid_vector(raw: Any) -> Optional[np.ndarray]:
    if raw is None:
        return None
    vec = np.asarray(raw, dtype=np.float32).reshape(-1)
    if vec.size == 0 or not bool(np.all(np.isfinite(vec))):
        return None
    if float(np.linalg.norm(vec)) <= 0.0:
        return None
    return vec


def _cut_to_count(tree: Any, count: int, total: int) -> List[int]:
    bounded = max(1, min(count, total))
    if bounded == 1:
        return [1] * total
    heights = np.sort(np.asarray(tree)[:, 2])
    cut = float(np.nextafter(heights[total - bounded], -np.inf))
    labels = [int(label) for label in fcluster(tree, t=cut, criterion="distance")]
    if len(set(labels)) != bounded:
        logger.warning("Speaker cut asked for %d clusters but produced %d", bounded, len(set(labels)))
    return labels


def cluster_embeddings(
    embeddings: List[np.ndarray],
    *,
    threshold: float = DEFAULT_AHC_THRESHOLD,
    max_speakers_cap: int = 20,
    num_speakers: Optional[int] = None,
    min_speakers: Optional[int] = None,
    max_speakers: Optional[int] = None,
) -> List[int]:
    total = len(embeddings)
    if total == 1:
        return [0]

    tree = linkage(np.vstack(embeddings), method="average", metric="cosine")

    if num_speakers is not None:
        return _cut_to_count(tree, num_speakers, total)

    labels = [int(label) for label in fcluster(tree, t=threshold, criterion="distance")]
    found = len(set(labels))

    if min_speakers is not None and found < min_speakers:
        labels = _cut_to_count(tree, min_speakers, total)
        found = len(set(labels))

    ceiling = max_speakers if max_speakers is not None else max_speakers_cap
    if found > ceiling:
        labels = _cut_to_count(tree, ceiling, total)

    return labels


def _assign_speaker_labels(
    segments: List[Dict[str, Any]],
    embedded_indices: List[int],
    labels: List[int],
) -> None:
    ordinals: Dict[int, int] = {}
    for label in labels:
        if label not in ordinals:
            ordinals[label] = len(ordinals)

    speaker_by_seg = {index: ordinals[label] for index, label in zip(embedded_indices, labels)}
    spans = [(float(segments[idx]["start"]), float(segments[idx]["end"])) for idx in embedded_indices]

    for index, seg in enumerate(segments):
        if index in speaker_by_seg:
            seg["speaker"] = f"SPEAKER_{speaker_by_seg[index]}"
            continue
        seg_start = float(seg["start"])
        seg_end = float(seg["end"])
        seg_center = (seg_start + seg_end) / 2.0

        def _distance_key(k: int) -> tuple[float, float]:
            e_start, e_end = spans[k]
            gap = max(0.0, seg_start - e_end, e_start - seg_end)
            return (gap, abs((e_start + e_end) / 2.0 - seg_center))

        nearest = min(range(len(spans)), key=_distance_key)
        seg["speaker"] = f"SPEAKER_{speaker_by_seg[embedded_indices[nearest]]}"


def diarize_segments(
    audio_bytes: bytes,
    result: Dict[str, Any],
    embedder: Optional[SpeakerEmbedder],
    *,
    threshold: float = DEFAULT_AHC_THRESHOLD,
    max_speakers_cap: int = 20,
    num_speakers: Optional[int] = None,
    min_speakers: Optional[int] = None,
    max_speakers: Optional[int] = None,
) -> Dict[str, Any]:
    segments: List[Dict[str, Any]] = result.get("segments", [])
    for seg in segments:
        seg["speaker"] = "SPEAKER_0"

    if not segments or embedder is None or not embedder.ready:
        return result

    wav_bytes = ensure_pcm16_wav_16k(audio_bytes)

    embeddings: List[np.ndarray] = []
    embedded_indices: List[int] = []

    has_long_segment = any(
        float(seg.get("end", 0.0)) - float(seg.get("start", 0.0)) >= MIN_SEGMENT_DURATION for seg in segments
    )
    min_dur = MIN_SEGMENT_DURATION if has_long_segment else FALLBACK_MIN_SEGMENT_DURATION

    for index, seg in enumerate(segments):
        start = float(seg.get("start", 0.0))
        end = float(seg.get("end", start))
        if end - start < min_dur:
            continue
        try:
            seg_wav = slice_wav_bytes(wav_bytes, start, end)
            if len(seg_wav) < 1000:
                continue
            vec = _to_valid_vector(embedder.embed_bytes(seg_wav, filename=f"seg_{index}.wav"))
            if vec is None:
                continue
            embeddings.append(vec)
            embedded_indices.append(index)
        except Exception as exc:
            logger.warning("Segment diarization failed for %.2f-%.2f: %s", start, end, exc)

    if not embeddings:
        return result

    try:
        labels = cluster_embeddings(
            embeddings,
            threshold=threshold,
            max_speakers_cap=max_speakers_cap,
            num_speakers=num_speakers,
            min_speakers=min_speakers,
            max_speakers=max_speakers,
        )
    except Exception as exc:
        logger.warning("Speaker clustering failed; defaulting to SPEAKER_0: %s", exc)
        return result

    _assign_speaker_labels(segments, embedded_indices, labels)
    return result


def _pick_speaker_for_span(start: float, end: float, turns: Sequence[SpeakerTurn]) -> str:
    overlaps: Dict[str, float] = {}
    for turn in turns:
        ov = min(end, turn.end) - max(start, turn.start)
        if ov > 0.0:
            overlaps[turn.speaker] = overlaps.get(turn.speaker, 0.0) + ov
    if overlaps:
        return max(overlaps.items(), key=lambda kv: kv[1])[0]

    center = (start + end) / 2.0

    def _dist(turn: SpeakerTurn) -> tuple[float, float]:
        gap = max(0.0, start - turn.end, turn.start - end)
        return (gap, abs((turn.start + turn.end) / 2.0 - center))

    return min(turns, key=_dist).speaker


def _normalize_turns(turns: Sequence[SpeakerTurn]) -> List[SpeakerTurn]:
    valid = [t for t in turns if t.end > t.start and t.speaker]
    if not valid:
        return []
    valid.sort(key=lambda t: (t.start, t.end))
    ordinals: Dict[str, str] = {}
    normalized: List[SpeakerTurn] = []
    for turn in valid:
        label = ordinals.setdefault(turn.speaker, f"SPEAKER_{len(ordinals)}")
        normalized.append(SpeakerTurn(start=turn.start, end=turn.end, speaker=label))
    return normalized


def align_turns_to_segments(
    segments: List[Dict[str, Any]],
    turns: Sequence[SpeakerTurn],
) -> List[Dict[str, Any]]:
    """Assign frame-level speaker turns to ASR segments, splitting on word-level speaker changes."""
    norm_turns = _normalize_turns(turns)
    if not segments:
        return segments
    if not norm_turns:
        for seg in segments:
            seg["speaker"] = "SPEAKER_0"
        return segments

    aligned: List[Dict[str, Any]] = []
    for seg in segments:
        words = seg.get("words")
        if isinstance(words, list) and words:
            valid_words = [
                w
                for w in words
                if isinstance(w, dict) and str(w.get("text") or "").strip()
            ]
        else:
            valid_words = []

        if valid_words:
            groups: List[tuple[str, List[Dict[str, Any]]]] = []
            for word in valid_words:
                w_start = float(word.get("start", seg.get("start", 0.0)))
                w_end = float(word.get("end", w_start))
                if w_end < w_start:
                    w_end = w_start
                spk = _pick_speaker_for_span(w_start, w_end, norm_turns)
                if groups and groups[-1][0] == spk:
                    groups[-1][1].append(word)
                else:
                    groups.append((spk, [word]))

            for spk, group_words in groups:
                entry = dict(seg)
                entry["start"] = round(float(group_words[0].get("start", seg.get("start", 0.0))), 3)
                entry["end"] = round(float(group_words[-1].get("end", entry["start"])), 3)
                entry["text"] = " ".join(str(w["text"]).strip() for w in group_words).strip()
                entry["words"] = group_words
                entry["speaker"] = spk
                if entry["text"]:
                    aligned.append(entry)
            continue

        seg_start = float(seg.get("start", 0.0))
        seg_end = float(seg.get("end", seg_start))
        if seg_end < seg_start:
            seg_end = seg_start
        entry = dict(seg)
        entry["speaker"] = _pick_speaker_for_span(seg_start, seg_end, norm_turns)
        aligned.append(entry)

    return aligned


def _parse_external_turns(payload: Any) -> List[SpeakerTurn]:
    raw_items: Any = None
    if isinstance(payload, dict):
        raw_items = payload.get("turns")
        if raw_items is None:
            raw_items = payload.get("segments")
    elif isinstance(payload, list):
        raw_items = payload
    if not isinstance(raw_items, list):
        return []
    turns: List[SpeakerTurn] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        speaker = str(item.get("speaker") or item.get("label") or "").strip()
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if speaker and end > start:
            turns.append(SpeakerTurn(start=start, end=end, speaker=speaker))
    return turns


class SpeakerDiarizer:
    """Pluggable diarizer supporting pyannote neural pipelines, external HTTP diarizers, and WeSpeaker AHC."""

    def __init__(self, config: SpeechConfig) -> None:
        self.config = config
        self._pipeline: Any = None
        self._client: Optional[httpx.Client] = None
        self._lock = threading.Lock()
        self.active_backend: str = "ahc"
        self.device: Optional[str] = None
        self.ready: bool = False

    def _resolve_requested_backend(self) -> str:
        mode = self.config.diarizer_mode
        if mode != "auto":
            return mode
        if self.config.diarizer_external_url:
            return "external"
        if _resolve_hf_token():
            return "pyannote"
        return "ahc"

    def load(self) -> None:
        requested = self._resolve_requested_backend()
        if requested == "external":
            headers = {}
            if self.config.diarizer_external_api_key:
                headers["Authorization"] = f"Bearer {self.config.diarizer_external_api_key}"
            self._client = httpx.Client(
                timeout=httpx.Timeout(
                    connect=10.0,
                    read=self.config.diarizer_external_timeout_seconds,
                    write=30.0,
                    pool=10.0,
                ),
                headers=headers,
            )
            self.active_backend = "external"
            self.device = "external"
            self.ready = True
            logger.info("Speaker diarizer configured in external mode: %s", self.config.diarizer_external_url)
            return

        if requested == "pyannote":
            token = _resolve_hf_token()
            try:
                import torch
                from pyannote.audio import Pipeline

                pipe = Pipeline.from_pretrained(self.config.diarizer_model_id, token=token)
                use_cuda = self.config.diarizer_device == "cuda" or (
                    self.config.diarizer_device == "auto" and torch.cuda.is_available()
                )
                dev = torch.device("cuda" if use_cuda else "cpu")
                pipe.to(dev)
                self._pipeline = pipe
                self.active_backend = "pyannote"
                self.device = str(dev)
                self.ready = True
                logger.info("Loaded neural diarizer %s on %s", self.config.diarizer_model_id, dev)
                return
            except Exception as exc:
                if self.config.diarizer_mode == "pyannote":
                    raise
                logger.warning(
                    "Auto pyannote diarizer load failed (%s: %s); falling back to WeSpeaker AHC (threshold=%.2f)",
                    type(exc).__name__,
                    exc,
                    self.config.speaker_ahc_threshold,
                )

        self.active_backend = "ahc"
        self.device = "cpu"
        self.ready = True
        logger.info(
            "Speaker diarizer configured in ahc mode (threshold=%.2f, max_speakers=%d)",
            self.config.speaker_ahc_threshold,
            self.config.speaker_max_speakers,
        )

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _run_pyannote_turns(
        self,
        audio_bytes: bytes,
        *,
        num_speakers: Optional[int] = None,
        min_speakers: Optional[int] = None,
        max_speakers: Optional[int] = None,
    ) -> List[SpeakerTurn]:
        if self._pipeline is None:
            raise RuntimeError("Pyannote diarization pipeline is not loaded")
        import torch

        samples, sr = decode_mono_float32(audio_bytes, target_sr=TARGET_SAMPLE_RATE)
        if samples.size == 0:
            return []
        waveform = torch.from_numpy(np.ascontiguousarray(samples)).unsqueeze(0)
        kwargs: Dict[str, Any] = {}
        if num_speakers is not None:
            kwargs["num_speakers"] = num_speakers
        else:
            if min_speakers is not None:
                kwargs["min_speakers"] = min_speakers
            effective_max = max_speakers if max_speakers is not None else self.config.speaker_max_speakers
            if effective_max is not None and effective_max > 0:
                kwargs["max_speakers"] = effective_max

        with self._lock, torch.inference_mode():
            output = self._pipeline({"waveform": waveform, "sample_rate": sr}, **kwargs)

        # Prefer pyannote 4.x exclusive_speaker_diarization for clean STT timestamp alignment.
        annotation = getattr(output, "exclusive_speaker_diarization", None)
        if annotation is None:
            annotation = getattr(output, "speaker_diarization", output)

        turns: List[SpeakerTurn] = []
        for seg, _, spk in annotation.itertracks(yield_label=True):
            start = float(seg.start)
            end = float(seg.end)
            if end > start:
                turns.append(SpeakerTurn(start=start, end=end, speaker=str(spk)))
        return _normalize_turns(turns)

    def _run_external_turns(
        self,
        audio_bytes: bytes,
        *,
        num_speakers: Optional[int] = None,
        min_speakers: Optional[int] = None,
        max_speakers: Optional[int] = None,
    ) -> List[SpeakerTurn]:
        if self._client is None:
            raise RuntimeError("External diarizer HTTP client is not initialized")
        base = self.config.diarizer_external_url.rstrip("/")
        url = base if base.endswith("/diarize") else f"{base}/v1/diarize"
        wav_bytes = ensure_pcm16_wav_16k(audio_bytes)
        data: Dict[str, str] = {}
        if num_speakers is not None:
            data["num_speakers"] = str(num_speakers)
        if min_speakers is not None:
            data["min_speakers"] = str(min_speakers)
        if max_speakers is not None:
            data["max_speakers"] = str(max_speakers)

        resp = self._client.post(
            url,
            files={"file": ("audio.wav", wav_bytes, "audio/wav")},
            data=data,
        )
        resp.raise_for_status()
        return _normalize_turns(_parse_external_turns(resp.json()))

    def extract_turns(
        self,
        audio_bytes: bytes,
        *,
        num_speakers: Optional[int] = None,
        min_speakers: Optional[int] = None,
        max_speakers: Optional[int] = None,
    ) -> List[SpeakerTurn]:
        if self.active_backend == "pyannote":
            return self._run_pyannote_turns(
                audio_bytes,
                num_speakers=num_speakers,
                min_speakers=min_speakers,
                max_speakers=max_speakers,
            )
        if self.active_backend == "external":
            return self._run_external_turns(
                audio_bytes,
                num_speakers=num_speakers,
                min_speakers=min_speakers,
                max_speakers=max_speakers,
            )
        return []

    def diarize(
        self,
        audio_bytes: bytes,
        result: Dict[str, Any],
        embedder: Optional[SpeakerEmbedder],
        *,
        num_speakers: Optional[int] = None,
        min_speakers: Optional[int] = None,
        max_speakers: Optional[int] = None,
    ) -> Dict[str, Any]:
        segments: List[Dict[str, Any]] = result.get("segments", [])
        if not segments:
            return result

        if self.active_backend in {"pyannote", "external"}:
            try:
                turns = self.extract_turns(
                    audio_bytes,
                    num_speakers=num_speakers,
                    min_speakers=min_speakers,
                    max_speakers=max_speakers,
                )
                result["segments"] = align_turns_to_segments(segments, turns)
                return result
            except Exception as exc:
                logger.warning(
                    "%s diarization failed (%s: %s); falling back to WeSpeaker AHC",
                    self.active_backend,
                    type(exc).__name__,
                    exc,
                )

        return diarize_segments(
            audio_bytes,
            result,
            embedder,
            threshold=self.config.speaker_ahc_threshold,
            max_speakers_cap=self.config.speaker_max_speakers,
            num_speakers=num_speakers,
            min_speakers=min_speakers,
            max_speakers=max_speakers,
        )
