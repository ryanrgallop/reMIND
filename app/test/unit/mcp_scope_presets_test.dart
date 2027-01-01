import 'package:flutter_test/flutter_test.dart';
import 'package:omi/utils/mcp_scope_presets.dart';

void main() {
  group('MCP scope presets', () {
    test('read-only and triage exclude destructive and voiceprint scopes', () {
      const sensitive = [
        'memories.delete',
        'conversations.delete',
        'action_items.delete',
        'people.cleanup',
        'speakers.train',
        'agents.notify',
      ];
      for (final scope in sensitive) {
        expect(kMcpReadOnlyPresetScopes, isNot(contains(scope)));
        expect(kMcpTriagePresetScopes, isNot(contains(scope)));
        expect(kMcpFullPresetScopes, contains(scope));
      }
    });

    test('all preset scopes exist in kMcpScopeOptions', () {
      final optionScopes = kMcpScopeOptions.map((o) => o.scope).toSet();
      expect(optionScopes.containsAll(kMcpReadOnlyPresetScopes), isTrue);
      expect(optionScopes.containsAll(kMcpTriagePresetScopes), isTrue);
      expect(optionScopes.containsAll(kMcpFullPresetScopes), isTrue);
    });

    test('detectMcpScopePreset and mcpScopeSummary round-trip presets', () {
      expect(detectMcpScopePreset(kMcpReadOnlyPresetScopes), McpScopePreset.readOnly);
      expect(detectMcpScopePreset(kMcpTriagePresetScopes), McpScopePreset.triage);
      expect(detectMcpScopePreset(kMcpFullPresetScopes), McpScopePreset.full);
      expect(detectMcpScopePreset(['memories.read', 'conversations.read']), McpScopePreset.custom);

      expect(mcpScopeSummary(kMcpReadOnlyPresetScopes), 'Read-only · 8 scopes');
      expect(mcpScopeSummary(kMcpTriagePresetScopes), 'Triage · 16 scopes');
      expect(mcpScopeSummary(kMcpFullPresetScopes), 'Full access · 22 scopes');
      expect(mcpScopeSummary(['memories.read']), 'Custom · 1 scope');
      expect(mcpScopeSummary(null), 'Legacy default scopes');
    });
  });
}
