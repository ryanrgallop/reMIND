"""selfhost: phone-facing and reverse-proxy links to the local storage adapter.

The local storage adapter builds every file link from ``OMI_LOCAL_STORAGE_BASE_URL`` (e.g.
``http://omi-backend:8080/_local/storage``). Internal callers (the sync pipeline handing audio links to the
speech services) need that internal base, while clients reaching the backend via ``OMI_PUBLIC_URL`` or an
allowlisted host in ``OMI_LOCAL_STORAGE_PHONE_HOSTS`` need an externally reachable origin.

This ASGI middleware rewrites the internal base in buffered JSON responses without reflecting arbitrary
untrusted ``Host`` headers. When ``X-Forwarded-Proto`` (or uvicorn ``--proxy-headers``) reports ``https``,
rewritten links emit ``https://`` (using ``OMI_PUBLIC_URL`` when configured). Requests on unlisted hosts
over plain HTTP, streaming responses, and WebSockets pass through untouched.
"""

from __future__ import annotations

import os
from typing import Any, Awaitable, Callable, MutableMapping
from urllib.parse import urlsplit

PHONE_HOSTS_ENV = 'OMI_LOCAL_STORAGE_PHONE_HOSTS'
PUBLIC_URL_ENV = 'OMI_PUBLIC_URL'
_BASE_URL_ENV = 'OMI_LOCAL_STORAGE_BASE_URL'
_STORAGE_PATH = '/_local/storage'

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def phone_hosts_from_env() -> frozenset[str]:
    raw = os.environ.get(PHONE_HOSTS_ENV, '')
    return frozenset(h.strip().lower() for h in raw.split(',') if h.strip())


def public_url_from_env() -> str | None:
    raw = os.environ.get(PUBLIC_URL_ENV, '').strip()
    return raw or None


def _parse_public_url(raw: str | None) -> tuple[str, str, str, frozenset[str]] | None:
    if not raw:
        return None
    parsed = urlsplit(raw.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if scheme not in {'http', 'https'} or not netloc:
        return None
    path = parsed.path.rstrip('/')
    aliases = {netloc}
    if scheme == 'https':
        if netloc.endswith(':443'):
            aliases.add(netloc[:-4])
        elif ':' not in netloc or (netloc.startswith('[') and netloc.endswith(']')):
            aliases.add(f'{netloc}:443')
    elif scheme == 'http':
        if netloc.endswith(':80'):
            aliases.add(netloc[:-3])
        elif ':' not in netloc or (netloc.startswith('[') and netloc.endswith(']')):
            aliases.add(f'{netloc}:80')
    return scheme, netloc, path, frozenset(aliases)


def _is_loopback_host(host: str) -> bool:
    if not host:
        return False
    if host.startswith('['):
        name = host.split(']', 1)[0] + ']'
    else:
        name = host.split(':', 1)[0]
    return name in {'localhost', '127.0.0.1', '[::1]'}


def _header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get('headers') or ():
        if key.lower() == name:
            return value
    return None


def _forwarded_proto(scope: Scope) -> str | None:
    raw = _header(scope, b'x-forwarded-proto')
    if not raw:
        return None
    proto = raw.decode('latin-1').split(',', 1)[0].strip().lower()
    return proto if proto in {'http', 'https'} else None


def _is_json(headers: list[tuple[bytes, bytes]]) -> bool:
    content_type = b''
    for key, value in headers:
        lowered = key.lower()
        if lowered == b'content-encoding' and value.strip().lower() not in (b'', b'identity'):
            return False
        if lowered == b'content-type':
            content_type = value.lower()
    return content_type.startswith(b'application/json')


class LocalStoragePhoneLinksMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        internal_base: str,
        phone_hosts: frozenset[str] = frozenset(),
        public_url: str | None = None,
    ):
        self.app = app
        self.internal_base = internal_base.rstrip('/').encode()
        self.phone_hosts = phone_hosts
        parsed_public = _parse_public_url(public_url)
        if parsed_public is not None:
            self.public_scheme, self.public_host, self.public_path, self.public_host_aliases = parsed_public
        else:
            self.public_scheme = None
            self.public_host = None
            self.public_path = ''
            self.public_host_aliases = frozenset()
        self.effective_phone_hosts = self.phone_hosts | self.public_host_aliases

    def _resolve_target_base(self, scope: Scope) -> bytes | None:
        forwarded_proto = _forwarded_proto(scope)
        scope_scheme = str(scope.get('scheme') or 'http').lower()
        scheme = forwarded_proto or scope_scheme

        raw_host = (_header(scope, b'host') or b'').decode('latin-1').strip().lower()
        raw_xfh = (_header(scope, b'x-forwarded-host') or b'').decode('latin-1').split(',', 1)[0].strip().lower()

        matched_host: str | None = None
        if raw_xfh and raw_xfh in self.effective_phone_hosts:
            matched_host = raw_xfh
        elif raw_host and raw_host in self.effective_phone_hosts:
            matched_host = raw_host

        if self.public_host and matched_host in self.public_host_aliases:
            effective_scheme = (
                'https' if (scheme == 'https' or (forwarded_proto is None and self.public_scheme == 'https')) else scheme
            )
            return f'{effective_scheme}://{self.public_host}{self.public_path}{_STORAGE_PATH}'.encode()

        if (
            self.public_host
            and scheme == 'https'
            and (
                matched_host is None
                or (_is_loopback_host(matched_host) and not _is_loopback_host(self.public_host))
            )
        ):
            return f'https://{self.public_host}{self.public_path}{_STORAGE_PATH}'.encode()

        if matched_host is not None:
            return f'{scheme}://{matched_host}{_STORAGE_PATH}'.encode()

        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return

        phone_base = self._resolve_target_base(scope)
        if phone_base is None or phone_base == self.internal_base:
            await self.app(scope, receive, send)
            return

        start: Message | None = None
        chunks: list[bytes] = []
        passthrough = False

        async def wrapped_send(message: Message) -> None:
            nonlocal start, passthrough
            if passthrough:
                await send(message)
                return
            if message['type'] == 'http.response.start':
                if not _is_json(list(message.get('headers') or [])):
                    passthrough = True
                    await send(message)
                    return
                start = message
                return
            if message['type'] == 'http.response.body' and start is not None:
                chunks.append(message.get('body', b''))
                if message.get('more_body', False):
                    return
                body = b''.join(chunks).replace(self.internal_base, phone_base)
                headers = [(k, v) for k, v in start.get('headers') or [] if k.lower() != b'content-length']
                headers.append((b'content-length', str(len(body)).encode()))
                await send({**start, 'headers': headers})
                await send({'type': 'http.response.body', 'body': body, 'more_body': False})
                return
            await send(message)

        await self.app(scope, receive, wrapped_send)


def install_phone_links(app: Any) -> bool:
    """Install the middleware when phone hosts or OMI_PUBLIC_URL and the local storage base are configured."""

    hosts = phone_hosts_from_env()
    public_url = public_url_from_env()
    base = os.environ.get(_BASE_URL_ENV, '').strip()
    if (not hosts and _parse_public_url(public_url) is None) or not base:
        return False
    app.add_middleware(
        LocalStoragePhoneLinksMiddleware,
        internal_base=base,
        phone_hosts=hosts,
        public_url=public_url,
    )
    return True
