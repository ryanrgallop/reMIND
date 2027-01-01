import 'package:flutter_test/flutter_test.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/providers/external_agents_provider.dart';

ExternalAgent _sampleAgent({
  String id = 'agent-1',
  String name = 'Research Agent',
  ExternalAgentAdapter adapter = ExternalAgentAdapter.remindAgent,
  String endpointUrl = 'http://host.docker.internal:8765',
  bool hasAuthHeader = true,
  bool isDefault = false,
  ExternalAgentThreadMode threadMode = ExternalAgentThreadMode.main,
  String? avatarOverrideUrl,
  String? voiceOverrideId,
  String? avatarThumbnailPath = '/v1/external-agents/agent-1/avatar',
  String? effectiveVoiceId = 'af_heart',
  ExternalAgentDiscoveredMetadata? discovered,
}) {
  return ExternalAgent(
    id: id,
    name: name,
    adapter: adapter,
    endpointUrl: endpointUrl,
    hasAuthHeader: hasAuthHeader,
    isDefault: isDefault,
    threadMode: threadMode,
    avatarOverrideUrl: avatarOverrideUrl,
    voiceOverrideId: voiceOverrideId,
    avatarThumbnailPath: avatarThumbnailPath,
    effectiveVoiceId: effectiveVoiceId,
    discovered: discovered ??
        const ExternalAgentDiscoveredMetadata(
          chat: true,
          streaming: true,
          nativeTts: true,
          threads: true,
          displayName: 'Research Agent',
          voiceId: 'af_heart',
          features: ['chat', 'streaming', 'native_tts', 'threads'],
          source: 'manifest',
          reachable: true,
        ),
  );
}

