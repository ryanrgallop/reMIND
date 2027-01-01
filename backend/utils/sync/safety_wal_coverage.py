"""Server-only live coverage, without client S1 claims.

Time overlap alone never authorizes a drop. A bounded energy-envelope probe must
establish a unique WAL-to-stored-audio clock offset. Otherwise preserve the WAL
and let transcript overlap dedupe run. All storage and WAV I/O runs in a worker.
"""

from __future__ import annotations

import logging
import math
import os
import time
import uuid
import wave
from datetime import datetime, timezone
from collections.abc import Awaitable, Callable, Collection
from concurrent.futures import Executor
from typing import Any
from dataclasses import dataclass, field

import numpy as np

from database import conversations
from utils.other import storage
from utils.sync.live_overlap import compatible_capture
from utils.request_validation import parse_sync_filename_timestamp
from utils.sync.capture_clock import capture_time_rejection
from config.sync_safety_wal import sync_safety_wal_enabled
from utils.observability.fallback import record_fallback
from utils.sync.files import get_timestamp_from_path, get_wav_duration
from utils.sync.safety_wal_metrics import AUDIO_BYTES_NOT_STORED, WAL_SECONDS_SKIPPED

logger = logging.getLogger(__name__)
RATE = 16000
HOP = 1600  # 100 ms envelope; the cut retains a one-second boundary margin.
MAX_SKEW = 90
MARGIN = 1.0
MAX_PCM_BYTES = 64 * 1024 * 1024


def energy_envelope(pcm: bytes) -> np.ndarray:
    samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32)
    count = len(samples) // HOP
    if not count:
        return np.array([], dtype=np.float32)
    return np.sqrt(np.mean(samples[: count * HOP].reshape(count, HOP) ** 2, axis=1))


def estimate_offset(wal: np.ndarray, wal_start: float, probes: list[tuple[float, np.ndarray]]) -> float | None:
    """Unique non-silent >=6-second fingerprint, searching at most +/-90 seconds.

    Positive offset maps device WAL timestamps onto stored live timestamps.
    Reject flat/silent, ambiguous/repeated and weak matches rather than assuming
    receive-time and device clocks agree. Probe at most the first 20 WAL seconds.
    """
    wal = wal[:200]
    scores = []
    for start, live in probes:
        # Search sample-grid lags directly, including sub-second chunk origins.
        center = round((wal_start - start) * 10)
        for lag in range(max(-len(wal) + 60, center - MAX_SKEW * 10), min(len(live) - 60, center + MAX_SKEW * 10) + 1):
            first = max(0, -lag)
            last = min(len(wal), len(live) - lag)
            if last - first < 60:
                continue
            a, b = wal[first:last], live[first + lag : last + lag]
            a, b = a - a.mean(), b - b.mean()
            denom = float(np.linalg.norm(a) * np.linalg.norm(b))
            if denom <= 1 or float(np.std(a)) < 10 or float(np.std(b)) < 10:
                continue
            score = float(np.dot(a, b) / denom)
            scores.append((score, start + lag / 10 - wal_start))
    if not scores:
        return None
    best, offset = max(scores)
    # Competing offsets outside half the retained margin make the cut unsafe.
    rivals = [score for score, other in scores if abs(other - offset) > MARGIN / 2]
    if best < 0.92 or (rivals and best - max(rivals) < 0.10):
        return None
    return offset


QUIET_MIN = 0.2


def _inner_edge(edge: float, direction: int, envelope: np.ndarray | None) -> float:
    """Coverage edge moved MARGIN into the covered side, or (selfhost: ) to the quietest bin within the margin."""
    if envelope is None:
        return edge + direction * MARGIN
    lo, hi = sorted((edge + direction * QUIET_MIN, edge + direction * MARGIN))
    bins = [i for i in range(math.ceil(lo * 10), math.floor(hi * 10)) if 0 <= i < len(envelope)]
    if not bins:
        return edge + direction * MARGIN
    quiet = min(bins, key=lambda i: (float(envelope[i]), -direction * i))
    return (quiet + 0.5) / 10


