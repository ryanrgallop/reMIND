"""selfhost: send the user's custom vocabulary to Parakeet.

Upstream gives the vocabulary (the app's custom vocabulary + Omi's learned spellings, `utils.dream_vocabulary.keyterms`)
to Soniox and Deepgram only; the Parakeet window lane and the Parakeet recorded lane drop it, and Omi's Parakeet service
has no parameter for it. On the self-hosted stack the Parakeet service's inference is parakeet-mlx with a word booster
(selfhost `speech/mlx_asr.py`), reached through a wrapper that reads this header.

Off unless PARAKEET_KEYTERMS_ENABLED=true: then every Parakeet POST that has terms carries them in one header, as a
URL-quoted JSON list (headers are latin-1; terms may not be). Bounded like Omi's own list: 100 terms of <= 50 chars.
"""

import json
import os
from typing import Iterable, Optional
from urllib.parse import quote

HEADER = 'X-Omi-Lab-Keyterms'
ENV = 'PARAKEET_KEYTERMS_ENABLED'
MAX_TERMS = 100
MAX_TERM_CHARS = 50


def enabled() -> bool:
    return os.getenv(ENV, 'false').strip().lower() == 'true'


def clean(terms: Optional[Iterable[str]]) -> list[str]:
    out = [t.strip() for t in (terms or ()) if isinstance(t, str)]
    return list(dict.fromkeys(t for t in out if t and len(t) <= MAX_TERM_CHARS))[:MAX_TERMS]


def headers(terms: Optional[Iterable[str]]) -> dict[str, str]:
    """{} when off or empty, so the request is exactly upstream's."""
    if not enabled():
        return {}
    kept = clean(terms)
    if not kept:
        return {}
    return {HEADER: quote(json.dumps(kept, ensure_ascii=False), safe='')}
