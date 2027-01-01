import 'dart:async';

import 'package:flutter/widgets.dart';
import 'package:provider/provider.dart';

import 'package:omi/backend/http/api/approvals.dart';
import 'package:omi/backend/schema/approval_request.dart';
import 'package:omi/env/env.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/utils/logger.dart';

typedef ApprovalsListLoader = Future<List<ApprovalRequest>> Function({
  ApprovalStatus? status,
  int limit,
});

typedef ApprovalDecisionSubmitter = Future<ApprovalRequest> Function(
  String approvalId, {
  required ApprovalDecision decision,
  String? note,
});

enum ApprovalDecisionOutcomeKind {
  resolved,
  conflict,
  expired,
  error,
}

class ApprovalDecisionOutcome {
  const ApprovalDecisionOutcome({
    required this.kind,
    required this.message,
    this.record,
  });

  final ApprovalDecisionOutcomeKind kind;
  final String message;
  final ApprovalRequest? record;
}

class ApprovalsProvider with ChangeNotifier {
  ApprovalsProvider({
    ApprovalsListLoader? listApprovals,
    ApprovalDecisionSubmitter? decideApproval,
    bool Function()? isSignedIn,
    DateTime Function()? clock,
    List<ApprovalRequest>? initialPending,
    List<ApprovalRequest>? initialHistory,
  })  : _listApprovals = listApprovals ?? ApprovalsApi.listApprovals,
        _decideApproval = decideApproval ?? ApprovalsApi.decideApproval,
        _isSignedIn = isSignedIn ?? (() => AuthService.instance.isSignedIn()),
        _clock = clock ?? DateTime.now,
        _pending = List<ApprovalRequest>.from(initialPending ?? const []),
        _history = List<ApprovalRequest>.from(initialHistory ?? const []),
        _hasLoadedPending = initialPending != null,
        _hasLoadedHistory = initialHistory != null;

  final ApprovalsListLoader _listApprovals;
  final ApprovalDecisionSubmitter _decideApproval;
  final bool Function() _isSignedIn;
  final DateTime Function() _clock;

  List<ApprovalRequest> _pending;
  List<ApprovalRequest> get pendingApprovals => List.unmodifiable(_pending);

  List<ApprovalRequest> _history;
  List<ApprovalRequest> get historyApprovals => List.unmodifiable(_history);

  int get pendingCount => _pending.length;

  bool _isLoadingPending = false;
  bool get isLoadingPending => _isLoadingPending;

  bool _isLoadingHistory = false;
  bool get isLoadingHistory => _isLoadingHistory;

  bool _hasLoadedPending;
  bool get hasLoadedPending => _hasLoadedPending;

  bool _hasLoadedHistory;
  bool get hasLoadedHistory => _hasLoadedHistory;

  String? _error;
  String? get error => _error;

  final Set<String> _submittingIds = {};
  bool isSubmitting(String approvalId) => _submittingIds.contains(approvalId);

  int _sessionGeneration = 0;
  DateTime? _lastPendingFailureAt;
  static const Duration _autoRetryCooldown = Duration(seconds: 30);
  DateTime get now => _clock();

  bool get _canAutoLoad {
    if (!Env.selfhosted && identical(_listApprovals, ApprovalsApi.listApprovals)) {
      return false;
    }
    return _isSignedIn();
  }

  void clearError() {
    if (_error == null) return;
    _error = null;
    notifyListeners();
  }

  void scheduleEnsureLoaded() {
    if (_hasLoadedPending || _isLoadingPending || !_canAutoLoad) return;
    final lastFail = _lastPendingFailureAt;
    if (lastFail != null && _clock().difference(lastFail) < _autoRetryCooldown) {
      return;
    }
    scheduleMicrotask(() {
      if (!_hasLoadedPending && !_isLoadingPending && _canAutoLoad) {
        final recentFail = _lastPendingFailureAt;
        if (recentFail != null && _clock().difference(recentFail) < _autoRetryCooldown) {
          return;
        }
        unawaited(fetchPending(silent: true));
      }
    });
  }

  Future<void> fetchPending({bool silent = false}) async {
    if (_isLoadingPending) return;
    final generation = _sessionGeneration;
    _isLoadingPending = true;
    var shouldNotify = !silent;
    if (!silent) {
      _error = null;
      notifyListeners();
    }

    try {
      final fetched = await _listApprovals(status: ApprovalStatus.pending, limit: 50);
      if (generation != _sessionGeneration) return;
      _pending = fetched.where((item) => item.isPending).toList();
      _hasLoadedPending = true;
      _lastPendingFailureAt = null;
      _error = null;
      shouldNotify = true;
    } catch (e) {
      if (generation != _sessionGeneration) return;
      Logger.warning('Pending approvals failed to load: $e');
      _lastPendingFailureAt = _clock();
      if (!silent) {
        _error = e.toString();
        shouldNotify = true;
      }
    } finally {
      if (generation == _sessionGeneration) {
        _isLoadingPending = false;
        if (shouldNotify) {
          notifyListeners();
        }
      }
    }
  }