def uncovered_intervals(
    start: float,
    duration: float,
    coverage: list[tuple[float, float]],
    offset: float | None,
    proven_end: float | None = None,
    envelope: np.ndarray | None = None,
) -> list[tuple[float, float]]:
    """WAL-relative uncovered intervals, eroding coverage to keep boundary speech.

    selfhost: with proven_end (edge tiles on), a coverage edge that is the WAL file's own first bin or its last
    whole bin is not eroded: no unproven audio of this file lies beyond it, so the margin would only re-admit speech
    live already stored. With envelope, an inner edge is placed at the quietest 100 ms bin of its margin (at least
    QUIET_MIN seconds in from the proven edge) instead of a full MARGIN in, so the retained boundary ends between words
    rather than inside the first or last sentence live stored (a fragment that transcript dedupe cannot match).
    """
    if offset is None or not math.isfinite(offset):
        return [(0.0, duration)]
    merged = []
    for left, right in sorted(coverage):
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
        else:
            merged.append((left, right))
    kept = []
    cursor = 0.0
    for left, right in merged:
        left_edge = proven_end is not None and left - start - offset <= 1e-6
        right_edge = proven_end is not None and right - start - offset >= proven_end - 1e-6
        left = 0.0 if left_edge else max(0.0, _inner_edge(left - start - offset, 1, envelope))
        right = min(duration, proven_end if right_edge else _inner_edge(right - start - offset, -1, envelope))
        if right <= left or right <= cursor:
            continue
        if left > cursor:
            kept.append((cursor, left))
        cursor = max(cursor, right)
    if cursor < duration:
        kept.append((cursor, duration))
    return kept


def _materialize(path: str, intervals: list[tuple[float, float]], offset: float | list[float]) -> list[str]:
    # selfhost (SYNC_SAFETY_WAL_TILE_CLOCK): one offset per kept interval when tiles carry their own clock.
    offsets = list(offset) if isinstance(offset, (list, tuple)) else [offset] * len(intervals)
    outputs = []
    directory = os.path.join(os.path.dirname(path), 'safety-coverage', uuid.uuid4().hex)
    # Validate every rewritten name before creating any derivative.
    with wave.open(path, 'rb') as source:
        rate = source.getframerate()
    timestamp = get_timestamp_from_path(path)
    for (first, _last), offset in zip(intervals, offsets):
        candidate = f'wal_{timestamp + offset + math.floor(first * rate) / rate:.6f}.wav'
        candidate_time = parse_sync_filename_timestamp(candidate, enforce_window=False)
        # Coverage cuts keep the strict pre-skew contract: a derivative that
        # would sit in the future means the clock estimate is unreliable, so
        # abstain and keep the whole WAL rather than cut against it.
        if capture_time_rejection(datetime.fromtimestamp(candidate_time, tz=timezone.utc), future_skew_seconds=0):
            raise ValueError('implausible coverage timestamp')
    try:
        os.makedirs(directory)
        with wave.open(path, 'rb') as source:
            rate = source.getframerate()
            params = source.getparams()
            timestamp = get_timestamp_from_path(path)
            for (first, last), offset in zip(intervals, offsets):
                # Rounding outward preserves every uncovered sample.
                begin, end = math.floor(first * rate), math.ceil(last * rate)
                source.setpos(begin)
                payload = source.readframes(end - begin)
                if len(payload) != (end - begin) * params.nchannels * params.sampwidth:
                    raise ValueError('short coverage read')
                output = os.path.join(directory, f'wal_{timestamp + offset + begin / rate:.6f}.wav')
                outputs.append(output)
                with wave.open(output, 'wb') as destination:
                    destination.setparams(params)
                    destination.writeframes(payload)
        return outputs
    except Exception:
        for output in outputs:
            if os.path.exists(output):
                os.remove(output)
        raise


@dataclass
class LiveCoverage:
    probes: list[tuple[float, np.ndarray]] = field(default_factory=list)
    offset: float | None = None
    # selfhost (tile clock): the job's files {path: (start, duration)} and the clocks full tiles proved in them.
    job_files: dict[str, tuple[float, float]] = field(default_factory=dict)
    clocks: list[float] | None = None
    stretches: dict[str, tuple[float, np.ndarray, float, tuple[int, ...]]] = field(default_factory=dict)
    # Tiles proven anywhere in the job, on the WAL name timeline: (name start, name end, offset).
    name_tiles: list[tuple[float, float, float]] = field(default_factory=list)


