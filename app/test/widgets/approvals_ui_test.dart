import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:omi/backend/http/api/approvals.dart';
import 'package:omi/backend/preferences.dart';
import 'package:omi/backend/schema/approval_request.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/l10n/app_localizations.dart';
import 'package:omi/pages/chat/widgets/chat_chrome.dart';
import 'package:omi/providers/app_provider.dart';
import 'package:omi/providers/approvals_provider.dart';
import 'package:omi/providers/external_agents_provider.dart';
import 'package:omi/providers/message_provider.dart';
import 'package:omi/ui/omi_theme.dart';
import 'package:omi/ui/selfhost/approvals_sheet.dart';

ApprovalRequest _samplePending({
  String id = 'appr-1',
  ApprovalKind kind = ApprovalKind.mcpMutation,
  String title = 'Train voiceprint for Alex',
  String summary = 'Assign 4 segments and update voiceprint.',
}) {
  return ApprovalRequest(
    id: id,
    kind: kind,
    status: ApprovalStatus.pending,
    title: title,
    summary: summary,
    actionType: kind == ApprovalKind.mcpMutation ? 'assign_speaker' : 'calendar_invite',
    scope: kind == ApprovalKind.mcpMutation ? 'speakers.train' : null,
    sourceAgentName: kind == ApprovalKind.mcpMutation ? 'triage-agent' : 'Gaia',
    arguments: const {'speaker_id': 1, 'person_name': 'Alex'},
    preview: kind == ApprovalKind.mcpMutation ? const {'matched_segment_count': 4} : null,
    createdAt: DateTime.utc(2026, 12, 29, 10, 0),
    expiresAt: DateTime.utc(2026, 12, 29, 10, 12),
  );
}

ApprovalRequest _sampleHistory() {
  return ApprovalRequest(
    id: 'appr-old',
    kind: ApprovalKind.externalAgent,
    status: ApprovalStatus.approved,
    title: 'Confirm walkthrough',
    summary: 'Send 2:00 PM walkthrough text.',
    actionType: 'send_message',
    sourceAgentName: 'Gaia',
    decision: ApprovalDecision.allowOnce,
    decidedVia: 'watch',
    createdAt: DateTime.utc(2026, 12, 29, 9, 0),
    expiresAt: DateTime.utc(2026, 12, 29, 9, 15),
    resolvedAt: DateTime.utc(2026, 12, 29, 9, 5),
  );
}

Widget _host({
  required Widget child,
  required ApprovalsProvider approvalsProvider,
  ExternalAgentsProvider? agentsProvider,
  AppProvider? appProvider,
  MessageProvider? messageProvider,
}) {
  return MultiProvider(
    providers: [
      ChangeNotifierProvider<ApprovalsProvider>.value(value: approvalsProvider),
      if (agentsProvider != null) ChangeNotifierProvider<ExternalAgentsProvider>.value(value: agentsProvider),
      if (appProvider != null) ChangeNotifierProvider<AppProvider>.value(value: appProvider),
      if (messageProvider != null) ChangeNotifierProvider<MessageProvider>.value(value: messageProvider),
    ],
    child: MaterialApp(
      theme: buildOmiTheme(brightness: Brightness.dark),
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      home: child,
    ),
  );
}

