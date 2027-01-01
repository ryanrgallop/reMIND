"""selfhost: SYNC_BACKFILL_INLINE_ENABLED runs backfill uploads inline instead of failing closed.

Offline pendant audio older than SYNC_FRESH_MAX_AGE_SECONDS (6 h) classifies as backfill. Without Cloud Tasks the
upstream route answers 503 backfill_capacity forever, so the phone retries the oldest file every 30 s and nothing
syncs. With the flag the upload takes the inline path fresh uploads already use; unset, upstream behavior holds.
"""

import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from tests.unit.test_sync_cloud_tasks import _load_sync_router_for_fast_path


async def _upload_backfill(flag):
    from starlette.datastructures import UploadFile

    module, saved_modules, _, BytesIO, _, _ = _load_sync_router_for_fast_path()
    module.start_background_task = MagicMock()
    module.is_cloud_tasks_dispatch_enabled = MagicMock(return_value=False)
    module.has_byok_keys = MagicMock(return_value=False)
    module.classify_sync_lane = MagicMock(
        return_value=types.SimpleNamespace(
            lane=module.SyncLane.BACKFILL,
            trust=types.SimpleNamespace(value='legacy'),
            reason='unbound_capture_time',
            maximum_age_seconds=45064,
            automatic_recovery_allowed=True,
        )
    )
    env = {} if flag is None else {'SYNC_BACKFILL_INLINE_ENABLED': flag}
    try:
        with patch.dict(os.environ, env):
            if flag is None:
                os.environ.pop('SYNC_BACKFILL_INLINE_ENABLED', None)
            upload = UploadFile(filename='historical.opus', file=BytesIO(b'\x00' * 10))
            response = await module.sync_local_files_v2(files=[upload], uid='test-uid')
        return response, module
    finally:
        sys.modules.pop('routers.sync', None)
        sys.modules.pop('utils.sync.pipeline', None)
        sys.modules.pop('utils.sync.ledger_completion', None)
        for mod_name, orig in saved_modules.items():
            if orig is None:
                sys.modules.pop(mod_name, None)
            else:
                sys.modules[mod_name] = orig


@pytest.mark.asyncio
@pytest.mark.parametrize('flag', [None, 'false'])
async def test_backfill_fails_closed_without_flag(flag):
    response, module = await _upload_backfill(flag)
    assert response.status_code == 503
    assert response.headers['x-omi-rate-limit-reason'] == 'backfill_capacity'
    module.start_background_task.assert_not_called()


@pytest.mark.asyncio
async def test_backfill_runs_inline_with_flag():
    response, module = await _upload_backfill('true')
    assert response.status_code == 202
    module.enqueue_sync_job.assert_not_called()
    module.start_background_task.assert_called_once()
