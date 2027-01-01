import 'package:flutter_test/flutter_test.dart';

import 'package:omi/backend/http/api/approvals.dart';
import 'package:omi/backend/schema/approval_request.dart';
import 'package:omi/providers/approvals_provider.dart';

ApprovalRequest _approval({
  required String id,
  ApprovalKind kind = ApprovalKind.externalAgent,
  ApprovalStatus status = ApprovalStatus.pending,
  String title = 'Send calendar invite',
  String summary = 'Invite Alex to Q1 Pipeline Review',
  String actionType = 'calendar_invite',
  String? scope,
  String? sourceAgentName = 'Gaia',
  Map<String, dynamic> arguments = const {'attendees': ['alex@example.com']},
  Map<String, dynamic>? preview,
  ApprovalDecision? decision,
  String? decidedVia,
  String? decisionNote,
  String? executionError,
}) {
  return ApprovalRequest(
    id: id,
    kind: kind,
    status: status,
    title: title,
    summary: summary,
    actionType: actionType,
    scope: scope,
    sourceAgentName: sourceAgentName,
    arguments: arguments,
    preview: preview,
    createdAt: DateTime.utc(2026, 12, 29, 10, 0),
    expiresAt: DateTime.utc(2026, 12, 29, 10, 15),
    resolvedAt: status == ApprovalStatus.pending ? null : DateTime.utc(2026, 12, 29, 10, 4),
    decision: decision,
    decidedVia: decidedVia,
    decisionNote: decisionNote,
    executionError: executionError,
  );
}

void main() {
  test('ApprovalRequest.fromJson parses external_agent and mcp_mutation payloads', () {
    final mcp = ApprovalRequest.fromJson({
      'id': 'appr-1',
      'kind': 'mcp_mutation',
      'status': 'pending',
      'title': 'Train voiceprint for Alex',
      'summary': 'Assign 4 segments',
      'action_type': 'assign_speaker',
      'scope': 'speakers.train',
      'source_agent_name': 'triage-agent',
      'arguments': {'speaker_id': 1, 'use_for_speech_training': true},
      'preview': {'matched_segment_count': 4},
      'created_at': '2026-12-29T10:00:00Z',
      'expires_at': '2026-12-29T10:15:00Z',
    });

    expect(mcp.id, 'appr-1');
    expect(mcp.kind, ApprovalKind.mcpMutation);
    expect(mcp.status, ApprovalStatus.pending);
    expect(mcp.scope, 'speakers.train');
    expect(mcp.displaySourceName, 'triage-agent');
    expect(mcp.preview?['matched_segment_count'], 4);
    expect(mcp.remainingAt(DateTime.utc(2026, 12, 29, 10, 5)), const Duration(minutes: 10));
  });

  test('ApprovalsProvider fetchAll splits pending and history and decide moves item cleanly', () async {
    String? recordedNote;
    ApprovalDecision? recordedDecision;

    final provider = ApprovalsProvider(
      isSignedIn: () => true,
      listApprovals: ({ApprovalStatus? status, int limit = 50}) async {
        if (status == ApprovalStatus.pending) {
          return [_approval(id: 'a-1')];
        }
        return [
          _approval(id: 'a-1'),
          _approval(
            id: 'a-old',
            status: ApprovalStatus.approved,
            decision: ApprovalDecision.allowOnce,
            decidedVia: 'watch',
          ),
        ];
      },
      decideApproval: (id, {required decision, note}) async {
        recordedDecision = decision;
        recordedNote = note;
        return _approval(
          id: id,
          status: ApprovalStatus.denied,
          decision: decision,
          decidedVia: 'phone',
          decisionNote: note,
        );
      },
    );

    await provider.fetchAll();
    expect(provider.pendingCount, 1);
    expect(provider.historyApprovals.length, 1);

    final outcome = await provider.decide('a-1', decision: ApprovalDecision.deny, note: 'Wrong time');
    expect(outcome.kind, ApprovalDecisionOutcomeKind.resolved);
    expect(recordedDecision, ApprovalDecision.deny);
    expect(recordedNote, 'Wrong time');
    expect(provider.pendingCount, 0);
    expect(provider.historyApprovals.first.id, 'a-1');
    expect(provider.historyApprovals.first.decidedVia, 'phone');
    expect(provider.historyApprovals.first.decisionNote, 'Wrong time');
  });

  test('ApprovalsProvider handles 409 conflict and 410 expired by dropping pending and resyncing', () async {
    var fetchAllCalls = 0;
    final provider = ApprovalsProvider(
      isSignedIn: () => true,
      initialPending: [_approval(id: 'a-watch'), _approval(id: 'a-exp')],
      listApprovals: ({ApprovalStatus? status, int limit = 50}) async {
        fetchAllCalls += 1;
        return [
          _approval(id: 'a-watch', status: ApprovalStatus.approved, decidedVia: 'watch'),
          _approval(id: 'a-exp', status: ApprovalStatus.expired),
        ];
      },
      decideApproval: (id, {required decision, note}) async {
        if (id == 'a-watch') {
          throw const ApprovalApiException('Approval request is already approved', statusCode: 409);
        }
        throw const ApprovalApiException('Approval request has expired', statusCode: 410);
      },
    );

    final conflict = await provider.decide('a-watch', decision: ApprovalDecision.allowOnce);
    expect(conflict.kind, ApprovalDecisionOutcomeKind.conflict);
    expect(provider.pendingApprovals.any((a) => a.id == 'a-watch'), isFalse);

    final expired = await provider.decide('a-exp', decision: ApprovalDecision.allowOnce);
    expect(expired.kind, ApprovalDecisionOutcomeKind.expired);
    await Future<void>.delayed(Duration.zero);
    expect(fetchAllCalls, greaterThanOrEqualTo(1));
  });

  test('ApprovalsProvider clearUserData wipes pending, history, and error state', () {
    final provider = ApprovalsProvider(
      isSignedIn: () => true,
      initialPending: [_approval(id: 'a-1')],
      initialHistory: [_approval(id: 'a-2', status: ApprovalStatus.approved)],
    );
    expect(provider.pendingCount, 1);
    expect(provider.historyApprovals.length, 1);

    provider.clearUserData();
    expect(provider.pendingCount, 0);
    expect(provider.historyApprovals, isEmpty);
    expect(provider.hasLoadedPending, isFalse);
  });

  test('ApprovalsProvider scheduleEnsureLoaded backs off on offline failure without notify loop', () async {
    var calls = 0;
    var notifications = 0;
    var currentTime = DateTime.utc(2026, 12, 29, 12, 0, 0);

    final provider = ApprovalsProvider(
      isSignedIn: () => true,
      clock: () => currentTime,
      listApprovals: ({ApprovalStatus? status, int limit = 50}) async {
        calls += 1;
        throw const ApprovalApiException('Could not reach server');
      },
    );
    provider.addListener(() => notifications += 1);

    provider.scheduleEnsureLoaded();
    await Future<void>.delayed(Duration.zero);
    expect(calls, 1);
    expect(notifications, 0);

    // Repeated calls during cooldown must NOT fire additional fetches.
    provider.scheduleEnsureLoaded();
    provider.scheduleEnsureLoaded();
    await Future<void>.delayed(Duration.zero);
    expect(calls, 1);

    // After 30s cooldown elapses, auto-load may retry once.
    currentTime = currentTime.add(const Duration(seconds: 31));
    provider.scheduleEnsureLoaded();
    await Future<void>.delayed(Duration.zero);
    expect(calls, 2);
  });
}
