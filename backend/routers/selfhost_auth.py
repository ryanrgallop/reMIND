"""Native self-hosted authentication endpoints mounted under ``/v1/auth``."""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from firebase_admin import auth as firebase_auth
from pydantic import BaseModel, Field

from utils import selfhost_auth
from utils.executors import critical_executor, db_executor, run_blocking
from utils.other import endpoints as auth_endpoints

logger = logging.getLogger(__name__)

router = APIRouter()


class RegisterRequest(BaseModel):
    email: str
    password: str
    name: Optional[str] = None
    display_name: Optional[str] = None


class LoginRequest(BaseModel):
    email: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=1)


class LogoutRequest(BaseModel):
    refresh_token: Optional[str] = None
    revoke_all: bool = False


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=1)


class AuthTokenResponse(BaseModel):
    uid: str
    email: Optional[str] = None
    display_name: Optional[str] = None
    access_token: str
    id_token: str
    refresh_token: str
    token_type: str = 'bearer'
    expires_in: int
    expires_at: str


class AuthModeResponse(BaseModel):
    mode: str
    allow_signup: bool
    single_user: bool
    has_users: bool
    can_register: bool
    google_oauth_configured: bool = False


class AuthUserResponse(BaseModel):
    uid: str
    email: Optional[str] = None
    display_name: Optional[str] = None
    email_verified: bool = True
    disabled: bool = False


class DeleteAuthAccountResponse(BaseModel):
    status: str = 'ok'
    deleted: bool = True
    uid: str


def _require_enabled() -> None:
    if not selfhost_auth.is_enabled():
        raise HTTPException(status_code=404, detail='Not Found')


def _set_no_store(response: Response) -> None:
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Pragma'] = 'no-cache'


@router.get('/mode', response_model=AuthModeResponse)
async def get_auth_mode() -> dict:
    _require_enabled()
    return await run_blocking(db_executor, selfhost_auth.get_auth_mode_info)


@router.post('/register', status_code=201, response_model=AuthTokenResponse)
async def register(body: RegisterRequest, request: Request, response: Response) -> dict:
    _require_enabled()
    _set_no_store(response)
    client_ip = request.client.host if request.client else None
    display_name = body.display_name if body.display_name is not None else body.name
    try:
        await run_blocking(
            critical_executor,
            lambda: selfhost_auth.enforce_register_rate_limit(client_ip),
        )
        return await run_blocking(
            critical_executor,
            lambda: selfhost_auth.register_user(body.email, body.password, display_name=display_name),
        )
    except selfhost_auth.RateLimitExceededError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={'Retry-After': str(exc.retry_after), 'Cache-Control': 'no-store'},
        ) from None
    except selfhost_auth.SelfhostAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post('/login', response_model=AuthTokenResponse)
async def login(body: LoginRequest, request: Request, response: Response) -> dict:
    _require_enabled()
    _set_no_store(response)
    client_ip = request.client.host if request.client else None
    try:
        await run_blocking(
            critical_executor,
            lambda: selfhost_auth.enforce_login_rate_limit(client_ip, body.email),
        )
        return await run_blocking(
            critical_executor,
            lambda: selfhost_auth.login_user(body.email, body.password),
        )
    except selfhost_auth.RateLimitExceededError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={'Retry-After': str(exc.retry_after), 'Cache-Control': 'no-store'},
        ) from None
    except selfhost_auth.SelfhostAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post('/refresh', response_model=AuthTokenResponse)
async def refresh(body: RefreshRequest, response: Response) -> dict:
    _require_enabled()
    _set_no_store(response)
    try:
        return await run_blocking(
            critical_executor,
            lambda: selfhost_auth.refresh_session(body.refresh_token),
        )
    except selfhost_auth.SelfhostAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post('/companion-session', response_model=AuthTokenResponse)
async def create_companion_session(
    response: Response,
    uid: str = Depends(auth_endpoints.get_current_user_uid),
) -> dict:
    _require_enabled()
    _set_no_store(response)
    try:
        return await run_blocking(
            critical_executor,
            lambda: selfhost_auth.issue_companion_session(uid),
        )
    except selfhost_auth.SelfhostAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post('/logout')
async def logout(
    response: Response,
    body: Optional[LogoutRequest] = None,
    authorization: Optional[str] = Header(default=None),
) -> dict:
    _require_enabled()
    _set_no_store(response)
    req = body or LogoutRequest()
    uid: Optional[str] = None

    if authorization:
        parts = authorization.split(' ')
        if len(parts) != 2 or parts[0].lower() != 'bearer':
            raise HTTPException(status_code=401, detail='Invalid authorization token')
        try:
            uid = await run_blocking(critical_executor, selfhost_auth.verify_access_token, parts[1])
        except firebase_auth.InvalidIdTokenError:
            raise HTTPException(status_code=401, detail='Invalid authorization token') from None
    elif not req.refresh_token:
        raise HTTPException(status_code=401, detail='Authorization header or refresh_token required')

    revoke_all = bool(req.revoke_all or (uid is not None and not req.refresh_token))
    await run_blocking(
        db_executor,
        lambda: selfhost_auth.logout_session(uid=uid, refresh_token=req.refresh_token, revoke_all=revoke_all),
    )
    return {'status': 'ok'}


@router.post('/change-password', response_model=AuthTokenResponse)
async def change_password(
    body: ChangePasswordRequest,
    response: Response,
    uid: str = Depends(auth_endpoints.get_current_user_uid),
) -> dict:
    _require_enabled()
    _set_no_store(response)
    try:
        return await run_blocking(
            critical_executor,
            lambda: selfhost_auth.change_password(uid, body.current_password, body.new_password),
        )
    except selfhost_auth.SelfhostAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.get('/me', response_model=AuthUserResponse)
async def get_me(uid: str = Depends(auth_endpoints.get_current_user_uid)) -> dict:
    _require_enabled()
    try:
        record = await run_blocking(db_executor, selfhost_auth.get_user, uid)
    except firebase_auth.UserNotFoundError:
        raise HTTPException(status_code=401, detail='Invalid authorization token') from None
    return {
        'uid': record.uid,
        'email': record.email,
        'display_name': record.display_name,
        'email_verified': record.email_verified,
        'disabled': record.disabled,
    }


@router.delete('/account', response_model=DeleteAuthAccountResponse)
async def delete_selfhost_account(
    response: Response,
    uid: str = Depends(auth_endpoints.get_current_user_uid_for_deletion_status),
) -> dict:
    _require_enabled()
    _set_no_store(response)
    try:
        await run_blocking(
            db_executor,
            lambda: selfhost_auth.delete_user(uid, delete_profile_doc=True),
        )
    except firebase_auth.UserNotFoundError:
        raise HTTPException(status_code=401, detail='Invalid authorization token') from None
    return {'status': 'ok', 'deleted': True, 'uid': uid}
