"""selfhost: account deletion purges the deleted user's files on the filesystem adapter.

Upstream skips both storage purges on the local/offline stage. With OMI_LOCAL_ACCOUNT_STORAGE_PURGE=true the purge
runs on Omi's local adapter, also sweeps screen frames and frame requests, leaves no folder named after the uid, and
never touches a user whose id merely starts with the deleted uid.
"""

import pytest

from utils.other import storage as storage_mod
from utils.other.local_storage import LocalStorageClient

UID = 'purge-uid'
NEIGHBOUR = 'purge-uidx'

LAYOUT = {
    'speech-profiles': ['{u}/speech_profile.wav'],
    'memories-recordings': ['{u}/conv-1.wav'],
    'private': [f'{p}/{{u}}/src/1.bin' for p in ('chunks', 'audio', 'merged', 'playback', 'raw-live', 'audio-outbox')],
    'sync-temporal': ['syncing/{u}/1.bin'],
    'audio-derived': ['chunks/{u}/src/1.bin', 'merged/{u}/1.bin'],
    'chat-files': ['{u}/a_thumbnail.png'],
    'screen-frames': ['{u}/conv-1/f.jpg', '{u}/conv-1/f_thumb.jpg'],
    'frame-requests': ['frame-requests/{u}/s.jpg'],
    'frame-requests-temporary': ['frame-requests/{u}/t.jpg'],
}


@pytest.fixture
def local_store(tmp_path, monkeypatch):
    client = LocalStorageClient(tmp_path)
    monkeypatch.setattr(storage_mod, '_get_storage_client', lambda: client)
    monkeypatch.setattr(storage_mod, 'speech_profiles_bucket', 'speech-profiles')
    monkeypatch.setattr(storage_mod, 'memories_recordings_bucket', 'memories-recordings')
    monkeypatch.setattr(storage_mod, 'private_cloud_sync_bucket', 'private')
    monkeypatch.setattr(storage_mod, 'syncing_local_bucket', 'sync-temporal')
    monkeypatch.setattr(storage_mod, 'chat_files_bucket', 'chat-files')
    monkeypatch.setenv('BUCKET_AUDIO_DERIVED', 'audio-derived')
    monkeypatch.setenv('BUCKET_SCREEN_FRAMES', 'screen-frames')
    monkeypatch.setenv('BUCKET_FRAME_REQUESTS', 'frame-requests')
    monkeypatch.setenv('BUCKET_FRAME_REQUESTS_TEMPORARY', 'frame-requests-temporary')
    monkeypatch.delenv('BUCKET_CANONICAL_AUDIO', raising=False)
    monkeypatch.setenv('OMI_ENV_STAGE', 'local')
    monkeypatch.setenv('PROVIDER_MODE', 'offline')
    for uid in (UID, NEIGHBOUR):
        for bucket, paths in LAYOUT.items():
            for path in paths:
                blob = client.bucket(bucket).blob(path.format(u=uid))
                blob.upload_from_string(b'x')
                blob.metadata = {'k': 'v'}
                blob.patch()
    return tmp_path


def _paths_with(root, uid):
    return sorted(str(p.relative_to(root)) for p in root.rglob('*') if uid in p.relative_to(root).parts)


def _purge(uid):
    storage_mod.delete_all_conversation_recordings(uid)
    storage_mod.delete_all_user_storage_objects(uid)


def test_local_stage_keeps_upstream_skip_without_flag(local_store, monkeypatch):
    monkeypatch.delenv('OMI_LOCAL_ACCOUNT_STORAGE_PURGE', raising=False)
    before = _paths_with(local_store, UID)
    _purge(UID)
    assert _paths_with(local_store, UID) == before


def test_flag_purges_every_file_and_folder_of_the_deleted_uid(local_store, monkeypatch):
    monkeypatch.setenv('OMI_LOCAL_ACCOUNT_STORAGE_PURGE', 'true')
    neighbour_before = _paths_with(local_store, NEIGHBOUR)
    assert _paths_with(local_store, UID)
    _purge(UID)
    assert _paths_with(local_store, UID) == []  # no files, no metadata, no empty uid folders
    assert _paths_with(local_store, NEIGHBOUR) == neighbour_before
