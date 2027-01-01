import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:omi/backend/preferences.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/backend/schema/message.dart';
import 'package:omi/l10n/app_localizations.dart';
import 'package:omi/pages/chat/widgets/chat_chrome.dart';
import 'package:omi/pages/settings/external_agents_page.dart';
import 'package:omi/providers/app_provider.dart';
import 'package:omi/providers/external_agents_provider.dart';
import 'package:omi/providers/message_provider.dart';
import 'package:omi/ui/omi_theme.dart';
import 'package:omi/widgets/home_bottom_bar.dart';

ExternalAgent _agent({
  required String id,
  required String name,
  bool isDefault = false,
  bool hasAuthHeader = false,
  ExternalAgentAdapter adapter = ExternalAgentAdapter.remindAgent,
  ExternalAgentThreadMode threadMode = ExternalAgentThreadMode.main,
}) {
  return ExternalAgent(
    id: id,
    name: name,
    adapter: adapter,
    endpointUrl: 'http://host.docker.internal:8765',
    hasAuthHeader: hasAuthHeader,
    isDefault: isDefault,
    threadMode: threadMode,
    discovered: const ExternalAgentDiscoveredMetadata(
      chat: true,
      streaming: true,
      nativeTts: true,
      threads: true,
      features: ['chat', 'streaming', 'native_tts', 'threads'],
      source: 'manifest',
      reachable: true,
    ),
  );
}

Widget _appHost({
  required Widget child,
  ExternalAgentsProvider? agentsProvider,
  AppProvider? appProvider,
  MessageProvider? messageProvider,
}) {
  final providers = [
    if (agentsProvider != null) ChangeNotifierProvider<ExternalAgentsProvider>.value(value: agentsProvider),
    if (appProvider != null) ChangeNotifierProvider<AppProvider>.value(value: appProvider),
    if (messageProvider != null) ChangeNotifierProvider<MessageProvider>.value(value: messageProvider),
  ];
  final app = MaterialApp(
    theme: buildOmiTheme(brightness: Brightness.dark),
    localizationsDelegates: AppLocalizations.localizationsDelegates,
    supportedLocales: AppLocalizations.supportedLocales,
    home: child,
  );
  if (providers.isEmpty) return app;
  return MultiProvider(providers: providers, child: app);
}

