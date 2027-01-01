"""selfhost: LocalBlob.updated, so playback's failed-merge retry works on local storage."""

import datetime
import os
import time
from pathlib import Path

import pytest

from utils.other import storage as storage_helpers
from utils.other.local_storage import LocalStorageClient


def _configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state_root = tmp_path / 'harness'
    monkeypatch.setenv('OMI_HARNESS_STATE_ROOT', str(state_root))
    monkeypatch.setenv('OMI_LOCAL_STORAGE_ROOT', str(state_root / 'services' / 'storage'))
    monkeypatch.setenv('OMI_LOCAL_STORAGE_BASE_URL', 'http://127.0.0.1:8000/_local/storage')
    monkeypatch.setenv('FIREBASE_PROJECT_ID', 'demo-omi-local')
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', '127.0.0.1:8085')


def test_updated_is_the_last_write_time(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path)
    blob = LocalStorageClient.from_env().bucket('b').blob('u/x.txt')
    assert blob.updated is None
    before = datetime.datetime.now(datetime.timezone.utc)
    blob.upload_from_string(b'x')
    assert isinstance(blob.updated, datetime.datetime) and blob.updated.tzinfo is not None
    assert abs((blob.updated - before).total_seconds()) < 5


def test_failed_merge_retry_epoch_reads_local_marker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path)
    monkeypatch.setattr(storage_helpers, 'storage_client', None)
    monkeypatch.setattr(storage_helpers, 'private_cloud_sync_bucket', 'private-sync')
    blob = storage_helpers._conversation_playback_unavailable_blob('user-1', 'conv-1')
    blob.upload_from_string('fp1:merge_failed', content_type='text/plain')

    # A fresh marker waits out its 15-minute cooldown (this raised AttributeError before the patch).
    assert storage_helpers.get_playback_failure_retry_epoch('user-1', 'conv-1', fingerprint='fp1') is None

    old = time.time() - 1200
    os.utime(blob.path, (old, old))
    epoch = storage_helpers.get_playback_failure_retry_epoch('user-1', 'conv-1', fingerprint='fp1')
    assert epoch == f'mf{blob.generation}'

    # Terminal verdicts stay terminal.
    blob.path.write_text('fp1:source_manifest_changed')
    os.utime(blob.path, (old, old))
    assert storage_helpers.get_playback_failure_retry_epoch('user-1', 'conv-1', fingerprint='fp1') is None
