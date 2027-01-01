enum McpScopePreset {
  readOnly,
  triage,
  full,
  custom,
}

class McpScopeOption {
  const McpScopeOption({
    required this.scope,
    required this.label,
    required this.group,
    this.sensitive = false,
  });

  final String scope;
  final String label;
  final String group;
  final bool sensitive;
}

const List<McpScopeOption> kMcpScopeOptions = [
  McpScopeOption(scope: 'memories.read', label: 'Read memories', group: 'Read'),
  McpScopeOption(scope: 'conversations.read', label: 'Read conversations', group: 'Read'),
  McpScopeOption(scope: 'action_items.read', label: 'Read action items', group: 'Read'),
  McpScopeOption(scope: 'goals.read', label: 'Read goals', group: 'Read'),
  McpScopeOption(scope: 'chat.read', label: 'Read chat history', group: 'Read'),
  McpScopeOption(scope: 'screen_activity.read', label: 'Read screen activity', group: 'Read'),
  McpScopeOption(scope: 'people.read', label: 'Read people', group: 'Read'),
  McpScopeOption(scope: 'review.read', label: 'Read review queue', group: 'Read'),
  McpScopeOption(scope: 'memories.create', label: 'Create memories', group: 'Create & Edit'),
  McpScopeOption(scope: 'memories.update', label: 'Edit memories', group: 'Create & Edit'),
  McpScopeOption(scope: 'conversations.update', label: 'Edit conversations', group: 'Create & Edit'),
  McpScopeOption(scope: 'action_items.create', label: 'Create action items', group: 'Create & Edit'),
  McpScopeOption(scope: 'action_items.update', label: 'Update action items', group: 'Create & Edit'),
  McpScopeOption(scope: 'people.create', label: 'Create people', group: 'Create & Edit'),
  McpScopeOption(scope: 'people.rename', label: 'Rename people', group: 'Create & Edit'),
  McpScopeOption(scope: 'speakers.assign', label: 'Assign speakers', group: 'Create & Edit'),
  McpScopeOption(scope: 'memories.delete', label: 'Delete memories', group: 'Destructive & Voiceprints', sensitive: true),
  McpScopeOption(
    scope: 'conversations.delete',
    label: 'Delete conversations',
    group: 'Destructive & Voiceprints',
    sensitive: true,
  ),
  McpScopeOption(
    scope: 'action_items.delete',
    label: 'Delete action items',
    group: 'Destructive & Voiceprints',
    sensitive: true,
  ),
  McpScopeOption(scope: 'people.cleanup', label: 'Dismiss people', group: 'Destructive & Voiceprints', sensitive: true),
  McpScopeOption(
    scope: 'speakers.train',
    label: 'Enroll voiceprints',
    group: 'Destructive & Voiceprints',
    sensitive: true,
  ),
  McpScopeOption(
    scope: 'agents.notify',
    label: 'Ring watch & request approvals',
    group: 'Destructive & Voiceprints',
    sensitive: true,
  ),
];

const List<String> kMcpReadOnlyPresetScopes = [
  'memories.read',
  'conversations.read',
  'action_items.read',
  'goals.read',
  'chat.read',
  'screen_activity.read',
  'people.read',
  'review.read',
];

const List<String> kMcpTriagePresetScopes = [
  ...kMcpReadOnlyPresetScopes,
  'memories.create',
  'memories.update',
  'conversations.update',
  'action_items.create',
  'action_items.update',
  'people.create',
  'people.rename',
  'speakers.assign',
];

const List<String> kMcpFullPresetScopes = [
  ...kMcpTriagePresetScopes,
  'memories.delete',
  'conversations.delete',
  'action_items.delete',
  'people.cleanup',
  'speakers.train',
  'agents.notify',
];

List<String> mcpScopesForPreset(McpScopePreset preset) {
  return switch (preset) {
    McpScopePreset.readOnly => List<String>.from(kMcpReadOnlyPresetScopes),
    McpScopePreset.triage => List<String>.from(kMcpTriagePresetScopes),
    McpScopePreset.full => List<String>.from(kMcpFullPresetScopes),
    McpScopePreset.custom => List<String>.from(kMcpReadOnlyPresetScopes),
  };
}

String mcpPresetLabel(McpScopePreset preset) {
  return switch (preset) {
    McpScopePreset.readOnly => 'Read-only',
    McpScopePreset.triage => 'Triage',
    McpScopePreset.full => 'Full',
    McpScopePreset.custom => 'Custom',
  };
}

String mcpPresetDescription(McpScopePreset preset) {
  return switch (preset) {
    McpScopePreset.readOnly => 'Search and read transcripts, memories, tasks, people, and review queues.',
    McpScopePreset.triage => 'Read plus create/edit tasks, memories, titles, people, and speaker labels. No deletes or voiceprint training.',
    McpScopePreset.full => 'All permissions, including permanent deletes and voiceprint enrollment.',
    McpScopePreset.custom => 'Choose individual permissions below.',
  };
}

McpScopePreset detectMcpScopePreset(Iterable<String>? scopes) {
  if (scopes == null) return McpScopePreset.custom;
  final set = scopes.toSet();
  if (set.length == kMcpReadOnlyPresetScopes.length && set.containsAll(kMcpReadOnlyPresetScopes)) {
    return McpScopePreset.readOnly;
  }
  if (set.length == kMcpTriagePresetScopes.length && set.containsAll(kMcpTriagePresetScopes)) {
    return McpScopePreset.triage;
  }
  if (set.length == kMcpFullPresetScopes.length && set.containsAll(kMcpFullPresetScopes)) {
    return McpScopePreset.full;
  }
  return McpScopePreset.custom;
}

String mcpScopeSummary(Iterable<String>? scopes) {
  if (scopes == null || scopes.isEmpty) return 'Legacy default scopes';
  final unique = scopes.toSet();
  final preset = detectMcpScopePreset(unique);
  final label = switch (preset) {
    McpScopePreset.readOnly => 'Read-only',
    McpScopePreset.triage => 'Triage',
    McpScopePreset.full => 'Full access',
    McpScopePreset.custom => 'Custom',
  };
  final count = unique.length;
  return '$label · $count ${count == 1 ? 'scope' : 'scopes'}';
}
