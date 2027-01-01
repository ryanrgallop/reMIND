from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from typing import Optional
from urllib.parse import urlparse

import httpx

_TRUTHY = {'1', 'true', 'yes', 'on'}
_FALSY = {'0', 'false', 'no', 'off'}

# Cloud instance metadata and link-local control-plane hosts are always blocked.
_BLOCKED_METADATA_HOSTS = frozenset(
    {
        '169.254.169.254',
        'fd00:ec2::254',
        'metadata',
        'metadata.google.internal',
        'metadata.goog',
    }
)

# Internal Docker Compose service names in reMIND are never valid external agent targets.
_BLOCKED_INTERNAL_HOSTS = frozenset(
    {
        'postgres',
        'kor',
        'redis',
        'qdrant',
        'pinecone-qdrant',
        'typesense',
        'llm-shim',
        'speech',
        'tts-kokoro',
        'scheduler',
        'omi-pusher',
        'omi-finalizer',
        'omi-backend',
        'desktop-backend',
    }
)

_PRIVATE_HOST_ALIASES = frozenset({'host.docker.internal', 'gateway.docker.internal'})
_LOOPBACK_HOST_ALIASES = frozenset({'localhost', 'localhost.localdomain'})
# RFC 6598 shared/CGNAT space (0x64400000/10) and cloud metadata (0x646464c8)
_CGNAT_NET = ipaddress.IPv4Network((0x64400000, 10))
_ALIBABA_META_IP = ipaddress.IPv4Address(0x646464C8)
_AZURE_META_IP = ipaddress.IPv4Address('168.63.129.16')
_AWS_META_V6 = ipaddress.ip_address('fd00:ec2::254')
_NAT64_WELL_KNOWN_NET = ipaddress.IPv6Network('64:ff9b::/96')
_TRANSITION_V6_NETS = (
    ipaddress.IPv6Network('64:ff9b:1::/48'),
    ipaddress.IPv6Network('2002::/16'),
    ipaddress.IPv6Network('2001::/32'),
)


def allow_private_external_agent_nets() -> bool:
    raw = os.getenv('OMI_EXTERNAL_AGENTS_ALLOW_PRIVATE_NETS', '').strip().lower()
    if raw in _TRUTHY:
        return True
    if raw in _FALSY:
        return False
    # Safe default: auto-allow LAN / host.docker.internal only on explicit single-user installs.
    return os.getenv('OMI_AUTH_SINGLE_USER', 'false').strip().lower() in _TRUTHY


def allow_loopback_external_agent_nets() -> bool:
    raw = os.getenv('OMI_EXTERNAL_AGENTS_ALLOW_LOOPBACK', '').strip().lower()
    return raw in _TRUTHY


def _parse_ip(host: str) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    cleaned = host.strip().strip('[]')
    if '%' in cleaned:
        cleaned = cleaned.split('%', 1)[0]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _is_noncanonical_numeric_ipv4(host: str) -> bool:
    if not host or ':' in host:
        return False
    try:
        socket.inet_aton(host)
        return True
    except OSError:
        return False


def check_outbound_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private: bool,
    allow_loopback: bool,
) -> Optional[str]:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64_WELL_KNOWN_NET:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            embedded_reason = check_outbound_ip(
                embedded, allow_private=allow_private, allow_loopback=allow_loopback
            )
            if embedded_reason:
                return embedded_reason
            if not allow_private:
                return 'targets a NAT64 IPv6 transition address'
        if any(ip in net for net in _TRANSITION_V6_NETS) and not allow_private:
            return 'targets an IPv6 transition network address'
    if ip.is_link_local or ip == _ALIBABA_META_IP or ip == _AZURE_META_IP or ip == _AWS_META_V6:
        return 'targets a blocked link-local or cloud metadata address'
    if ip.is_multicast or ip.is_unspecified:
        return 'targets a non-routable multicast or unspecified address'
    if ip.is_loopback:
        if not allow_loopback:
            return 'targets a blocked loopback address'
        return None
    if ip.is_private or ip.is_reserved or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET):
        if not allow_private:
            return 'targets a private network address (set OMI_EXTERNAL_AGENTS_ALLOW_PRIVATE_NETS=true for single-owner LAN/tailnet agents)'
    return None


def validate_outbound_url(
    url: str,
    *,
    field_name: str = 'endpoint_url',
    resolve_dns: bool = False,
) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or '').strip().lower().rstrip('.')
    if not host:
        raise ValueError(f'{field_name} must include a hostname')

    allow_private = allow_private_external_agent_nets()
    allow_loopback = allow_loopback_external_agent_nets()

    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError(f'{field_name} targets a blocked cloud metadata host')
    if host in _BLOCKED_INTERNAL_HOSTS:
        raise ValueError(f'{field_name} targets an internal service host')
    if host in _LOOPBACK_HOST_ALIASES or host.endswith('.localhost'):
        if not allow_loopback:
            raise ValueError(f'{field_name} targets a blocked loopback host')
    if host in _PRIVATE_HOST_ALIASES and not allow_private:
        raise ValueError(
            f'{field_name} targets a private host alias (set OMI_EXTERNAL_AGENTS_ALLOW_PRIVATE_NETS=true on single-owner installs)'
        )

    literal_ip = _parse_ip(host)
    if literal_ip is not None:
        reason = check_outbound_ip(literal_ip, allow_private=allow_private, allow_loopback=allow_loopback)
        if reason:
            raise ValueError(f'{field_name} {reason}')
        return url
    if _is_noncanonical_numeric_ipv4(host):
        raise ValueError(f'{field_name} uses a non-canonical numeric IP host')

    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == 'https' else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f'{field_name} hostname could not be resolved') from exc
        if not infos:
            raise ValueError(f'{field_name} hostname resolved to no addresses')
        for _family, _socktype, _proto, _canonname, sockaddr in infos:
            ip = _parse_ip(str(sockaddr[0]))
            if ip is None:
                continue
            reason = check_outbound_ip(ip, allow_private=allow_private, allow_loopback=allow_loopback)
            if reason:
                raise ValueError(f'{field_name} {reason}')

    return url


async def ssrf_request_hook(request: httpx.Request) -> None:
    try:
        await asyncio.to_thread(validate_outbound_url, str(request.url), field_name='url', resolve_dns=True)
    except ValueError as exc:
        raise httpx.ConnectError(str(exc), request=request) from exc


def make_safe_async_client(timeout: float | httpx.Timeout) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        event_hooks={'request': [ssrf_request_hook]},
    )
