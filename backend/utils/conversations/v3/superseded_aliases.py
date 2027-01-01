"""selfhost: a finished v3 copy keeps one audio alias per recording file, not one per version of it.

A recording's audio file gets a new id each time its chunks grow; the old id moves into the new file's
``legacy_ids`` (``utils.other.playback_identity.retain_aliases``). The planner keeps a finished copy's existing aliases
whose id is not rebuilt, and the alias id is derived from the recording file id, so every re-plan while the recording
grows added one more alias to the same audio. The copy's manifest then lists the same chunks many times, and the
speaker pass disputes those windows (``inventory_pair_mismatch``): measured on a 47-minute test recording, 23 aliases
on a copy re-planned 22 times, speaker pass ``unavailable``.

Pure, no IO: an alias whose recording file id is now a legacy id of that recording's current file is replaced by
the alias of the current file (built the way the planner builds it).
"""

from typing import Any, Dict, Iterable, List, Mapping, Tuple
from uuid import NAMESPACE_URL, uuid5


def current(aliases: Iterable[Mapping[str, Any]], recordings: Mapping[str, Mapping[str, Any]]) -> List[Dict[str, Any]]:
    newer: Dict[Tuple[str, str], Mapping[str, Any]] = {}
    for rid, recording in recordings.items():
        files = recording.get('audio_files') or []
        live = {af.get('id') for af in files}
        for af in files:
            for legacy in af.get('legacy_ids') or []:
                if legacy not in live:
                    newer[(rid, legacy)] = af
    out: List[Dict[str, Any]] = []
    seen = set()
    for alias in aliases:
        rid = alias.get('recording_id')
        af = newer.get((rid, alias.get('recording_file_id')))
        if af is not None:
            alias = {**af, 'id': str(uuid5(NAMESPACE_URL, rid + ':' + af['id'])), 'recording_id': rid, 'recording_file_id': af['id']}
        if alias.get('id') in seen:
            continue
        seen.add(alias.get('id'))
        out.append(dict(alias))
    return out
