enum ApprovalKind {
  mcpMutation('mcp_mutation', 'MCP write'),
  externalAgent('external_agent', 'Agent action');

  const ApprovalKind(this.wireValue, this.label);

  final String wireValue;
  final String label;

  static ApprovalKind fromWire(String? raw) {
    return (raw ?? '').trim().toLowerCase() == 'mcp_mutation'
        ? ApprovalKind.mcpMutation
        : ApprovalKind.externalAgent;
  }
}

enum ApprovalStatus {
  pending('pending', 'Pending'),
  approved('approved', 'Approved'),
  denied('denied', 'Denied'),
  expired('expired', 'Expired'),
  failed('failed', 'Failed');

  const ApprovalStatus(this.wireValue, this.label);

  final String wireValue;
  final String label;

  static ApprovalStatus fromWire(String? raw) {
    switch ((raw ?? '').trim().toLowerCase()) {
      case 'approved':
        return ApprovalStatus.approved;
      case 'denied':
        return ApprovalStatus.denied;
      case 'expired':
        return ApprovalStatus.expired;
      case 'failed':
        return ApprovalStatus.failed;
      default:
        return ApprovalStatus.pending;
    }
  }
}

enum ApprovalDecision {
  allowOnce('allow_once', 'Allow once'),
  deny('deny', 'Deny');

  const ApprovalDecision(this.wireValue, this.label);

  final String wireValue;
  final String label;

  static ApprovalDecision? fromWire(String? raw) {
    switch ((raw ?? '').trim().toLowerCase()) {
      case 'allow_once':
        return ApprovalDecision.allowOnce;
      case 'deny':
        return ApprovalDecision.deny;
      default:
        return null;
    }
  }
}

class ApprovalRequest {
  const ApprovalRequest({
    required this.id,
    required this.kind,
    required this.status,
    required this.title,
    required this.summary,
    required this.actionType,
    this.scope,
    this.arguments = const {},
    this.preview,
    this.sourceAgentId,
    this.sourceAgentName,
    this.mcpKeyId,
    this.externalApprovalId,
    this.chatSessionId,
    this.externalThreadId,
    this.createdAt,
    this.expiresAt,
    this.resolvedAt,
    this.decision,
    this.decidedVia,
    this.decisionNote,
    this.executionResult,
    this.executionError,
  });

  final String id;
  final ApprovalKind kind;
  final ApprovalStatus status;
  final String title;
  final String summary;
  final String actionType;
  final String? scope;
  final Map<String, dynamic> arguments;
  final Map<String, dynamic>? preview;
  final String? sourceAgentId;
  final String? sourceAgentName;
  final String? mcpKeyId;
  final String? externalApprovalId;
  final String? chatSessionId;
  final String? externalThreadId;
  final DateTime? createdAt;
  final DateTime? expiresAt;
  final DateTime? resolvedAt;
  final ApprovalDecision? decision;
  final String? decidedVia;
  final String? decisionNote;
  final Map<String, dynamic>? executionResult;
  final String? executionError;

  bool get isPending => status == ApprovalStatus.pending;

  String get displaySourceName {
    final trimmed = sourceAgentName?.trim();
    if (trimmed != null && trimmed.isNotEmpty) return trimmed;
    return kind == ApprovalKind.mcpMutation ? 'MCP client' : 'Agent';
  }

  Duration? remainingAt(DateTime now) {
    final expiry = expiresAt;
    if (expiry == null) return null;
    final diff = expiry.toUtc().difference(now.toUtc());
    return diff.isNegative ? Duration.zero : diff;
  }

  factory ApprovalRequest.fromJson(Map<String, dynamic> json) {
    Map<String, dynamic>? asMap(dynamic value) {
      if (value is Map<String, dynamic>) return value;
      if (value is Map) {
        return value.map((k, v) => MapEntry(k.toString(), v));
      }
      return null;
    }

    DateTime? parseDate(dynamic value) {
      if (value is String && value.trim().isNotEmpty) {
        return DateTime.tryParse(value.trim());
      }
      return null;
    }

    String? cleanStr(dynamic value) {
      if (value is String) {
        final trimmed = value.trim();
        if (trimmed.isNotEmpty) return trimmed;
      }
      return null;
    }

    return ApprovalRequest(
      id: (json['id'] as String? ?? '').trim(),
      kind: ApprovalKind.fromWire(json['kind'] as String?),
      status: ApprovalStatus.fromWire(json['status'] as String?),
      title: (json['title'] as String? ?? '').trim(),
      summary: (json['summary'] as String? ?? '').trim(),
      actionType: (json['action_type'] as String? ?? 'agent_action').trim(),
      scope: cleanStr(json['scope']),
      arguments: asMap(json['arguments']) ?? const {},
      preview: asMap(json['preview']),
      sourceAgentId: cleanStr(json['source_agent_id']),
      sourceAgentName: cleanStr(json['source_agent_name']),
      mcpKeyId: cleanStr(json['mcp_key_id']),
      externalApprovalId: cleanStr(json['external_approval_id']),
      chatSessionId: cleanStr(json['chat_session_id']),
      externalThreadId: cleanStr(json['external_thread_id']),
      createdAt: parseDate(json['created_at']),
      expiresAt: parseDate(json['expires_at']),
      resolvedAt: parseDate(json['resolved_at']),
      decision: ApprovalDecision.fromWire(json['decision'] as String?),
      decidedVia: cleanStr(json['decided_via']),
      decisionNote: cleanStr(json['decision_note']),
      executionResult: asMap(json['execution_result']),
      executionError: cleanStr(json['execution_error']),
    );
  }
}
