"""selfhost: MEMORY_IMPORT_LEGACY_MEMORIES sends desktop imports down the app's legacy memory path.

Nothing in the backend promotes /v3/memory-imports/batch evidence to memories, so with the flag on the route answers
the 403 the desktop app treats as "legacy memory system" and the app saves the import through /v3/memories/batch.
"""

import asyncio

import pytest
from fastapi import HTTPException

import routers.memories as memories_router
from models.memory_imports import MemoryImportBatchItem, MemoryImportBatchRequest


def _request():
    return MemoryImportBatchRequest(
        source_type="apple_notes",
        items=[MemoryImportBatchItem(title="Lender contacts", content="Dana handles VA loans")],
    )


def _call():
    return asyncio.run(memories_router.create_memory_import_batch(_request(), uid="u-selfhost", http_request=None))


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes"])
def test_flag_on_answers_the_legacy_403(monkeypatch, value):
    monkeypatch.setenv("MEMORY_IMPORT_LEGACY_MEMORIES", value)
    monkeypatch.setattr(memories_router.db_client_module, "db", object(), raising=False)
    with pytest.raises(HTTPException) as exc:
        _call()
    assert exc.value.status_code == 403
    # The exact string the desktop app matches (OnboardingImportEvidenceService.isLegacyMemorySystemError).
    assert exc.value.detail == "memory_import_requires_canonical"


@pytest.mark.parametrize("value", [None, "", "0", "false"])
def test_flag_off_keeps_upstream_evidence_ingress(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("MEMORY_IMPORT_LEGACY_MEMORIES", raising=False)
    else:
        monkeypatch.setenv("MEMORY_IMPORT_LEGACY_MEMORIES", value)
    # No database client: upstream's own first check answers 503, which shows the route went past the seam.
    monkeypatch.setattr(memories_router.db_client_module, "db", None, raising=False)
    with pytest.raises(HTTPException) as exc:
        _call()
    assert exc.value.status_code == 503
