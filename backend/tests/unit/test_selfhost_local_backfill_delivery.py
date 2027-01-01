"""Self-hosted local backfill delivery guard tests."""

import pytest

from utils.sync import stage as sync_stage, uid_sequencer


def test_foreign_delivery_default_rejects_local_backfill(monkeypatch):
    monkeypatch.setenv('OMI_ENV_STAGE', 'local')
    monkeypatch.delenv('SELFHOST_ALLOW_LOCAL_BACKFILL_DELIVERY', raising=False)
    assert uid_sequencer.foreign_delivery({'lane': 'backfill'}) is True
    assert uid_sequencer.foreign_delivery({'lane': 'fresh'}) is False


def test_foreign_delivery_allows_unsequenced_local_backfill_when_enabled(monkeypatch):
    monkeypatch.setenv('OMI_ENV_STAGE', 'local')
    monkeypatch.setenv('SELFHOST_ALLOW_LOCAL_BACKFILL_DELIVERY', 'true')
    assert uid_sequencer.foreign_delivery({'lane': 'backfill'}) is False
    assert uid_sequencer.foreign_delivery({'lane': 'fresh'}) is False
    assert uid_sequencer.foreign_delivery({'lane': 'backfill', 'sequencer_epoch': 1}) is True
    assert uid_sequencer.foreign_delivery({'lane': 'fresh', 'sequencer_epoch': 1}) is True


@pytest.mark.parametrize('stage_value', ['dev', 'offline'])
def test_foreign_delivery_still_rejects_backfill_in_other_nonprod_stages(monkeypatch, stage_value):
    monkeypatch.setenv('OMI_ENV_STAGE', stage_value)
    monkeypatch.setenv('SELFHOST_ALLOW_LOCAL_BACKFILL_DELIVERY', 'true')
    assert uid_sequencer.foreign_delivery({'lane': 'backfill'}) is True


def test_foreign_delivery_still_fails_closed_on_missing_stage(monkeypatch):
    monkeypatch.delenv('OMI_ENV_STAGE', raising=False)
    monkeypatch.setenv('SELFHOST_ALLOW_LOCAL_BACKFILL_DELIVERY', 'true')
    with pytest.raises(sync_stage.InvalidSyncStage):
        uid_sequencer.foreign_delivery({'lane': 'backfill'})
