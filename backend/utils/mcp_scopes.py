from typing import Iterable, Optional, cast

from config.mcp_scopes import (
    MCP_DEFAULT_API_KEY_SCOPES as MCP_DEFAULT_API_KEY_SCOPES,
    MCP_FULL_ACCESS_SCOPES as MCP_FULL_ACCESS_SCOPES,
    MCP_OPT_IN_SCOPES as MCP_OPT_IN_SCOPES,
    MCP_READ_ONLY_API_KEY_SCOPES as MCP_READ_ONLY_API_KEY_SCOPES,
    MCP_SCOPE_ALIASES as MCP_SCOPE_ALIASES,
    MCP_SCOPE_PRESETS as MCP_SCOPE_PRESETS,
    MCP_SUPPORTED_SCOPES as MCP_SUPPORTED_SCOPES,
)

MCP_DEFAULT_APP_ID = "mcp-api"
MCP_MEMORY_GRANT_SCOPES = ["memories.read", "memories.write"]
MCP_MEMORY_WRITE_SCOPES = frozenset({"memories.write", "memories.create", "memories.update", "memories.delete"})
MCP_MEMORY_CONTROL_COLLECTION = "memory_control"
MCP_APP_KEY_MEMORY_GRANTS_DOC_ID = "app_key_memory_grants"


def expand_mcp_scopes(scopes: Optional[Iterable[str]]) -> set[str]:
    """Expand umbrella write scopes into their granular CRUD equivalents."""
    if not scopes:
        return set()
    expanded: set[str] = set()
    for scope in scopes:
        if not isinstance(scope, str):
            continue
        expanded.add(scope)
        expanded.update(MCP_SCOPE_ALIASES.get(scope, ()))
    return expanded


def has_mcp_scope(
    scopes: Optional[Iterable[str]],
    required_scope: str,
    *,
    granular_scope: Optional[str] = None,
) -> bool:
    """Return True if ``scopes`` satisfies ``required_scope`` or ``granular_scope``."""
    expanded = expand_mcp_scopes(scopes)
    if required_scope in expanded:
        return True
    if granular_scope is not None and granular_scope in expanded:
        return True
    return False


def has_any_memory_write_scope(scopes: Optional[Iterable[str]]) -> bool:
    """Return True if ``scopes`` grants any memory write capability."""
    if not scopes:
        return False
    return bool(set(scopes).intersection(MCP_MEMORY_WRITE_SCOPES))


def validate_mcp_scopes(scopes: object) -> bool:
    """Return True iff ``scopes`` is a non-empty list of supported MCP scopes."""
    if not isinstance(scopes, list) or not scopes:
        return False
    allowed = set(MCP_SUPPORTED_SCOPES)
    items = cast(list[object], scopes)
    return all(isinstance(scope, str) and scope in allowed for scope in items)


def normalize_mcp_scopes(
    scopes: Optional[list[str]],
    *,
    explicit_scopes: bool = False,
) -> list[str]:
    """Normalize MCP API key scopes while preserving explicitly narrowed grants.

    When ``explicit_scopes`` is False (legacy keys and omitted-scopes creation),
    keys receive the full compatibility default scope set plus any explicitly
    requested opt-in scopes. When ``explicit_scopes`` is True, only the
    caller's validated scope set is retained without widening to defaults.
    """
    raw_items: Iterable[object] = cast(Iterable[object], scopes) if isinstance(scopes, (list, tuple, set)) else ()
    if explicit_scopes:
        allowed = set(MCP_SUPPORTED_SCOPES)
        return sorted({scope for scope in raw_items if isinstance(scope, str) and scope in allowed})

    requested = {scope for scope in raw_items if isinstance(scope, str)}
    return sorted(set(MCP_DEFAULT_API_KEY_SCOPES).union(requested.intersection(MCP_OPT_IN_SCOPES)))
