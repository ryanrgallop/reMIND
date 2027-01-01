from __future__ import annotations

import pytest


def test_selfhost_unlimited_data_layer_unlocks_all_subscription_readers_and_speaker_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('OMI_AUTH_MODE', 'native')
    monkeypatch.setenv('OMI_AUTH_JWT_SECRET', 'a' * 48)
    monkeypatch.setenv('OMI_SELFHOST_UNLIMITED', 'true')
    monkeypatch.delenv('FIRESTORE_EMULATOR_HOST', raising=False)

    from database import users as users_db
    from models.users import PlanType, SubscriptionStatus
    from utils import speaker_permissions

    uid = 'selfhost-user-123'
    for sub in (
        users_db.get_user_subscription(uid, read_only=True),
        users_db.get_existing_user_subscription(uid),
        users_db.get_user_valid_subscription(uid, provision=False),
        users_db.get_user_valid_subscription(uid, provision=True),
    ):
        assert sub is not None
        assert sub.plan == PlanType.unlimited
        assert sub.status == SubscriptionStatus.active

    assert speaker_permissions.named_speaker_prompts_allowed(uid) is True
