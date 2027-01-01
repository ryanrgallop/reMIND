"""Hosted MCP OAuth scope list shared by the authorization server and helpers.

Pure module (no imports) so both ``database`` and ``utils`` layers can consume
the same literal without a database -> utils dependency.
"""

# Granted automatically to every MCP API key, including legacy keys repaired on
# their next authentication. Corrections belong here: renaming a misrecognised
# person is safe and reversible in place.
MCP_DEFAULT_API_KEY_SCOPES = [
    "memories.read",
    "memories.write",
    "conversations.read",
    "action_items.read",
    "action_items.write",
    "goals.read",
    "chat.read",
    "screen_activity.read",
    "people.read",
    "people.rename",
]

# Never granted implicitly -- not to legacy keys, not to newly created keys, not
# by default. Granular write/delete/triage/voice-training scopes and cleanup
# require an explicit request at key/consent time.
MCP_OPT_IN_SCOPES = [
    "people.cleanup",
    "memories.create",
    "memories.update",
    "memories.delete",
    "action_items.create",
    "action_items.update",
    "action_items.delete",
    "conversations.update",
    "conversations.delete",
    "people.create",
    "speakers.assign",
    "speakers.train",
    "review.read",
    "agents.notify",
]

# Umbrella write scopes that satisfy their granular CRUD equivalents for
# backward compatibility with legacy API keys and OAuth tokens.
MCP_SCOPE_ALIASES = {
    "memories.write": ("memories.create", "memories.update", "memories.delete"),
    "action_items.write": ("action_items.create", "action_items.update", "action_items.delete"),
}

# Recommended presets for scoped API key creation (UI, CLI, docs).
MCP_SCOPE_PRESETS = {
    "read_only": [
        "memories.read",
        "conversations.read",
        "action_items.read",
        "goals.read",
        "chat.read",
        "screen_activity.read",
        "people.read",
        "review.read",
    ],
    "triage": [
        "memories.read",
        "memories.create",
        "memories.update",
        "conversations.read",
        "conversations.update",
        "action_items.read",
        "action_items.create",
        "action_items.update",
        "goals.read",
        "chat.read",
        "screen_activity.read",
        "people.read",
        "people.create",
        "people.rename",
        "speakers.assign",
        "review.read",
    ],
    "full": [
        "memories.read",
        "memories.create",
        "memories.update",
        "memories.delete",
        "conversations.read",
        "conversations.update",
        "conversations.delete",
        "action_items.read",
        "action_items.create",
        "action_items.update",
        "action_items.delete",
        "goals.read",
        "chat.read",
        "screen_activity.read",
        "people.read",
        "people.create",
        "people.rename",
        "people.cleanup",
        "speakers.assign",
        "speakers.train",
        "review.read",
        "agents.notify",
    ],
}

# Everything a caller may legitimately ask for.
MCP_SUPPORTED_SCOPES = MCP_DEFAULT_API_KEY_SCOPES + MCP_OPT_IN_SCOPES

# Connector product contract. OAuth required scopes are implied only by the
# authorization server's existing first-party ChatGPT policy. API-key defaults
# describe client minting, not the legacy key-repair/full-access policy above.
_CONNECTOR_READ_SCOPES = ("memories.read", "conversations.read", "action_items.read", "goals.read")

CONNECTOR_ACCESS_REGISTRY = {
    "chatgpt": {
        "client_ids": ("omi-chatgpt-prod", "omi-chatgpt-dev"),
        "required_scopes": _CONNECTOR_READ_SCOPES,
        "default_scopes": _CONNECTOR_READ_SCOPES,
    },
    "mcp_api_key": {
        "client_ids": (),
        "required_scopes": (),
        "default_scopes": _CONNECTOR_READ_SCOPES,
    },
    "claude": {
        "client_ids": ("omi-claude-prod", "omi-claude-dev"),
        "required_scopes": (),
        "default_scopes": (),
    },
}

# Read-only scope set requested by Connect an Agent / Settings key minting.
MCP_READ_ONLY_API_KEY_SCOPES = list(CONNECTOR_ACCESS_REGISTRY["mcp_api_key"]["default_scopes"])

# Backward-compatible export. "Full access" historically meant the automatically
# granted key capabilities, so it stays aliased to the default grant -- risky new
# scopes are deliberately outside it.
MCP_FULL_ACCESS_SCOPES = list(MCP_DEFAULT_API_KEY_SCOPES)
