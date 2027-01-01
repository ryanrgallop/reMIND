"""selfhost: OMI_OBSERVATION_INTAKE_PER_ITEM settles observation intake per item.

Upstream fails the whole batch when one decision doesn't parse or breaks the promotion rule, so on a local LLM no
memory was ever promoted. With the flag: valid decisions settle, an unsafe promotion becomes review, an unparseable
decision gets one retry and then review. Unset, Omi's planner is used unchanged.
"""

import importlib
import json
import sys

import pytest

import tests.unit.test_canonical_consolidation_apply as base
from tests.unit.test_canonical_consolidation_apply import (  # noqa: F401 - the fixture isolates the module imports
    UID,
    NOW,
    MemoryItem,
    MemoryTier,
    _consolidation_apply_import_isolation,
    _db_for_items,
    _item,
)


@pytest.fixture(autouse=True)
def _real_langchain_parser():
    """The shared isolation stubs langchain_core (parser = MagicMock); these tests need the real parser."""
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k == 'langchain_core' or k.startswith('langchain_core.')}
    for name in ('langchain_core.output_parsers', 'langchain_core.exceptions', 'langchain_core.utils.json'):
        importlib.import_module(name)
    yield
    for k in [k for k in sys.modules if k == 'langchain_core' or k.startswith('langchain_core.')]:
        sys.modules.pop(k)
    sys.modules.update(saved)


class _Reply:
    def __init__(self, content):
        self.content = content


class _Model:
    """Answers each invoke with the next scripted batch; records which memory ids each call was asked about."""

    def __init__(self, *batches):
        self.batches = list(batches)
        self.asked = []

    def invoke(self, messages):
        self.asked.append(sorted(row['memory_id'] for row in json.loads(messages[1]['content'])))
        return _Reply(json.dumps({'decisions': self.batches.pop(0)}))


def _owner_item(memory_id):
    item = _item(memory_id, f'Synthetic owner fact {memory_id}.')
    item.subject_entity_id = 'user'
    item.promotion = {'source_attribution': {'subject_entity_id': 'user', 'subject_attribution': 'user'}}
    return item


def _row(item, route='promote', **changes):
    row = {
        'source_memory_id': item.memory_id,
        'route': route,
        'reconciliation': 'create',
        'memory_text': item.content if route == 'promote' else None,
        'evidence_ids': [e.evidence_id for e in item.evidence],
        'subject_entity_id': 'user',
        'predicate': 'synthetic_fact',
        'arguments': {'value': item.memory_id},
        'relationship_to_user': 'self',
        'aboutness': 'primary_user',
        'basis_for_memory': 'explicit',
        'confidence': 'high',
        'rationale': 'synthetic',
    }
    row.update(changes)
    return row


def _run(items, model):
    from utils.memory import selfhost_observation_intake as per_item

    db = _db_for_items(*items)
    report = base.observation_intake.complete_observation_intake(
        UID,
        memory_ids=[i.memory_id for i in items],
        db_client=db,
        now=NOW,
        run_id='per-item',
        planner=lambda selected: per_item.plan_observation_intake_per_item(selected, llm=model),
    )
    stored = {i.memory_id: MemoryItem(**db.docs[f'users/{UID}/memory_items/{i.memory_id}']) for i in items}
    return report, stored


def test_unsafe_promotion_goes_to_review_and_the_rest_settle():
    a, b = _owner_item('mem_a'), _owner_item('mem_b')
    model = _Model([_row(a), _row(b, confidence='medium')])
    report, stored = _run([a, b], model)
    assert not report.failed_memory_ids
    assert report.promoted_memory_ids == ['mem_a']
    assert stored['mem_a'].tier == MemoryTier.long_term
    assert stored['mem_b'].tier == MemoryTier.short_term
    assert stored['mem_b'].promotion['route'] == 'review'
    assert len(model.asked) == 1


def test_unparseable_decision_is_retried_alone():
    a, b = _owner_item('mem_a'), _owner_item('mem_b')
    model = _Model(
        [_row(a), _row(b, relationship_to_user='user_relationship')],  # not an allowed value: the batch won't parse
        [_row(b, route='archive', confidence='medium')],
    )
    report, stored = _run([a, b], model)
    assert not report.failed_memory_ids
    assert model.asked == [['mem_a', 'mem_b'], ['mem_b']]
    assert stored['mem_a'].tier == MemoryTier.long_term
    assert stored['mem_b'].promotion['route'] == 'archive'


def test_still_unusable_after_retry_goes_to_review():
    a, b = _owner_item('mem_a'), _owner_item('mem_b')
    model = _Model([_row(a)], [])  # b missing twice
    report, stored = _run([a, b], model)
    assert not report.failed_memory_ids
    assert stored['mem_a'].tier == MemoryTier.long_term
    assert stored['mem_b'].promotion['route'] == 'review'


def test_duplicate_or_foreign_decisions_are_not_trusted():
    a = _owner_item('mem_a')
    model = _Model(
        [_row(a), _row(a, route='archive'), _row(_owner_item('mem_x'))],
        [_row(a, route='archive')],
    )
    report, stored = _run([a], model)
    assert model.asked == [['mem_a'], ['mem_a']]
    assert stored['mem_a'].promotion['route'] == 'archive'
    assert not report.promoted_memory_ids


def test_flag_selects_the_planner(monkeypatch):
    from utils.memory import selfhost_observation_intake as per_item

    module = base.observation_intake
    monkeypatch.delenv('OMI_OBSERVATION_INTAKE_PER_ITEM', raising=False)
    assert module._default_observation_planner() is module.plan_observation_intake
    monkeypatch.setenv('OMI_OBSERVATION_INTAKE_PER_ITEM', 'true')
    assert module._default_observation_planner() is per_item.plan_observation_intake_per_item