void main() {
  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    await SharedPreferencesUtil.init();
  });

  testWidgets('HomeAskAnythingButton displays active agent pill and falls back when switched to built-in', (
    tester,
  ) async {
    final agentsProvider = ExternalAgentsProvider(
      initialAgents: [_agent(id: 'ag-1', name: 'Atlas', isDefault: true)],
    );

    var tapped = false;
    await tester.pumpWidget(
      _appHost(
        agentsProvider: agentsProvider,
        child: Scaffold(
          body: Center(
            child: SizedBox(
              width: 300,
              child: HomeAskAnythingButton(onTap: () => tapped = true),
            ),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Ask Atlas'), findsOneWidget);
    expect(find.text('AT'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('home_ask_omi_bar')));
    expect(tapped, isTrue);

    agentsProvider.selectAgent(kBuiltinExternalAgentSelector);
    await tester.pumpAndSettle();
    expect(find.text('Ask Atlas'), findsNothing);
  });

  testWidgets('ChatHeader quick switcher jumps between built-in reMIND and registered External Agents', (
    tester,
  ) async {
    final agentsProvider = ExternalAgentsProvider(
      initialAgents: [
        _agent(id: 'ag-1', name: 'Atlas', isDefault: true),
        _agent(id: 'ag-2', name: 'Hermes', adapter: ExternalAgentAdapter.openai),
      ],
    );
    final appProvider = AppProvider();
    final messageProvider = MessageProvider()
      ..updateAppProvider(appProvider)
      ..updateExternalAgentsProvider(agentsProvider);
    messageProvider.legacyMessagesLoader = ({String? appId, bool dropdownSelected = false}) async =>
        const <ServerMessage>[];

    await tester.pumpWidget(
      _appHost(
        agentsProvider: agentsProvider,
        appProvider: appProvider,
        messageProvider: messageProvider,
        child: Scaffold(
          appBar: ChatHeader(provider: messageProvider),
          body: const SizedBox.shrink(),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('chat_agent_switcher')), findsOneWidget);
    expect(find.text('Atlas'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('chat_agent_switcher')));
    await tester.pumpAndSettle();

    expect(find.text('Choose Agent'), findsOneWidget);
    expect(find.byKey(const ValueKey('agent_switcher_builtin')), findsOneWidget);
    expect(find.byKey(const ValueKey('agent_switcher_ag-1')), findsOneWidget);
    expect(find.byKey(const ValueKey('agent_switcher_ag-2')), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('agent_switcher_ag-2')));
    await tester.pumpAndSettle();

    expect(agentsProvider.activeAgent?.id, 'ag-2');
    expect(find.text('Hermes'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('chat_agent_switcher')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('agent_switcher_builtin')));
    await tester.pumpAndSettle();

    expect(agentsProvider.activeAgent, isNull);
    expect(agentsProvider.effectiveExternalAgentIdForTurn, kBuiltinExternalAgentSelector);
    expect(find.text('reMIND'), findsOneWidget);
  });

  testWidgets('Settings -> Agents page supports add, test probe, default toggle, and delete', (tester) async {
    final backing = <ExternalAgent>[];
    var nextId = 1;

    final agentsProvider = ExternalAgentsProvider(
      initialAgents: const [],
      createAgent: (payload) async {
        final created = ExternalAgent(
          id: 'ag-${nextId++}',
          name: payload.name,
          adapter: payload.adapter,
          endpointUrl: payload.endpointUrl,
          hasAuthHeader: (payload.authHeader ?? '').trim().isNotEmpty,
          model: payload.model,
          isDefault: payload.isDefault,
          threadMode: payload.threadMode,
          avatarOverrideUrl: payload.avatarOverrideUrl,
          voiceOverrideId: payload.voiceOverrideId,
        );
        backing.add(created);
        return created;
      },
      updateAgent: (id, payload) async {
        final idx = backing.indexWhere((a) => a.id == id);
        final updated = backing[idx].copyWith(
          name: payload.name ?? backing[idx].name,
          isDefault: payload.isDefault ?? backing[idx].isDefault,
          threadMode: payload.threadMode ?? backing[idx].threadMode,
        );
        backing[idx] = updated;
        return updated;
      },
      deleteAgent: (id) async {
        backing.removeWhere((a) => a.id == id);
      },
      testAgent: (id) async => ExternalAgentTestResult(
        agentId: id,
        adapter: ExternalAgentAdapter.remindAgent,
        ok: true,
        statusCode: 200,
        latencyMs: 28,
        probeUrl: 'http://host.docker.internal:8765/agent.json',
        discovered: const ExternalAgentDiscoveredMetadata(
          chat: true,
          streaming: true,
          nativeTts: true,
          threads: true,
          displayName: 'Lab Agent',
          voiceId: 'af_heart',
          features: ['chat', 'streaming', 'native_tts', 'threads'],
          source: 'manifest',
          reachable: true,
        ),
        features: const ['chat', 'streaming', 'native_tts', 'threads'],
      ),
    );

    await tester.pumpWidget(
      _appHost(
        agentsProvider: agentsProvider,
        child: const ExternalAgentsSettingsPage(),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('No external agents configured'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('external_agents_empty_add')));
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const ValueKey('agent_form_name')), 'Lab Agent');
    await tester.enterText(find.byKey(const ValueKey('agent_form_endpoint')), 'http://host.docker.internal:8765');
    await tester.enterText(find.byKey(const ValueKey('agent_form_auth')), 'Bearer dev-secret');
    await tester.tap(find.byKey(const ValueKey('agent_form_thread_dedicated')));
    await tester.pump();
    await tester.ensureVisible(find.byKey(const ValueKey('agent_form_submit')));
    await tester.tap(find.byKey(const ValueKey('agent_form_submit')));
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('external_agent_card_ag-1')), findsOneWidget);
    expect(find.text('Lab Agent'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('external_agent_test_ag-1')));
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('external_agent_probe_ag-1')), findsOneWidget);
    expect(find.textContaining('Probe OK · 28ms'), findsOneWidget);
    expect(find.text('native_tts'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('external_agent_default_ag-1')));
    await tester.pumpAndSettle();
    expect(agentsProvider.defaultAgent?.id, 'ag-1');

    await tester.tap(find.byKey(const ValueKey('external_agent_edit_ag-1')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('agent_form_clear_auth')), findsOneWidget);
    await tester.enterText(find.byKey(const ValueKey('agent_form_name')), 'Lab Agent v2');
    await tester.ensureVisible(find.byKey(const ValueKey('agent_form_submit')));
    await tester.tap(find.byKey(const ValueKey('agent_form_submit')));
    await tester.pumpAndSettle();
    expect(find.text('Lab Agent v2'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('external_agent_delete_ag-1')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Delete'));
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('external_agent_card_ag-1')), findsNothing);
    expect(find.text('No external agents configured'), findsOneWidget);
  });

  testWidgets('Switching agents reloads history and never bleeds cached built-in messages', (tester) async {
    SharedPreferencesUtil().cachedMessages = [
      ServerMessage(
        'cached-1',
        DateTime(2026, 12, 28, 12, 0),
        'Cached built-in message',
        MessageSender.ai,
        MessageType.text,
        null,
        false,
        const [],
        const [],
        const [],
      ),
    ];

    final agentsProvider = ExternalAgentsProvider(
      initialAgents: [
        _agent(id: 'ag-1', name: 'Atlas', isDefault: true),
        _agent(id: 'ag-2', name: 'Hermes', adapter: ExternalAgentAdapter.openai),
      ],
    );
    final appProvider = AppProvider();
    final messageProvider = MessageProvider()
      ..updateAppProvider(appProvider)
      ..updateExternalAgentsProvider(agentsProvider);

    final loadedTargets = <String?>[];
    messageProvider.legacyMessagesLoader = ({String? appId, bool dropdownSelected = false}) async {
      final target = messageProvider.activeExternalAgentId;
      loadedTargets.add(target);
      if (target == 'ag-1') {
        return [
          ServerMessage(
            'm-atlas',
            DateTime(2026, 12, 28, 12, 5),
            'Atlas reply',
            MessageSender.ai,
            MessageType.text,
            null,
            false,
            const [],
            const [],
            const [],
          ),
        ];
      }
      return const <ServerMessage>[];
    };

    // Initial load for default external agent Atlas
    await messageProvider.refreshMessages();
    expect(loadedTargets, ['ag-1']);
    expect(messageProvider.messages.map((m) => m.text).toList(), ['Atlas reply']);

    // Switch to Hermes (empty history) -> must stay empty and never restore cached built-in messages
    agentsProvider.selectAgent('ag-2');
    messageProvider.onExternalAgentSelected();
    await tester.pump();
    expect(loadedTargets, ['ag-1', 'ag-2']);
    expect(messageProvider.messages, isEmpty);

    // Switch to Built-in Chat -> reloads builtin and may fall back to cached built-in messages
    agentsProvider.selectAgent(kBuiltinExternalAgentSelector);
    messageProvider.onExternalAgentSelected();
    await tester.pump();
    expect(loadedTargets, ['ag-1', 'ag-2', kBuiltinExternalAgentSelector]);
    expect(messageProvider.messages.map((m) => m.text).toList(), ['Cached built-in message']);
  });
}