  Future<void> fetchAll({bool silent = false}) async {
    if (_isLoadingHistory) return;
    final generation = _sessionGeneration;
    _isLoadingHistory = true;
    var shouldNotify = !silent;
    if (!silent) {
      _error = null;
      notifyListeners();
    }

    try {
      final fetched = await _listApprovals(status: null, limit: 50);
      if (generation != _sessionGeneration) return;
      _pending = fetched.where((item) => item.isPending).toList();
      _history = fetched.where((item) => !item.isPending).toList();
      _hasLoadedPending = true;
      _hasLoadedHistory = true;
      _lastPendingFailureAt = null;
      _error = null;
      shouldNotify = true;
    } catch (e) {
      if (generation != _sessionGeneration) return;
      Logger.warning('Approvals history failed to load: $e');
      _lastPendingFailureAt = _clock();
      if (!silent) {
        _error = e.toString();
        shouldNotify = true;
      }
    } finally {
      if (generation == _sessionGeneration) {
        _isLoadingHistory = false;
        if (shouldNotify) {
          notifyListeners();
        }
      }
    }
  }

  Future<ApprovalDecisionOutcome> decide(
    String approvalId, {
    required ApprovalDecision decision,
    String? note,
  }) async {
    if (_submittingIds.contains(approvalId)) {
      return const ApprovalDecisionOutcome(
        kind: ApprovalDecisionOutcomeKind.error,
        message: 'Decision already in progress',
      );
    }

    final generation = _sessionGeneration;
    _submittingIds.add(approvalId);
    _error = null;
    notifyListeners();

    try {
      final updated = await _decideApproval(approvalId, decision: decision, note: note);
      if (generation != _sessionGeneration) {
        return ApprovalDecisionOutcome(
          kind: ApprovalDecisionOutcomeKind.resolved,
          message: 'Decision recorded',
          record: updated,
        );
      }

      _pending.removeWhere((item) => item.id == approvalId);
      _history.removeWhere((item) => item.id == approvalId);
      _history.insert(0, updated);

      final label = updated.status == ApprovalStatus.failed
          ? 'Approved, but execution failed: ${updated.executionError ?? 'unknown error'}'
          : (decision == ApprovalDecision.allowOnce
              ? 'Allowed once: "${updated.title}"'
              : 'Denied: "${updated.title}"');
      return ApprovalDecisionOutcome(
        kind: updated.status == ApprovalStatus.failed
            ? ApprovalDecisionOutcomeKind.error
            : ApprovalDecisionOutcomeKind.resolved,
        message: label,
        record: updated,
      );
    } on ApprovalApiException catch (e) {
      if (generation != _sessionGeneration) {
        return ApprovalDecisionOutcome(kind: ApprovalDecisionOutcomeKind.error, message: e.message);
      }
      if (e.isConflict) {
        _pending.removeWhere((item) => item.id == approvalId);
        unawaited(fetchAll(silent: true));
        return ApprovalDecisionOutcome(
          kind: ApprovalDecisionOutcomeKind.conflict,
          message: e.message,
        );
      }
      if (e.isExpired) {
        _pending.removeWhere((item) => item.id == approvalId);
        unawaited(fetchAll(silent: true));
        return ApprovalDecisionOutcome(
          kind: ApprovalDecisionOutcomeKind.expired,
          message: e.message,
        );
      }
      return ApprovalDecisionOutcome(
        kind: ApprovalDecisionOutcomeKind.error,
        message: e.message,
      );
    } catch (e) {
      return ApprovalDecisionOutcome(
        kind: ApprovalDecisionOutcomeKind.error,
        message: e.toString(),
      );
    } finally {
      if (generation == _sessionGeneration) {
        _submittingIds.remove(approvalId);
        notifyListeners();
      }
    }
  }

  void clearUserData() {
    _sessionGeneration += 1;
    _lastPendingFailureAt = null;
    _pending = [];
    _history = [];
    _isLoadingPending = false;
    _isLoadingHistory = false;
    _hasLoadedPending = false;
    _hasLoadedHistory = false;
    _error = null;
    _submittingIds.clear();
    notifyListeners();
  }
}

ApprovalsProvider? maybeWatchApprovals(BuildContext context) {
  try {
    return context.watch<ApprovalsProvider>();
  } on ProviderNotFoundException {
    return null;
  }
}

ApprovalsProvider? maybeReadApprovals(BuildContext context) {
  try {
    return context.read<ApprovalsProvider>();
  } on ProviderNotFoundException {
    return null;
  }
}
