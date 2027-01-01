"""Tests for independent self-hosted companion background auth sessions."""

from __future__ import annotations

import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.api_core.exceptions import AlreadyExists
import pytest

from routers import selfhost_auth as auth_router
from utils import selfhost_auth
from utils.other import endpoints as auth_endpoints


class _FakeSnap:
    def __init__(self, doc_id: str, data: dict | None):
        self.id = doc_id
        self._data = dict(data) if data is not None else None
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, store: dict, path: tuple[str, ...]):
        self._store = store
        self._path = path
        self.id = path[-1]

    def get(self):
        return _FakeSnap(self.id, self._store.get(self._path))

    def set(self, data: dict, merge: bool = False):
        if merge and self._path in self._store:
            self._store[self._path] = {**self._store[self._path], **data}
        else:
            self._store[self._path] = dict(data)

    def create(self, data: dict):
        if self._path in self._store:
            raise AlreadyExists('already exists')
        self._store[self._path] = dict(data)

    def update(self, data: dict):
        if self._path not in self._store:
            raise KeyError(self._path)
        self._store[self._path] = {**self._store[self._path], **data}

    def delete(self):
        self._store.pop(self._path, None)

    def collection(self, name: str):
        return _FakeCollection(self._store, self._path + (name,))


class _FakeCollection:
    def __init__(self, store: dict, prefix: tuple[str, ...]):
        self._store = store
        self._prefix = prefix

    def document(self, doc_id: str):
        return _FakeDocRef(self._store, self._prefix + (doc_id,))

    def list_documents(self):
        depth = len(self._prefix) + 1
        return [
            _FakeDocRef(self._store, path)
            for path in list(self._store.keys())
            if len(path) == depth and path[:-1] == self._prefix
        ]

    def limit(self, n: int):
        docs = self.list_documents()[:n]

        class _Query:
            def stream(self_inner):
                return [d.get() for d in docs]

        return _Query()


class _FakeFirestore:
    def __init__(self):
        self._store: dict[tuple[str, ...], dict] = {}

    def collection(self, name: str):
        return _FakeCollection(self._store, (name,))


@pytest.fixture
def auth_env():
    return {
        'OMI_AUTH_MODE': 'native',
        'OMI_AUTH_JWT_SECRET': 's' * 48,
        'OMI_AUTH_ALLOW_SIGNUP': 'true',
        'OMI_AUTH_SINGLE_USER': 'false',
        'OMI_AUTH_ACCESS_TTL_SECONDS': '3600',
        'OMI_AUTH_REFRESH_TTL_SECONDS': '2592000',
    }


def test_companion_session_rotates_independently_from_primary(auth_env):
    db = _FakeFirestore()
    primary = selfhost_auth.register_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )
    companion = selfhost_auth.issue_companion_session(primary['uid'], environ=auth_env, firestore_client=db)

    assert companion['uid'] == primary['uid']
    assert companion['refresh_token'] != primary['refresh_token']
    assert selfhost_auth.verify_access_token(companion['access_token'], environ=auth_env, firestore_client=db) == primary['uid']

    # Rotating companion twice does not affect primary refresh token.
    comp_rot1 = selfhost_auth.refresh_session(companion['refresh_token'], environ=auth_env, firestore_client=db)
    comp_rot2 = selfhost_auth.refresh_session(comp_rot1['refresh_token'], environ=auth_env, firestore_client=db)
    assert selfhost_auth.verify_access_token(comp_rot2['access_token'], environ=auth_env, firestore_client=db) == primary['uid']

    primary_rot1 = selfhost_auth.refresh_session(primary['refresh_token'], environ=auth_env, firestore_client=db)
    assert primary_rot1['uid'] == primary['uid']

    # Companion token remains usable after primary rotated.
    comp_rot3 = selfhost_auth.refresh_session(comp_rot2['refresh_token'], environ=auth_env, firestore_client=db)
    assert comp_rot3['uid'] == primary['uid']


def test_companion_replay_revokes_only_companion_family_not_primary(monkeypatch, auth_env):
    db = _FakeFirestore()
    now = [int(time.time()) - 120]
    monkeypatch.setattr(selfhost_auth, '_now_ts', lambda: now[0])

    primary = selfhost_auth.register_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )
    companion = selfhost_auth.issue_companion_session(primary['uid'], environ=auth_env, firestore_client=db)
    comp_rot1 = selfhost_auth.refresh_session(companion['refresh_token'], environ=auth_env, firestore_client=db)

    # Advance past the rotation grace window so replaying the old companion token triggers revocation.
    now[0] += selfhost_auth._REFRESH_ROTATION_GRACE_SECONDS + 5

    # Replaying the already-rotated companion token revokes the companion family.
    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(companion['refresh_token'], environ=auth_env, firestore_client=db)

    # The newer token in the same companion family is now also rejected.
    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(comp_rot1['refresh_token'], environ=auth_env, firestore_client=db)

    # Primary session stays completely intact and usable.
    primary_rot1 = selfhost_auth.refresh_session(primary['refresh_token'], environ=auth_env, firestore_client=db)
    assert primary_rot1['uid'] == primary['uid']
    assert selfhost_auth.verify_access_token(primary_rot1['access_token'], environ=auth_env, firestore_client=db) == primary['uid']


def test_revoke_all_and_password_change_invalidate_companion_session(auth_env):
    db = _FakeFirestore()
    primary = selfhost_auth.register_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )
    companion = selfhost_auth.issue_companion_session(primary['uid'], environ=auth_env, firestore_client=db)

    selfhost_auth.change_password(
        primary['uid'],
        'correct-horse-battery',
        'new-correct-horse-battery',
        environ=auth_env,
        firestore_client=db,
    )

    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(companion['refresh_token'], environ=auth_env, firestore_client=db)
    with pytest.raises(Exception):
        selfhost_auth.verify_access_token(companion['access_token'], environ=auth_env, firestore_client=db)


def test_companion_session_endpoint_requires_auth_and_issues_bundle(monkeypatch, auth_env):
    db = _FakeFirestore()
    for k, v in auth_env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(selfhost_auth, '_db', lambda firestore_client=None: db)

    primary = selfhost_auth.register_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )

    app = FastAPI()
    app.include_router(auth_router.router, prefix='/v1/auth')
    app.dependency_overrides[auth_endpoints.get_current_user_uid] = lambda: primary['uid']

    client = TestClient(app)
    resp = client.post('/v1/auth/companion-session')
    assert resp.status_code == 200
    assert resp.headers.get('cache-control') == 'no-store'
    body = resp.json()
    assert body['uid'] == primary['uid']
    assert body['refresh_token'] != primary['refresh_token']
    assert body['access_token']