void main() {
  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    await SharedPreferencesUtil.init();
  });

  testWidgets('ChatHeader shows pending approvals pill only when pending > 0 and opens sheet', (tester) async {
    final pending = _samplePending(id: 'appr-1', kind: ApprovalKind.externalAgent, title: 'Send calendar invite');
    final approvalsProvider = ApprovalsProvider(
      isSignedIn: () => true,
      clock: () => DateTime.utc(2026, 12, 29, 10, 2),
      initialPending: [pending],
      initialHistory: [_sampleHistory()],
      listApprovals: ({ApprovalStatus? status, int limit = 50}) async => [pending, _sampleHistory()],
      decideApproval: (id, {required decision, note}) async => ApprovalRequest(
        id: id,
        kind: pending.kind,
        status: ApprovalStatus.approved,
        title: pending.title,
        summary: pending.summary,
        actionType: pending.actionType,
        sourceAgentName: pending.sourceAgentName,
        decision: decision,
        decidedVia: 'phone',
        decisionNote: note,
        resolvedAt: DateTime.utc(2026, 12, 29, 10, 3),
      ),
    );
    final agentsProvider = ExternalAgentsProvider(
      initialAgents: const [
        ExternalAgent(
          id: 'ag-1',
          name: 'Gaia',
          adapter: ExternalAgentAdapter.remindAgent,
          endpointUrl: 'http://host.docker.internal:18798/bots/gaia',
          isDefault: true,
        ),
      ],
    );
    final appProvider = AppProvider();
    final messageProvider = MessageProvider()
      ..updateAppProvider(appProvider)
      ..updateExternalAgentsProvider(agentsProvider);

    await tester.pumpWidget(
      _host(
        approvalsProvider: approvalsProvider,
        agentsProvider: agentsProvider,
        appProvider: appProvider,
        messageProvider: messageProvider,
        child: Scaffold(appBar: ChatHeader(provider: messageProvider)),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('chat_approvals_pill')), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('chat_approvals_pill')));
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('approvals_sheet')), findsOneWidget);
    expect(find.text('Send calendar invite'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('approval_allow_appr-1')));
    await tester.pumpAndSettle();

    expect(find.text('No pending approvals'), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('approvals_close_button')));
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('chat_approvals_pill')), findsNothing);
  });

  testWidgets('ApprovalsSheet inspects details, sends note on deny, switches to History, and handles 409', (
    tester,
  ) async {
    String? sentNote;
    final pending1 = _samplePending(id: 'appr-1');
    final pending2 = _samplePending(id: 'appr-2', kind: ApprovalKind.externalAgent, title: 'Send email');
    final history = _sampleHistory();

    final provider = ApprovalsProvider(
      isSignedIn: () => true,
      clock: () => DateTime.utc(2026, 12, 29, 10, 2),
      initialPending: [pending1, pending2],
      initialHistory: [history],
      listApprovals: ({ApprovalStatus? status, int limit = 50}) async => [pending1, pending2, history],
      decideApproval: (id, {required decision, note}) async {
        if (id == 'appr-2') {
          throw const ApprovalApiException('Approval request is already approved', statusCode: 409);
        }
        sentNote = note;
        return ApprovalRequest(
          id: id,
          kind: pending1.kind,
          status: ApprovalStatus.denied,
          title: pending1.title,
          summary: pending1.summary,
          actionType: pending1.actionType,
          scope: pending1.scope,
          sourceAgentName: pending1.sourceAgentName,
          decision: decision,
          decidedVia: 'phone',
          decisionNote: note,
          resolvedAt: DateTime.utc(2026, 12, 29, 10, 3),
        );
      },
    );

    await tester.pumpWidget(
      _host(
        approvalsProvider: provider,
        child: const Scaffold(body: ApprovalsSheet(pollInterval: null)),
      ),
    );
    await tester.pumpAndSettle();

    // Expand details and verify arguments + dry-run preview render
    await tester.tap(find.byKey(const ValueKey('approval_inspect_appr-1')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('approval_details_appr-1')), findsOneWidget);
    expect(find.text('Dry-run preview'), findsOneWidget);
    expect(find.text('assign_speaker (speakers.train)'), findsOneWidget);

    // Toggle optional note and deny
    await tester.tap(find.byKey(const ValueKey('approval_note_toggle_appr-1')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const ValueKey('approval_note_field_appr-1')), 'Not Alex');
    await tester.tap(find.byKey(const ValueKey('approval_deny_appr-1')));
    await tester.pumpAndSettle();
    expect(sentNote, 'Not Alex');
    expect(find.byKey(const ValueKey('approvals_status_banner')), findsOneWidget);

    // Trigger 409 Watch conflict on second card
    await tester.tap(find.byKey(const ValueKey('approval_allow_appr-2')));
    await tester.pumpAndSettle();
    expect(find.text('Approval request is already approved'), findsOneWidget);

    // Switch to History tab and verify decided item + watch item appear
    await tester.tap(find.byKey(const ValueKey('approvals_tab_history')));
    await tester.pumpAndSettle();
    expect(find.text('Confirm walkthrough'), findsOneWidget);
    expect(find.text('Approved · via watch'), findsOneWidget);
  });

  testWidgets('ApprovalsSheet surfaces offline error banner on initial load failure', (tester) async {
    final provider = ApprovalsProvider(
      isSignedIn: () => true,
      listApprovals: ({ApprovalStatus? status, int limit = 50}) async {
        throw const ApprovalApiException('Could not reach server');
      },
    );

    await tester.pumpWidget(
      _host(
        approvalsProvider: provider,
        child: const Scaffold(body: ApprovalsSheet(pollInterval: null)),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('approvals_status_banner')), findsOneWidget);
    expect(find.text('Could not reach server'), findsOneWidget);
  });
}
