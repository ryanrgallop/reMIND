"""Tests for self-hosted refresh rotation grace window, family revocation, and pruning."""

from __future__ import annotations

import time

from google.api_core.exceptions import AlreadyExists
import pytest

from utils import selfhost_auth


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


def _token_version(db: _FakeFirestore, uid: str) -> int:
    snap = db.collection(selfhost_auth.USERS_COLLECTION).document(uid).get()
    return int((snap.to_dict() or {}).get('token_version', 0))


def _refresh_doc_count(db: _FakeFirestore, uid: str) -> int:
    coll = (
        db.collection(selfhost_auth.USERS_COLLECTION)
        .document(uid)
        .collection(selfhost_auth.REFRESH_TOKENS_SUBCOLLECTION)
    )
    return len(coll.list_documents())


def test_refresh_grace_allows_two_retries_then_revokes_only_that_family(monkeypatch, auth_env):
    db = _FakeFirestore()
    now = [int(time.time()) - 120]
    monkeypatch.setattr(selfhost_auth, '_now_ts', lambda: now[0])

    first_login = selfhost_auth.register_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )
    second_login = selfhost_auth.login_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )
    uid = first_login['uid']
    assert _token_version(db, uid) == 1

    # Rotate first login token.
    rot1 = selfhost_auth.refresh_session(first_login['refresh_token'], environ=auth_env, firestore_client=db)

    # Retries 1 and 2 within the 30s grace window succeed without bumping token_version.
    now[0] += 5
    grace1 = selfhost_auth.refresh_session(first_login['refresh_token'], environ=auth_env, firestore_client=db)
    now[0] += 5
    grace2 = selfhost_auth.refresh_session(first_login['refresh_token'], environ=auth_env, firestore_client=db)

    assert grace1['uid'] == uid
    assert grace2['uid'] == uid
    assert _token_version(db, uid) == 1

    # 3rd replay exceeds _REFRESH_ROTATION_MAX_GRACE_REPLAYS -> revokes only first_login's family.
    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(first_login['refresh_token'], environ=auth_env, firestore_client=db)

    assert _token_version(db, uid) == 1
    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(rot1['refresh_token'], environ=auth_env, firestore_client=db)
    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(grace2['refresh_token'], environ=auth_env, firestore_client=db)

    # Independent second login family stays alive.
    second_rot = selfhost_auth.refresh_session(second_login['refresh_token'], environ=auth_env, firestore_client=db)
    assert second_rot['uid'] == uid
    assert selfhost_auth.verify_access_token(second_rot['access_token'], environ=auth_env, firestore_client=db) == uid


def test_refresh_replay_after_grace_window_revokes_only_that_family(monkeypatch, auth_env):
    db = _FakeFirestore()
    now = [int(time.time()) - 120]
    monkeypatch.setattr(selfhost_auth, '_now_ts', lambda: now[0])

    first = selfhost_auth.register_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )
    companion = selfhost_auth.issue_companion_session(first['uid'], environ=auth_env, firestore_client=db)
    rot1 = selfhost_auth.refresh_session(first['refresh_token'], environ=auth_env, firestore_client=db)

    now[0] += selfhost_auth._REFRESH_ROTATION_GRACE_SECONDS + 1

    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(first['refresh_token'], environ=auth_env, firestore_client=db)

    assert _token_version(db, first['uid']) == 1
    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(rot1['refresh_token'], environ=auth_env, firestore_client=db)

    comp_rot = selfhost_auth.refresh_session(companion['refresh_token'], environ=auth_env, firestore_client=db)
    assert comp_rot['uid'] == first['uid']


def test_logged_out_refresh_token_has_no_grace_window(monkeypatch, auth_env):
    db = _FakeFirestore()
    now = [int(time.time()) - 120]
    monkeypatch.setattr(selfhost_auth, '_now_ts', lambda: now[0])

    session = selfhost_auth.register_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )
    selfhost_auth.logout_session(refresh_token=session['refresh_token'], firestore_client=db)

    with pytest.raises(selfhost_auth.InvalidRefreshTokenError):
        selfhost_auth.refresh_session(session['refresh_token'], environ=auth_env, firestore_client=db)


def test_refresh_prunes_old_revoked_and_expired_token_docs(monkeypatch, auth_env):
    db = _FakeFirestore()
    now = [int(time.time()) - 120]
    monkeypatch.setattr(selfhost_auth, '_now_ts', lambda: now[0])

    session = selfhost_auth.register_user(
        'owner@example.com', 'correct-horse-battery', environ=auth_env, firestore_client=db
    )
    uid = session['uid']

    tok = session['refresh_token']
    for _ in range(5):
        now[0] += 60
        tok = selfhost_auth.refresh_session(tok, environ=auth_env, firestore_client=db)['refresh_token']

    # 1 active + 5 recently rotated docs (<24h old).
    assert _refresh_doc_count(db, uid) == 6

    # Advance past 24h prune threshold and rotate once more.
    now[0] += selfhost_auth._REFRESH_PRUNE_AGE_SECONDS + 10
    tok = selfhost_auth.refresh_session(tok, environ=auth_env, firestore_client=db)['refresh_token']

    # The 5 old revoked docs were pruned; only the just-rotated doc and the newly issued doc remain.
    assert _refresh_doc_count(db, uid) == 2
