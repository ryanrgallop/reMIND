"""selfhost: voice-message transcription names its temp blob by an absolute /tmp path; with
OMI_LOCAL_STORAGE_ABSOLUTE_NAMES the local adapter keys it without the leading slash (upload, URL, delete agree)."""
from pathlib import Path

import pytest

from utils.other.local_storage import LocalStorageClient
from tests.unit.test_local_storage import _configure


def test_absolute_name_refused_without_flag(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.delenv('OMI_LOCAL_STORAGE_ABSOLUTE_NAMES', raising=False)
    with pytest.raises(ValueError, match='Unsafe'):
        LocalStorageClient.from_env().bucket('syncing').blob('/tmp/uid_x.wav')


def test_absolute_name_round_trip_with_flag(monkeypatch, tmp_path):
    storage_root = _configure(monkeypatch, tmp_path)
    monkeypatch.setenv('OMI_LOCAL_STORAGE_ABSOLUTE_NAMES', 'true')
    src = tmp_path / 'answer.wav'
    src.write_bytes(b'RIFF-test')
    bucket = LocalStorageClient.from_env().bucket('syncing')
    blob = bucket.blob(str(src))
    assert blob.name == str(src).lstrip('/')
    blob.upload_from_filename(str(src))
    assert bucket.blob(str(src)).exists()
    assert (storage_root / 'syncing' / blob.name).read_bytes() == b'RIFF-test'
    bucket.blob(str(src)).delete()
    assert not bucket.blob(str(src)).exists()


def test_traversal_still_refused_with_flag(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv('OMI_LOCAL_STORAGE_ABSOLUTE_NAMES', 'true')
    with pytest.raises(ValueError, match='Unsafe'):
        LocalStorageClient.from_env().bucket('syncing').blob('/tmp/../../escape')