void main() {
  group('ExternalAgent schema & validation', () {
    test('parses backend ExternalAgentResponse JSON and resolves avatar proxy URL', () {
      final agent = ExternalAgent.fromJson(const {
        'id': 'ag-42',
        'name': 'Lab Assistant',
        'adapter': 'remind_agent',
        'endpoint_url': 'http://host.docker.internal:8765',
        'has_auth_header': true,
        'model': null,
        'is_default': true,
        'thread_mode': 'dedicated',
        'avatar_override_url': null,
        'voice_override_id': 'am_michael',
        'effective_avatar_url': 'http://host.docker.internal:8765/avatar.png',
        'avatar_thumbnail_path': '/v1/external-agents/ag-42/avatar',
        'effective_voice_id': 'am_michael',
        'discovered': {
          'chat': true,
          'streaming': true,
          'native_tts': true,
          'threads': true,
          'approvals': false,
          'display_name': 'Lab Manifest Name',
          'avatar_url': 'http://host.docker.internal:8765/avatar.png',
          'voice_id': 'af_heart',
          'features': ['chat', 'streaming', 'native_tts', 'threads'],
          'source': 'manifest',
          'reachable': true,
        },
      });

      expect(agent.id, 'ag-42');
      expect(agent.adapter, ExternalAgentAdapter.remindAgent);
      expect(agent.threadMode, ExternalAgentThreadMode.dedicated);
      expect(agent.hasAuthHeader, isTrue);
      expect(agent.isDefault, isTrue);
      expect(agent.initials, 'LA');
      expect(
        agent.resolvedAvatarUrl('https://remind.example.com/'),
        'https://remind.example.com/v1/external-agents/ag-42/avatar',
      );
      expect(agent.usesBackendAvatarProxy('https://remind.example.com/'), isTrue);
      expect(agent.discovered.nativeTts, isTrue);
      expect(agent.discovered.features, containsAll(['chat', 'streaming', 'native_tts', 'threads']));
    });

    test('validateExternalAgentUrl enforces http/https, hostname, and no embedded credentials', () {
      expect(validateExternalAgentUrl('', fieldLabel: 'Endpoint URL'), isNotNull);
      expect(validateExternalAgentUrl('', fieldLabel: 'Avatar URL', requiredField: false), isNull);
      expect(validateExternalAgentUrl('ftp://example.com', fieldLabel: 'Endpoint URL'), isNotNull);
      expect(validateExternalAgentUrl('http://user:pass@example.com', fieldLabel: 'Endpoint URL'), isNotNull);
      expect(validateExternalAgentUrl('https://', fieldLabel: 'Endpoint URL'), isNotNull);
      expect(validateExternalAgentUrl('https://agent.example.com/v1', fieldLabel: 'Endpoint URL'), isNull);
      expect(validateExternalAgentUrl('http://host.docker.internal:8765', fieldLabel: 'Endpoint URL'), isNull);
    });

    test('ExternalAgentUpdatePayload serializes explicit clears and preserves omitted auth', () {
      const keepAuth = ExternalAgentUpdatePayload(
        name: 'Updated',
        model: '',
        includeModel: true,
        avatarOverrideUrl: '',
        includeAvatarOverrideUrl: true,
        voiceOverrideId: 'af_kore',
        includeVoiceOverrideId: true,
      );
      final keepJson = keepAuth.toJson();
      expect(keepJson.containsKey('auth_header'), isFalse);
      expect(keepJson.containsKey('clear_auth_header'), isFalse);
      expect(keepJson.containsKey('model'), isTrue);
      expect(keepJson['model'], isNull);
      expect(keepJson['avatar_override_url'], isNull);
      expect(keepJson['voice_override_id'], 'af_kore');

      const clearAuth = ExternalAgentUpdatePayload(clearAuthHeader: true);
      expect(clearAuth.toJson(), {'clear_auth_header': true});
    });
  });

  group('ExternalAgentsProvider', () {
    test('resolves activeAgent from default and supports switching to built-in or another agent', () {
      final a1 = _sampleAgent(id: 'a1', name: 'Alpha', isDefault: true, threadMode: ExternalAgentThreadMode.main);
      final a2 = _sampleAgent(id: 'a2', name: 'Beta', isDefault: false, threadMode: ExternalAgentThreadMode.dedicated);
      final provider = ExternalAgentsProvider(initialAgents: [a1, a2]);

      expect(provider.defaultAgent?.id, 'a1');
      expect(provider.activeAgent?.id, 'a1');
      expect(provider.isBuiltinSelected, isFalse);
      expect(provider.effectiveExternalAgentIdForTurn, 'a1');
      expect(provider.effectiveThreadModeForTurn, 'main');

      provider.selectAgent(kBuiltinExternalAgentSelector);
      expect(provider.activeAgent, isNull);
      expect(provider.isBuiltinSelected, isTrue);
      expect(provider.effectiveExternalAgentIdForTurn, kBuiltinExternalAgentSelector);
      expect(provider.effectiveThreadModeForTurn, isNull);

      provider.selectAgent('a2');
      expect(provider.activeAgent?.id, 'a2');
      expect(provider.effectiveExternalAgentIdForTurn, 'a2');
      expect(provider.effectiveThreadModeForTurn, 'dedicated');
    });

    test('falls back to built-in when no external agent is default', () {
      final a1 = _sampleAgent(id: 'a1', name: 'Alpha', isDefault: false);
      final provider = ExternalAgentsProvider(initialAgents: [a1]);

      expect(provider.defaultAgent, isNull);
      expect(provider.activeAgent, isNull);
      expect(provider.isBuiltinSelected, isTrue);
      expect(provider.effectiveExternalAgentIdForTurn, isNull);
    });

    test('CRUD and /test update agent state and respect local overrides', () async {
      final store = <ExternalAgent>[
        _sampleAgent(id: 'a1', name: 'Alpha', isDefault: true, voiceOverrideId: 'am_puck'),
      ];

      final provider = ExternalAgentsProvider(
        listAgents: ({bool refresh = false}) async => List.of(store),
        createAgent: (payload) async {
          final created = _sampleAgent(
            id: 'a2',
            name: payload.name,
            adapter: payload.adapter,
            endpointUrl: payload.endpointUrl,
            isDefault: payload.isDefault,
            threadMode: payload.threadMode,
          );
          store.add(created);
          return created;
        },
        updateAgent: (id, payload) async {
          final idx = store.indexWhere((a) => a.id == id);
          final updated = store[idx].copyWith(
            isDefault: payload.isDefault ?? store[idx].isDefault,
            threadMode: payload.threadMode ?? store[idx].threadMode,
          );
          store[idx] = updated;
          return updated;
        },
        deleteAgent: (id) async {
          store.removeWhere((a) => a.id == id);
        },
        testAgent: (id) async => const ExternalAgentTestResult(
          agentId: 'a1',
          adapter: ExternalAgentAdapter.remindAgent,
          ok: true,
          statusCode: 200,
          latencyMs: 37,
          probeUrl: 'http://host.docker.internal:8765/agent.json',
          discovered: ExternalAgentDiscoveredMetadata(
            chat: true,
            streaming: true,
            nativeTts: true,
            threads: true,
            approvals: true,
            displayName: 'Alpha Live',
            voiceId: 'af_heart',
            features: ['chat', 'streaming', 'native_tts', 'threads', 'approvals'],
            source: 'manifest',
            reachable: true,
          ),
          features: ['chat', 'streaming', 'native_tts', 'threads', 'approvals'],
        ),
        isSignedIn: () => true,
      );

      await provider.fetchAgents();
      expect(provider.agents.length, 1);

      final result = await provider.testAgent('a1');
      expect(result.ok, isTrue);
      expect(provider.testResultFor('a1')?.latencyMs, 37);
      expect(provider.agents.first.discovered.approvals, isTrue);
      // Local voice override takes precedence over manifest voice_id.
      expect(provider.agents.first.effectiveVoiceId, 'am_puck');

      await provider.createAgent(
        const ExternalAgentCreatePayload(
          name: 'Beta',
          adapter: ExternalAgentAdapter.openai,
          endpointUrl: 'http://host.docker.internal:8642/v1',
          isDefault: true,
          threadMode: ExternalAgentThreadMode.dedicated,
        ),
      );
      expect(provider.agents.length, 2);
      expect(provider.defaultAgent?.id, 'a2');
      expect(provider.agents.firstWhere((a) => a.id == 'a1').isDefault, isFalse);

      await provider.setDefaultAgent(null);
      expect(provider.defaultAgent, isNull);

      provider.selectAgent('a2');
      await provider.deleteAgent('a2');
      expect(provider.agents.length, 1);
      expect(provider.selectedAgentId, isNull);

      provider.clearUserData();
      expect(provider.agents, isEmpty);
      expect(provider.hasLoaded, isFalse);
    });
  });
}
