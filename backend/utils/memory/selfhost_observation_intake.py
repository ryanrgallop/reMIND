"""selfhost: settle observation intake per item instead of failing the batch.

Omi's observation intake asks the model for one decision per pending memory and fails the whole batch when any
decision does not parse (OutputParserException) or breaks the promotion rule (``observation_intake_unsafe_promotion``,
e.g. ``promote`` at confidence ``medium``). Every item then stays pending and maintenance replays the same batch.
On a local LLM the stack log (to 19 Nov) shows 138 such failed runs (109 ValueError, 29 OutputParserException) and
no item ever promoted.

With ``OMI_OBSERVATION_INTAKE_PER_ITEM=true`` this planner wraps Omi's own ``plan_observation_intake`` (same prompt,
same model lane, same validator) and returns exactly one decision per item:

* valid decisions are kept as the model gave them;
* a decision that breaks Omi's promotion rule becomes ``review``, the route Omi's planner itself uses when it cannot
  decide safely (oversized or restricted observations). Nothing is promoted that Omi's validator would refuse;
* decisions that don't parse, name an unknown item, repeat an item or break another rule are dropped, and those items
  get one more model call; if that still fails they also go to ``review``.

Off (default): Omi's planner unchanged.
"""

import json
import logging
import os
from typing import List

logger = logging.getLogger(__name__)


def enabled() -> bool:
    return os.getenv('OMI_OBSERVATION_INTAKE_PER_ITEM', '').strip().lower() in {'1', 'true', 'on', 'yes'}


def _lenient_decisions(exc):
    """Each decision in an unparseable batch that validates on its own, and how many rows didn't."""
    from langchain_core.utils.json import parse_json_markdown

    from utils.memory.canonical_consolidation import ConsolidationAgentDecision

    text = getattr(exc, 'llm_output', None)
    if not isinstance(text, str):
        return [], 1
    try:
        raw = parse_json_markdown(text)
    except (ValueError, json.JSONDecodeError):
        return [], 1
    rows = raw.get('decisions') if isinstance(raw, dict) else None
    out, bad = [], 0
    for row in rows if isinstance(rows, list) else []:
        try:
            out.append(ConsolidationAgentDecision.model_validate(row))
        except Exception:  # noqa: BLE001 - one bad row must not sink the others
            bad += 1
    return out, bad


def _one_round(items, llm):
    from langchain_core.exceptions import OutputParserException

    from utils.memory.canonical_consolidation import plan_observation_intake

    try:
        return plan_observation_intake(items, llm=llm), 'parsed', 0
    except OutputParserException as exc:
        decisions, bad = _lenient_decisions(exc)
        return decisions, 'recovered', bad


def _review(item, reason: str):
    from utils.memory.canonical_consolidation import ConsolidationAgentDecision

    return ConsolidationAgentDecision(
        source_memory_id=item.memory_id,
        route='review',
        rationale=f'Intake decision unusable ({reason}); owner review required.',
    )


def plan_observation_intake_per_item(items: List, *, llm=None) -> list:
    from utils.memory.canonical_consolidation import _validate_observation_decision

    by_id = {item.memory_id: item for item in items}
    settled = {}
    pending = list(items)
    for attempt in (1, 2):
        decisions, how, unparseable = _one_round(pending, llm)
        seen = {}
        for d in decisions:
            seen.setdefault(d.source_memory_id, []).append(d)
        counts = {'kept': 0, 'review_unsafe': 0, 'dropped': 0}
        why = {'unparseable': unparseable} if unparseable else {}
        for memory_id, ds in seen.items():
            if memory_id not in by_id or memory_id in settled or len(ds) != 1:
                reason = 'unknown_id' if memory_id not in by_id else 'repeated_id'
                why[reason] = why.get(reason, 0) + len(ds)
                counts['dropped'] += len(ds)
                continue
            try:
                _validate_observation_decision(by_id[memory_id], ds[0])
                settled[memory_id] = ds[0]
                counts['kept'] += 1
            except ValueError as exc:
                if str(exc) == 'observation_intake_unsafe_promotion':
                    settled[memory_id] = _review(by_id[memory_id], 'promotion outside the intake rule')
                    counts['review_unsafe'] += 1
                else:
                    why[str(exc)] = why.get(str(exc), 0) + 1
                    counts['dropped'] += 1
        pending = [item for item in pending if item.memory_id not in settled]
        logger.info(
            'event=memory_observation_intake_per_item attempt=%d parse=%s items=%d kept=%d review_unsafe=%d '
            'dropped=%d unsettled=%d why=%s',
            attempt,
            how,
            len(by_id),
            counts['kept'],
            counts['review_unsafe'],
            counts['dropped'],
            len(pending),
            ','.join(f'{k}:{v}' for k, v in sorted(why.items())) or '-',
        )
        if not pending:
            break
    for item in pending:
        settled[item.memory_id] = _review(item, 'no valid decision after retry')
    return [settled[item.memory_id] for item in items]