def load_live_coverage(uid: str, row: dict, batch_start: float, batch_end: float) -> LiveCoverage:
    """One bounded listing/decode pass per conversation per job."""
    snapshot = LiveCoverage()
    raw_live = safety_wal_raw_live_enabled()
    chunks = storage.list_audio_chunks(uid, row['id'], timeout=5, max_count=10000, include_raw=raw_live)
    if raw_live:
        # selfhost: committed raw live windows exist ~60 s before their projected batch; the same span
        # listed twice is probed once.
        seen, unique = set(), []
        for chunk in chunks:
            span = chunk.get('span')
            key = (round(float(span['start']), 3), int(span['samples'])) if span else None
            if key is not None and key in seen:
                continue
            seen.add(key)
            unique.append(chunk)
        chunks = unique
    budget, attempts, deadline = 0, 0, time.monotonic() + 15
    for chunk in sorted(chunks, key=lambda c: abs(float(c['timestamp']) - batch_start)):
        span = chunk.get('span')
        if chunk.get('is_batch') and not span:
            continue
        left = float(span['start'] if span else chunk['timestamp'])
        if left > batch_end + MAX_SKEW:
            continue
        if span:
            if left + float(span['samples']) / float(span['sample_rate']) < batch_start - MAX_SKEW:
                continue
        elif left < batch_start - MAX_SKEW - 3600:
            continue
        if (
            int(chunk.get('size') or 0) > 8 * 1024 * 1024
            or budget >= MAX_PCM_BYTES
            or attempts >= 32
            or time.monotonic() >= deadline
        ):
            continue
        attempts += 1
        pcm = storage.download_audio_chunk_pcm(uid, chunk['path'], RATE)
        if pcm and raw_live and span and ('raw_offset_samples' in chunk or 'raw_source_start' in chunk):
            # selfhost: a listed raw window is a slice of its raw pack, and the download returns the whole pack
            # (every window of the session). Placed at the window's start, the same audio then sits in several probes,
            # so no tile is unique and the cut finds no clock. Select the window the way playback does.
            try:
                from utils.other.raw_audio_read import select_raw_pcm

                pcm = select_raw_pcm(pcm, chunk, RATE)
            except (ValueError, KeyError):
                continue
        if not pcm:
            continue
        budget += len(pcm)
        # Never extrapolate un-downloaded span bytes into suppression evidence.
        snapshot.probes.append((left, energy_envelope(pcm)))
    return snapshot


def _read_wal_envelope(path: str) -> np.ndarray | None:
    with wave.open(path, 'rb') as source:
        if source.getnchannels() != 1 or source.getsampwidth() != 2 or source.getframerate() != RATE:
            return None
        blocks = []
        while payload := source.readframes(RATE * 60):
            blocks.append(energy_envelope(payload))
    return np.concatenate(blocks) if blocks else np.array([], dtype=np.float32)


def interval_envelopes_match(wal: np.ndarray, live: np.ndarray, soft: Collection[int] = (), min_bins: int = 60) -> bool:
    """Every bin must agree; a correlation of the opening cannot hide a dropout.

    selfhost: `soft` bins (where a joined WAL file begins inside a stretch, see wal_stretches) skip only the
    per-bin 20% test: each file was decoded with a fresh Opus decoder, so its first bin differs from the live stream's
    (measured: 970 vs 1381, 2633 vs 3694). The silence test and the correlation still use every bin.
    """
    if len(wal) < min_bins or len(wal) != len(live) or np.any(wal < 10) or np.any(live < 10):
        return False
    gain = float(np.median(wal / live))
    if not math.isfinite(gain) or gain <= 0:
        return False
    aligned = live * gain
    strict = np.ones(len(wal), dtype=bool)
    strict[[b for b in soft if 0 <= b < len(wal)]] = False
    if np.any((np.abs(wal - aligned) > np.maximum(wal, aligned) * 0.20) & strict):
        return False
    a, b = wal - wal.mean(), aligned - aligned.mean()
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    return (
        denominator > 1
        and float(np.std(a)) >= 10
        and float(np.std(b)) >= 10
        and float(np.dot(a, b) / denominator) >= 0.92
    )


def safety_wal_raw_live_enabled() -> bool:
    """selfhost: probe committed raw live windows too, not only projected chunks."""
    return os.getenv('SYNC_SAFETY_WAL_RAW_LIVE', 'false').strip().lower() in {'1', 'true', 'on', 'yes', 'enabled'}


def safety_wal_edge_tiles_enabled() -> bool:
    return os.getenv('SYNC_SAFETY_WAL_EDGE_TILES', 'false').strip().lower() in {'1', 'true', 'on', 'yes', 'enabled'}


def safety_wal_tile_clock_enabled() -> bool:
    return os.getenv('SYNC_SAFETY_WAL_TILE_CLOCK', 'false').strip().lower() in {'1', 'true', 'on', 'yes', 'enabled'}


TILE = 60  # bins (6 s)
TILE_MIN_SCORE = 0.92
TILE_MIN_LEAD = 0.10
TILE_BLOCK = 1000


