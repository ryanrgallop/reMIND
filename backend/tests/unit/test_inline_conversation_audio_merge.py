import threading
import time
from concurrent.futures import Future


def test_inline_conversation_artifact_build_runs_without_cloud_tasks(monkeypatch):
    from utils.other import storage

    monkeypatch.setenv('AUDIO_MERGE_DISPATCH_MODE', 'inline')
    monkeypatch.setattr(storage, 'playback_on_demand', lambda: False)

    cloud_calls = []
    monkeypatch.setattr(storage, 'enqueue_audio_merge_job', lambda payload: cloud_calls.append(payload))

    inline_calls = []
    started = threading.Event()
    release = threading.Event()

    def fake_inline(payload):
        inline_calls.append(payload)
        started.set()
        release.wait(timeout=2.0)

    monkeypatch.setattr(storage, '_run_inline_conversation_merge_task', fake_inline)

    f1 = storage.enqueue_conversation_artifact_build('u1', 'c1', 'fp1', caller='sync_urls')
    assert isinstance(f1, Future)
    assert started.wait(timeout=2.0)

    # Duplicate in-flight (conversation_id, fingerprint) reuses the same future.
    f2 = storage.enqueue_conversation_artifact_build('u1', 'c1', 'fp1', caller='sync_urls')
    assert f2 is f1

    release.set()
    f1.result(timeout=2.0)
    assert cloud_calls == []
    assert len(inline_calls) == 1
    assert inline_calls[0]['conversation_id'] == 'c1'
    assert inline_calls[0]['fingerprint'] == 'fp1'


def test_cloud_tasks_conversation_artifact_build_delegates_when_enabled(monkeypatch):
    from utils.other import storage

    monkeypatch.setenv('AUDIO_MERGE_DISPATCH_MODE', 'cloud_tasks')
    monkeypatch.setattr(storage, 'playback_on_demand', lambda: False)

    cloud_calls = []
    monkeypatch.setattr(storage, 'enqueue_audio_merge_job', lambda payload: cloud_calls.append(payload))

    res = storage.enqueue_conversation_artifact_build('u1', 'c2', 'fp2', caller='sync_urls')
    assert res is None
    assert len(cloud_calls) == 1
    assert cloud_calls[0]['conversation_id'] == 'c2'
