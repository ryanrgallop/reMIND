"""selfhost: speaker readers follow a v3 conversation's recording audio aliases.

A v3 derived conversation stores no audio under its own id. Its ``audio_files``
are aliases (``recording_id`` + ``recording_file_id``) to the raw recording,
which playback resolves (``utils.conversations.v3.audio``). ``AudioChunkReadSession``
lists ``chunks/{uid}/{conversation_id}/`` only, so every conversation-level speaker
pass on a v3 conversation finds no audio and abstains (``inventory_pair_mismatch``):
the wearer is never confirmed by voice and no memory can be attributed to them.

Opt-in with ``OMI_V3_SPEAKER_AUDIO_ALIASES=true``. When on, the listing adds the
aliased recordings' chunks, but only the objects the conversation's own manifest
names (timestamp within the inventory tolerance), after the same owner and claim
checks playback uses. Audio of the recording's other conversations is never listed.
"""

import logging
import os
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def enabled() -> bool:
    return os.getenv('OMI_V3_SPEAKER_AUDIO_ALIASES', '').strip().lower() in {'1', 'true', 'on', 'yes'}


def _current_alias(uid: str, audio_file: Dict[str, Any]):
    """The alias of the recording's current file when ``audio_file`` names a superseded version of it, else None."""
    from database import conversations as conversations_db
    from utils.conversations.v3 import superseded_aliases

    rid = audio_file.get('recording_id')
    recording = conversations_db.get_conversation(uid, rid) if rid else None
    if not recording:
        return None
    current = superseded_aliases.current([audio_file], {rid: recording})[0]
    return current if current.get('recording_file_id') != audio_file.get('recording_file_id') else None


def alias_chunks(uid: str, conversation_id: str, list_chunks, **list_kwargs: Any) -> List[Dict[str, Any]]:
    """Chunks of the recordings this v3 conversation's audio files alias, limited to its manifest."""
    from fastapi import HTTPException

    from database import conversations as conversations_db
    from database.audio_timeline import COVERAGE_TOLERANCE_SECONDS
    from utils.conversations.v3.audio import _resolve  # pyright: ignore[reportPrivateUsage] -- owner/claim checks

    conversation = conversations_db.get_conversation(uid, conversation_id)
    if not conversation or not conversation.get('v3_derived') or conversation.get('deleted'):
        return []
    if conversation.get('is_locked'):
        return []
    wanted: Dict[str, List[float]] = {}
    for audio_file in conversation.get('audio_files') or []:
        if not isinstance(audio_file, dict) or not audio_file.get('recording_id'):
            continue
        try:
            recording_id, _original, _recording = _resolve(uid, conversation, audio_file)
        except HTTPException:
            # selfhost: the alias may name a superseded version of the recording's file (its id moved to
            # the current file's legacy_ids as the recording grew). Follow it to the current file; the listing below
            # stays limited to this alias's own chunk_timestamps, so the manifest and the listing still pair.
            current = _current_alias(uid, audio_file)
            if current is None:
                continue
            try:
                recording_id, _original, _recording = _resolve(uid, conversation, current)
            except HTTPException:
                continue
        stamps = wanted.setdefault(recording_id, [])
        for value in audio_file.get('chunk_timestamps') or []:
            try:
                stamps.append(float(value))
            except (TypeError, ValueError):
                continue
    chunks: List[Dict[str, Any]] = []
    for recording_id, stamps in wanted.items():
        if not stamps:
            continue
        for chunk in list_chunks(uid, recording_id, **list_kwargs):
            try:
                timestamp = float(chunk['timestamp'])
            except (KeyError, TypeError, ValueError):
                continue
            if any(abs(timestamp - stamp) <= COVERAGE_TOLERANCE_SECONDS for stamp in stamps):
                chunks.append(chunk)
    if chunks:
        logger.info(
            'event=omilab_v3_speaker_audio_aliases conversation=%s recordings=%d chunks=%d',
            conversation_id,
            len(wanted),
            len(chunks),
        )
    return chunks
