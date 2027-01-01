"""Tests for selfhost auto-vocabulary merging in utils.dream_vocabulary.keyterms."""

from __future__ import annotations

import asyncio

from utils import dream_vocabulary
from utils.stt import vocabulary as stt_vocabulary


def test_keyterms_returns_existing_when_both_flags_off(monkeypatch):
    monkeypatch.delenv('DREAM_AGENT_VOCABULARY_STT', raising=False)
    monkeypatch.delenv('SELFHOST_AUTO_VOCABULARY', raising=False)

    def _boom(*args, **kwargs):
        raise AssertionError('should not query vocabulary when disabled')

    monkeypatch.setattr(stt_vocabulary, 'cached_terms', _boom)
    assert asyncio.run(dream_vocabulary.keyterms('uid-1', ['Omi', 'Acme'])) == ['Omi', 'Acme']


def test_keyterms_merges_auto_vocabulary_deduplicated_and_bounded(monkeypatch):
    monkeypatch.delenv('DREAM_AGENT_VOCABULARY_STT', raising=False)
    monkeypatch.setenv('SELFHOST_AUTO_VOCABULARY', 'true')

    long_term = 'x' * 55
    auto = ['omi', 'Jordan', 'Quellbrook', long_term, '  Jordan  '] + [f'Term{i}' for i in range(120)]
    monkeypatch.setattr(stt_vocabulary, 'cached_terms', lambda uid: auto)

    result = asyncio.run(dream_vocabulary.keyterms('uid-1', ['Omi', 'Manual']))
    assert result[:4] == ['Omi', 'Manual', 'Jordan', 'Quellbrook']
    assert long_term not in result
    assert len(result) == 100


def test_keyterms_degrades_to_existing_on_auto_vocabulary_error(monkeypatch):
    monkeypatch.delenv('DREAM_AGENT_VOCABULARY_STT', raising=False)
    monkeypatch.setenv('SELFHOST_AUTO_VOCABULARY', 'true')

    def _fail(uid):
        raise RuntimeError('db down')

    monkeypatch.setattr(stt_vocabulary, 'cached_terms', _fail)
    assert asyncio.run(dream_vocabulary.keyterms('uid-1', ['Omi'])) == ['Omi']