def _unit_rows(windows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    centered = windows - windows.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(centered, axis=1)
    usable = (centered.std(axis=1) >= 10) & (norms > 1)
    return centered / np.where(usable, norms, 1.0)[:, None], usable


def tile_clock_coverage(
    wal: np.ndarray, start: float, snapshot: LiveCoverage, soft: Collection[int] = ()
) -> list[tuple[float, float, float]]:
    """selfhost (SYNC_SAFETY_WAL_TILE_CLOCK): every six-second tile finds its own clock.

    Returns WAL-relative (first, last, offset) seconds for each tile proven against stored live audio.

    The app names a WAL piece `now - delay - frames/50` (local_wal_sync.dart), so a piece holding frames from both sides
    of a Bluetooth gap is stamped late by the gap and jumps inside (pendant 19 Nov 17:41Z: per-piece offsets +0.11 s,
    -6.27 s, +0.13 s). One offset per job then fits nothing (`unreliable_clock`) and the whole WAL is re-transcribed
    beside live. Here each tile, at every 100 ms origin, searches its own offset within +/-MAX_SKEW of its name; it counts
    only when that offset is unique by the same rule estimate_offset uses (correlation >= 0.92, every rival more than
    MARGIN/2 away at least 0.10 lower) and the tile then passes the full bin-for-bin interval_envelopes_match. Tiles that
    straddle a jump match nowhere and stay kept.
    """
    count = len(wal) - TILE + 1
    if count <= 0 or not snapshot.probes:
        return []
    raw_tiles = np.lib.stride_tricks.sliding_window_view(wal, TILE).astype(np.float32)
    tiles, tiles_ok = _unit_rows(raw_tiles)
    tiles_ok &= raw_tiles.min(axis=1) >= 10
    probes = []
    for live_start, live in snapshot.probes:
        if len(live) >= TILE:
            windows, windows_ok = _unit_rows(np.lib.stride_tricks.sliding_window_view(live, TILE).astype(np.float32))
            probes.append((live_start, live, windows, windows_ok))

    def blocks():
        # Bounded memory: one probe x at most TILE_BLOCK tiles of scores at a time, recomputed per pass.
        for index, (live_start, _live, windows, windows_ok) in enumerate(probes):
            for low in range(0, count, TILE_BLOCK):
                rows = np.arange(low, min(count, low + TILE_BLOCK))
                # offset of (tile i, window j) = live_start + j/10 - start - i/10
                offsets = (live_start - start) + (np.arange(len(windows))[None, :] - rows[:, None]) / 10
                scores = tiles[rows] @ windows.T
                scores[(np.abs(offsets) > MAX_SKEW) | ~windows_ok[None, :] | ~tiles_ok[rows][:, None]] = -np.inf
                yield index, rows, scores, offsets

    best = np.full(count, -np.inf)
    best_offset = np.zeros(count)
    best_probe = np.full(count, -1)
    best_window = np.zeros(count, dtype=int)
    for index, rows, scores, offsets in blocks():
        column = scores.argmax(axis=1)
        top = scores[np.arange(len(rows)), column]
        better = top > best[rows]
        chosen = rows[better]
        best[chosen] = top[better]
        best_offset[chosen] = offsets[np.arange(len(rows)), column][better]
        best_probe[chosen] = index
        best_window[chosen] = column[better]
    candidates = best >= TILE_MIN_SCORE
    if not candidates.any():
        return []
    rival = np.full(count, -np.inf)
    for _index, rows, scores, offsets in blocks():
        far = np.abs(offsets - best_offset[rows][:, None]) > MARGIN / 2
        rival[rows] = np.maximum(rival[rows], np.where(far, scores, -np.inf).max(axis=1))
    matched = []
    for i in np.flatnonzero(candidates & (best - rival >= TILE_MIN_LEAD)):
        live, j = probes[best_probe[i]][1], best_window[i]
        tile_soft = [b - i for b in soft if i <= b < i + TILE]
        if interval_envelopes_match(wal[i : i + TILE], live[j : j + TILE], tile_soft):
            matched.append((i / 10, (i + TILE) / 10, float(best_offset[i])))
    return matched


SHORT_TILE = 20  # bins (2 s)


def job_clocks(snapshot: LiveCoverage) -> list[float]:
    """Clocks proven by a full, unique tile anywhere in this job's files (each file tiled once, cached)."""
    if snapshot.clocks is None:
        found, units = [], {}
        for path, (start, _duration) in snapshot.job_files.items():
            if path in snapshot.stretches:
                base, envelope, _span, soft = snapshot.stretches[path]
                units.setdefault(base, (envelope, soft))
                continue
            try:
                envelope = _read_wal_envelope(path)
            except Exception:
                continue
            if envelope is not None:
                units.setdefault(start, (envelope, ()))
        for base, (envelope, soft) in units.items():
            for first, last, offset in tile_clock_coverage(envelope, base, snapshot, soft):
                snapshot.name_tiles.append((base + first, base + last, offset))
                found.append(offset)
        clocks = []
        for offset in sorted(found):
            if not clocks or offset - clocks[-1][-1] > MARGIN / 2:
                clocks.append([offset])
            else:
                clocks[-1].append(offset)
        snapshot.clocks = [float(np.median(group)) for group in clocks]
    return snapshot.clocks


def handoff_clock(snapshot: LiveCoverage, start: float) -> float | None:
    """selfhost: the clock on which a file starting at `start` (its name) would continue the previous file.

    The app's pieces are consecutive frames; a piece stamped late by a Bluetooth gap inside it still begins where the
    previous piece ended. The previous file's last full tile gives that end's clock. This is only a candidate: short
    tiles still need the bin-for-bin match at it.
    """
    job_clocks(snapshot)
    earlier = [(s, d) for s, d in snapshot.job_files.values() if s < start - 1e-6]
    if not earlier:
        return None
    previous_start, previous_duration = max(earlier)
    previous_end = previous_start + previous_duration
    tiles = [tile for tile in snapshot.name_tiles if tile[1] > previous_start and tile[0] < previous_end]
    if not tiles:
        return None
    return previous_end + max(tiles, key=lambda tile: tile[1])[2] - start


def short_tiles_at_known_clocks(
    wal: np.ndarray, start: float, snapshot: LiveCoverage, clocks: list[float], proven: list[tuple[float, float, float]]
) -> list[tuple[float, float, float]]:
    """selfhost: two-second tiles for audio no full tile could prove, tested only at clocks a full tile proved.

    The app's name puts each WAL piece's end on the true clock, so the frames after a Bluetooth jump inside a piece share
    the clock of the job's other pieces; when they are shorter than a six-second tile (pendant: the stream resumed for a
    few seconds), no full tile can prove them. A short tile takes its best lag within MARGIN of a proven clock (names can
    differ by a fraction of a second) and still needs the same bin-for-bin envelope test. There is no search beyond that,
    so a short tile never establishes a clock of its own.
    """
    covered = np.zeros(len(wal), dtype=bool)
    for first, last, _offset in proven:
        covered[round(first * 10) : round(last * 10)] = True
    reach = round(MARGIN * 10)
    matched = []
    for i in range(0, len(wal) - SHORT_TILE + 1):
        if covered[i : i + SHORT_TILE].all():
            continue
        tile = wal[i : i + SHORT_TILE]
        if float(tile.min()) < 10:
            continue
        centered = tile - tile.mean()
        best = None
        for clock in clocks:
            for live_start, live in snapshot.probes:
                center = round((start + clock + i / 10 - live_start) * 10)
                for j in range(max(0, center - reach), min(len(live) - SHORT_TILE, center + reach) + 1):
                    window = live[j : j + SHORT_TILE]
                    other = window - window.mean()
                    denominator = float(np.linalg.norm(centered) * np.linalg.norm(other))
                    if denominator <= 1:
                        continue
                    score = float(centered @ other) / denominator
                    if best is None or score > best[0]:
                        best = (score, live_start + j / 10 - start - i / 10, window)
        if best is not None and interval_envelopes_match(tile, best[2], min_bins=SHORT_TILE):
            matched.append((i / 10, (i + SHORT_TILE) / 10, best[1]))
    return matched


def _nearest_offset(first: float, last: float, tiles: list[tuple[float, float, float]]) -> float:
    def distance(tile):
        return max(tile[0] - last, first - tile[1], 0.0)

    return min(tiles, key=lambda tile: (distance(tile), tile[0]))[2]


def s1_protected_paths(source_frame_maps, s1_inputs) -> set:
    """WAL files S1 frame coverage owns, so the energy cut leaves them alone.

    selfhost (SYNC_SAFETY_WAL_CUT_S1_UNTRIMMED): only files S1 actually trimmed. A mapped file S1 returned
    untouched (its live evidence proved no frame of it) is still checked by the energy cut, which removes only audio
    whose envelope matches stored live audio bin for bin. Pendant run 19 Nov 15:52Z: live evidence was positioned, S1
    kept all 31.3 s, the cut was skipped (`s1_mapped`) and 13.7 s already stored live were appended again.
    """
    mapped = set(source_frame_maps)
    if os.getenv('SYNC_SAFETY_WAL_CUT_S1_UNTRIMMED', 'false').strip().lower() not in {'1', 'true', 'on', 'yes', 'enabled'}:
        return mapped
    return mapped - set(s1_inputs)


def tile_starts(wal_bins: int, start: float, offset: float, snapshot: LiveCoverage, edges: bool) -> list[int]:
    """Six-second tile origins: the fixed grid, plus (selfhost: edges) one tile ending at the WAL's last whole
    bin and tiles starting/ending at each stored live piece. Without them a WAL's tail shorter than a tile, and audio
    where live began or ended off the grid (e.g. after a Bluetooth gap), can never be proven, so it is re-transcribed
    beside live. Every tile still needs its own full envelope match."""
    starts = set(range(0, wal_bins - 59, 60))
    if edges and wal_bins >= 60:
        starts.add(wal_bins - 60)
        for live_start, live in snapshot.probes:
            first = math.ceil(round((live_start - start - offset) * 10, 6))
            last = math.floor(round((live_start + len(live) / 10 - start - offset) * 10, 6))
            for origin in (first, last - 60):
                if 0 <= origin <= wal_bins - 60:
                    starts.add(origin)
    return sorted(starts)


def matched_coverage(
    wal: np.ndarray, start: float, offset: float, snapshot: LiveCoverage, soft: Collection[int] = ()
) -> list[tuple[float, float]]:
    """Six-second tiles each need their own full, non-silent envelope match."""
    matched = []
    for first in tile_starts(len(wal), start, offset, snapshot, safety_wal_edge_tiles_enabled()):
        last = first + 60
        absolute_start = start + offset + first / 10
        for live_start, live in snapshot.probes:
            live_first = round((absolute_start - live_start) * 10)
            if live_first < 0 or live_first + 60 > len(live):
                continue
            tile_soft = [b - first for b in soft if first <= b < last]
            if interval_envelopes_match(wal[first:last], live[live_first : live_first + 60], tile_soft):
                matched.append((absolute_start, start + offset + last / 10))
                break
    return matched


CONTIGUOUS_SECONDS = 0.06


def wal_stretches(
    bounds: dict[str, tuple[float, float]],
) -> dict[str, tuple[float, np.ndarray, float, tuple[int, ...]]]:
    """selfhost: back-to-back WAL files of one upload as one stretch.

    {path: (start, envelope, duration, bins where a joined file begins)}.

    The app cuts its safety WAL into files at its own boundaries (pendant 19 Nov 16:18Z: 3.2 s, ~15 s, ~1 s, 6.4 s, ...),
    and a file shorter than one six-second tile can never be proven alone. Files join only when the next starts within
    CONTIGUOUS_SECONDS of the previous one's end; a real hole (a Bluetooth gap) starts a new stretch. Only stretches of
    two or more files are returned; the envelope is computed over the joined PCM, so no per-file rounding drifts.
    """
    groups: list[list[str]] = []
    last_end = None
    for path in sorted(bounds, key=lambda item: bounds[item][0]):
        start, duration = bounds[path]
        if groups and last_end is not None and abs(start - last_end) <= CONTIGUOUS_SECONDS:
            groups[-1].append(path)
        else:
            groups.append([path])
        last_end = start + duration
    stretches = {}
    for group in groups:
        if len(group) < 2:
            continue
        pcm = []
        for path in group:
            with wave.open(path, 'rb') as source:
                if source.getnchannels() != 1 or source.getsampwidth() != 2 or source.getframerate() != RATE:
                    pcm = None
                    break
                pcm.append(source.readframes(source.getnframes()))
        if not pcm:
            continue
        joined = b''.join(pcm)
        starts, boundaries = 0, []
        for part in pcm[:-1]:
            starts += len(part) // 2
            boundaries.append(starts // HOP)  # the bin where the next file's first samples fall
        stretch = (bounds[group[0]][0], energy_envelope(joined), len(joined) / 2 / RATE, tuple(boundaries))
        stretches.update({path: stretch for path in group})
    return stretches


def cut_live_coverage(
    uid: str,
    row: dict,
    path: str,
    snapshot: LiveCoverage | None = None,
    stretch: tuple[float, np.ndarray, float, tuple[int, ...]] | None = None,
) -> tuple[list[str], str, float, int]:
    start, duration = get_timestamp_from_path(path), get_wav_duration(path)
    if snapshot is None:
        snapshot = load_live_coverage(uid, row, start, start + duration)
    wal = _read_wal_envelope(path)
    if wal is None:
        return [path], 'unsupported_wav', 0.0, 0
    # selfhost: with a stretch, tile and trim the joined back-to-back files, then keep this file's share.
    base, envelope, span, soft = stretch if stretch is not None else (start, wal, duration, ())
    if safety_wal_tile_clock_enabled():
        return _cut_with_tile_clock(path, start, duration, base, envelope, span, soft, snapshot)
    if snapshot.offset is None:
        snapshot.offset = estimate_offset(envelope, base, snapshot.probes)
    if snapshot.offset is None:
        return [path], 'unreliable_clock', 0.0, 0
    coverage = matched_coverage(envelope, base, snapshot.offset, snapshot, soft)
    intervals = uncovered_intervals(
        base,
        span,
        coverage,
        snapshot.offset,
        *((len(envelope) / 10, envelope) if safety_wal_edge_tiles_enabled() else ()),
    )
    if stretch is not None:
        shift = start - base
        intervals = [
            (max(first, shift) - shift, min(last, shift + duration) - shift)
            for first, last in intervals
            if min(last, shift + duration) > max(first, shift)
        ]
    if not intervals and safety_wal_edge_tiles_enabled() and coverage:
        # selfhost: unproven edges are no longer eroded, so a WAL live fully covered can leave nothing. Keep
        # its last 100 ms rather than the whole file: this path still never suppresses all of a WAL.
        intervals = [(max(0.0, duration - HOP / RATE), duration)]
    # Boundary audio is always retained. This path cannot authorize suppress-all
    # SUCCESS; a match of one interval never vouches for another interval.
    if not intervals or len(intervals) > 128:
        return [path], 'fragmented_coverage', 0.0, 0
    skipped = duration - sum(last - first for first, last in intervals)
    if skipped <= 0:
        return [path], 'no_coverage', 0.0, 0
    try:
        outputs = _materialize(path, intervals, snapshot.offset)
    except ValueError:
        return [path], 'unreliable_clock', 0.0, 0
    return outputs, 'energy_match', skipped, int(skipped * RATE * 2)


def _cut_with_tile_clock(
    path: str,
    start: float,
    duration: float,
    base: float,
    envelope: np.ndarray,
    span: float,
    soft: Collection[int],
    snapshot: LiveCoverage,
) -> tuple[list[str], str, float, int]:
    """selfhost: cut_live_coverage with a clock per tile (see tile_clock_coverage)."""
    tiles = tile_clock_coverage(envelope, base, snapshot, soft)
    clocks = list(job_clocks(snapshot)) if snapshot.job_files else sorted({round(t[2], 1) for t in tiles})
    handoff = handoff_clock(snapshot, base) if snapshot.job_files else None
    if handoff is not None and all(abs(handoff - clock) > MARGIN for clock in clocks):
        clocks.append(handoff)
    if clocks:
        tiles = tiles + short_tiles_at_known_clocks(envelope, base, snapshot, clocks, tiles)
    if not tiles:
        return [path], 'no_coverage', 0.0, 0
    coverage = [(first, last) for first, last, _offset in tiles]
    intervals = uncovered_intervals(0.0, span, coverage, 0.0, len(envelope) / 10, envelope)
    shift = start - base
    intervals = [
        (max(first, shift) - shift, min(last, shift + duration) - shift)
        for first, last in intervals
        if min(last, shift + duration) > max(first, shift)
    ]
    own = [tile for tile in tiles if tile[1] > shift and tile[0] < shift + duration]
    if not intervals and own:
        # Never suppress all of a WAL: keep its last 100 ms (as the edge-tile path does).
        intervals = [(max(0.0, duration - HOP / RATE), duration)]
    if not intervals or len(intervals) > 128:
        return [path], 'fragmented_coverage', 0.0, 0
    skipped = duration - sum(last - first for first, last in intervals)
    if skipped <= 0:
        return [path], 'no_coverage', 0.0, 0
    # Each kept piece is named on the clock of the nearest proven tile (stretch coordinates).
    offsets = [_nearest_offset(first + shift, last + shift, tiles) for first, last in intervals]
    logger.info(
        'event=sync_safety_wal_tile_clock file=%s tiles=%d offsets=%s kept=%s',
        os.path.basename(path),
        len(own),
        ','.join(f'{value:.2f}' for value in sorted({round(t[2], 1) for t in own})),
        ','.join(f'{a:.1f}-{b:.1f}@{o:+.2f}' for (a, b), o in zip(intervals, offsets)),
    )
    try:
        outputs = _materialize(path, intervals, offsets)
    except ValueError:
        return [path], 'unreliable_clock', 0.0, 0
    return outputs, 'energy_match', skipped, int(skipped * RATE * 2)


async def apply_safety_wal_coverage(
    uid: str,
    wav_paths: list[str],
    target_id: str | None,
    *,
    run_blocking: Callable[..., Awaitable[Any]],
    db_executor: Executor | None,
    storage_executor: Executor | None,
    job_ref: str,
    protected_paths: Collection[str] = (),
    capture_partition: dict[str, Any] | None = None,
) -> tuple[list[str], set[str]]:
    results, generated = [], set()
    snapshots: dict[str, LiveCoverage | None] = {}
    target_rows: dict[str, Any] = {}
    batch_bounds = []
    file_bounds: dict[str, tuple[float, float]] = {}
    reasons, skipped, saved = set(), 0.0, 0
    enabled = sync_safety_wal_enabled()
    if enabled and target_id and any(path in protected_paths for path in wav_paths):
        # selfhost: S1 frame coverage can only subtract what the live row proved. When the live envelope
        # carries no source positions (no STT words, or committed runs overflowing the 4 KB envelope), S1 dropped
        # nothing, so the energy cut still runs; otherwise the whole safety WAL is re-transcribed beside live.
        try:
            target_rows[target_id] = await run_blocking(db_executor, conversations.get_conversation, uid, target_id)
            evidence = (target_rows[target_id] or {}).get('capture_evidence')
            if not (
                isinstance(evidence, dict)
                and evidence.get('origin') == 'live'
                and evidence.get('capability') == 'source_position'
            ):
                protected_paths = ()
        except Exception:
            target_rows.pop(target_id, None)
    if enabled:
        for path in wav_paths:
            if path not in protected_paths:
                try:
                    duration = await run_blocking(storage_executor, get_wav_duration, path)
                    start = get_timestamp_from_path(path)
                    file_bounds[path] = (start, duration)
                    batch_bounds.append((start, start + duration))
                except Exception:
                    # One bad header cannot prevent other files from recovering.
                    continue
    stretches = {}
    if enabled and safety_wal_edge_tiles_enabled() and len(file_bounds) > 1:
        try:
            stretches = await run_blocking(storage_executor, wal_stretches, file_bounds)
        except Exception:
            stretches = {}
    batch_start = min((bounds[0] for bounds in batch_bounds), default=0)
    batch_end = max((bounds[1] for bounds in batch_bounds), default=0)
    for path in wav_paths:
        reason, seconds, size, outputs = 'disabled', 0.0, 0, [path]
        if path in protected_paths:
            reason = 's1_mapped'
        elif enabled:
            try:
                start, duration = file_bounds[path]
                if target_id:
                    if target_id not in target_rows:
                        target_rows[target_id] = await run_blocking(
                            db_executor, conversations.get_conversation, uid, target_id
                        )
                    row = target_rows[target_id]
                else:
                    row = await run_blocking(
                        db_executor, conversations.get_closest_conversation_to_timestamps, uid, start, start + duration
                    )
                # A sync-only row cannot prove coverage from the live socket.
                live = (
                    row
                    and not row.get('deleted')
                    and (row.get('sync_live_target') or not row.get('sync_content_revision'))
                    and (capture_partition is None or compatible_capture(row, capture_partition))
                )
                if live:
                    cid = row['id']
                    if cid not in snapshots:
                        # Cache failures too: a failed listing cannot restart for
                        # every ten-second WAL in the same job.
                        snapshots[cid] = None
                        snapshots[cid] = await run_blocking(
                            storage_executor, load_live_coverage, uid, row, batch_start, batch_end
                        )
                    snapshot = snapshots[cid]
                    if snapshot is not None and safety_wal_tile_clock_enabled() and not snapshot.job_files:
                        snapshot.job_files, snapshot.stretches = dict(file_bounds), dict(stretches)
                    if snapshot is not None:
                        outputs, reason, seconds, size = await run_blocking(
                            storage_executor, cut_live_coverage, uid, row, path, snapshot, *([stretches[path]] if path in stretches else [])
                        )
                    else:
                        reason = 'lookup_or_cut_failed'
                else:
                    reason = 'no_live_target'
            except Exception as exc:
                reason = 'lookup_or_cut_failed'
                logger.warning('event=sync_safety_wal_coverage_error exception_type=%s', type(exc).__name__)
                record_fallback(
                    component='sync_dispatch', from_mode='none', to_mode='none', reason='other', outcome='degraded'
                )
            if reason in ('unreliable_clock', 'unsupported_wav', 'fragmented_coverage'):
                record_fallback(
                    component='sync_dispatch', from_mode='none', to_mode='none', reason='other', outcome='degraded'
                )
        results.extend(outputs)
        generated.update(output for output in outputs if output != path)
        reasons.add(reason)
        skipped += seconds
        saved += size
        WAL_SECONDS_SKIPPED.labels(reason=reason).inc(seconds)
        AUDIO_BYTES_NOT_STORED.labels(reason=reason).inc(size)
    logger.info(
        'event=sync_safety_wal_coverage job_ref=%s enabled=%s reasons=%s skipped_seconds=%.3f audio_bytes_not_stored=%s inputs=%s outputs=%s',
        job_ref,
        enabled,
        ','.join(sorted(reasons)),
        skipped,
        saved,
        len(wav_paths),
        len(results),
    )
    return results, generated
