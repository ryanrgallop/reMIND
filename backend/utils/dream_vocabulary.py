"""Optional capture-time vocabulary, never a live-session dependency."""

import asyncio
import os

from database import dream_store
from utils.executors import db_executor, run_blocking
from utils.observability.fallback import record_fallback


def _merge_terms(existing, extra):
    out = []
    seen = set()
    for term in (*existing, *extra):
        if not isinstance(term, str):
            continue
        cleaned = term.strip()
        if not cleaned or len(cleaned) > 50:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= 100:
            break
    return out


async def keyterms(uid, existing):
    base = list(existing or ())
    extra = []
    if os.getenv('DREAM_AGENT_VOCABULARY_STT', 'false').lower() == 'true':
        try:
            terms = await run_blocking(db_executor, dream_store.vocabulary, uid)
            extra.extend(term['spelling'] for term in terms if isinstance(term, dict) and 'spelling' in term)
        except Exception:
            record_fallback(
                component='stt_live_session',
                from_mode='vocabulary',
                to_mode='existing_terms',
                reason='dependency_unavailable',
                outcome='degraded',
            )
    if os.getenv('SELFHOST_AUTO_VOCABULARY', 'false').lower() == 'true' and uid:
        try:
            from utils.stt import vocabulary as stt_vocabulary

            auto_terms = await asyncio.wait_for(
                run_blocking(db_executor, stt_vocabulary.cached_terms, uid),
                timeout=4.0,
            )
            extra.extend(auto_terms or ())
        except Exception:
            record_fallback(
                component='stt_live_session',
                from_mode='auto_vocabulary',
                to_mode='existing_terms',
                reason='dependency_unavailable',
                outcome='degraded',
            )
    if not extra:
        return existing
    return _merge_terms(base, extra)
