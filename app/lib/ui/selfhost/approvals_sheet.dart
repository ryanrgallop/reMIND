import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import 'package:omi/backend/schema/approval_request.dart';
import 'package:omi/providers/approvals_provider.dart';
import 'package:omi/ui/ui.dart';

Future<void> showApprovalsSheet(
  BuildContext context, {
  ApprovalsProvider? provider,
  Duration? pollInterval = const Duration(seconds: 12),
}) async {
  final resolvedProvider = provider ?? maybeReadApprovals(context);
  if (resolvedProvider == null) return;

  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    backgroundColor: Colors.transparent,
    builder: (sheetCtx) {
      return ChangeNotifierProvider<ApprovalsProvider>.value(
        value: resolvedProvider,
        child: ApprovalsSheet(pollInterval: pollInterval),
      );
    },
  );
}

enum _ApprovalsTab { pending, history }

enum _BannerTone { success, warning, error }

class ApprovalsSheet extends StatefulWidget {
  const ApprovalsSheet({
    super.key,
    this.pollInterval = const Duration(seconds: 12),
  });

  final Duration? pollInterval;

  @override
  State<ApprovalsSheet> createState() => _ApprovalsSheetState();
}

class _ApprovalsSheetState extends State<ApprovalsSheet> {
  _ApprovalsTab _tab = _ApprovalsTab.pending;
  final Set<String> _expandedIds = {};
  final Set<String> _noteOpenIds = {};
  final Map<String, TextEditingController> _noteControllers = {};

  String? _bannerText;
  _BannerTone _bannerTone = _BannerTone.success;
  Timer? _pollTimer;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final provider = context.read<ApprovalsProvider>();
      unawaited(provider.fetchAll(silent: provider.hasLoadedHistory));
    });
    final interval = widget.pollInterval;
    if (interval != null && interval > Duration.zero) {
      _pollTimer = Timer.periodic(interval, (_) {
        if (!mounted) return;
        unawaited(context.read<ApprovalsProvider>().fetchAll(silent: true));
      });
    }
  }

  @override
  void dispose() {
    _pollTimer?.cancel();
    for (final controller in _noteControllers.values) {
      controller.dispose();
    }
    super.dispose();
  }

  TextEditingController _controllerFor(String id) {
    return _noteControllers.putIfAbsent(id, TextEditingController.new);
  }

  Future<void> _handleDecision(ApprovalRequest item, ApprovalDecision decision) async {
    OmiHaptics.selection();
    final provider = context.read<ApprovalsProvider>();
    final note = _noteControllers[item.id]?.text;
    final outcome = await provider.decide(item.id, decision: decision, note: note);
    if (!mounted) return;

    if (outcome.kind == ApprovalDecisionOutcomeKind.resolved ||
        outcome.kind == ApprovalDecisionOutcomeKind.conflict ||
        outcome.kind == ApprovalDecisionOutcomeKind.expired) {
      _noteOpenIds.remove(item.id);
      _noteControllers.remove(item.id)?.dispose();
    }

    setState(() {
      _bannerText = outcome.message;
      switch (outcome.kind) {
        case ApprovalDecisionOutcomeKind.resolved:
          _bannerTone = decision == ApprovalDecision.allowOnce ? _BannerTone.success : _BannerTone.warning;
        case ApprovalDecisionOutcomeKind.conflict:
        case ApprovalDecisionOutcomeKind.expired:
          _bannerTone = _BannerTone.warning;
        case ApprovalDecisionOutcomeKind.error:
          _bannerTone = _BannerTone.error;
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final provider = context.watch<ApprovalsProvider>();
    final pending = provider.pendingApprovals;
    final history = provider.historyApprovals;
    final items = _tab == _ApprovalsTab.pending ? pending : history;
    final isLoading = _tab == _ApprovalsTab.pending
        ? (provider.isLoadingPending || provider.isLoadingHistory)
        : provider.isLoadingHistory;
    final bottomInset = MediaQuery.viewInsetsOf(context).bottom;

    return Padding(
      padding: EdgeInsets.only(bottom: bottomInset),
      child: ConstrainedBox(
        constraints: BoxConstraints(
          maxHeight: MediaQuery.sizeOf(context).height * 0.86,
        ),
        child: Container(
          key: const ValueKey('approvals_sheet'),
          decoration: BoxDecoration(
            color: OmiColors.surface1,
            borderRadius: const BorderRadius.vertical(top: Radius.circular(26)),
            border: Border(top: BorderSide(color: OmiColors.border)),
          ),
          child: SafeArea(
            top: false,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const SizedBox(height: 10),
                Container(
                  width: 38,
                  height: 4,
                  decoration: BoxDecoration(
                    color: OmiColors.border,
                    borderRadius: OmiRadius.pillAll,
                  ),
                ),
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 12, 8, 8),
                  child: Row(
                    children: [
                      Text('Approvals', style: OmiType.headline),
                      if (pending.isNotEmpty) ...[
                        const SizedBox(width: 8),
                        Container(
                          key: const ValueKey('approvals_sheet_pending_badge'),
                          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                          decoration: BoxDecoration(
                            color: OmiColors.warning.withValues(alpha: 0.16),
                            borderRadius: OmiRadius.pillAll,
                            border: Border.all(color: OmiColors.warning.withValues(alpha: 0.4)),
                          ),
                          child: Text(
                            '${pending.length}',
                            style: OmiType.caption.copyWith(
                              color: OmiColors.warning,
                              fontWeight: FontWeight.w700,
                            ),
                          ),
                        ),
                      ],
                      const Spacer(),
                      IconButton(
                        key: const ValueKey('approvals_refresh_button'),
                        tooltip: 'Refresh',
                        icon: isLoading
                            ? const SizedBox(
                                width: 16,
                                height: 16,
                                child: CircularProgressIndicator(strokeWidth: 2),
                              )
                            : Icon(Icons.refresh_rounded, color: OmiColors.textSecondary, size: 20),
                        onPressed: isLoading ? null : () => provider.fetchAll(),
                      ),
                      IconButton(
                        key: const ValueKey('approvals_close_button'),
                        tooltip: 'Close',
                        icon: Icon(Icons.close_rounded, color: OmiColors.textSecondary, size: 20),
                        onPressed: () => Navigator.of(context).pop(),
                      ),
                    ],
                  ),
                ),
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
                  child: Container(
                    padding: const EdgeInsets.all(4),
                    decoration: BoxDecoration(
                      color: OmiColors.surface0,
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(color: OmiColors.border),
                    ),
                    child: Row(
                      children: [
                        Expanded(
                          child: _TabButton(
                            key: const ValueKey('approvals_tab_pending'),
                            label: 'Pending (${pending.length})',
                            selected: _tab == _ApprovalsTab.pending,
                            onTap: () => setState(() => _tab = _ApprovalsTab.pending),
                          ),
                        ),
                        const SizedBox(width: 4),
                        Expanded(
                          child: _TabButton(
                            key: const ValueKey('approvals_tab_history'),
                            label: 'History (${history.length})',
                            selected: _tab == _ApprovalsTab.history,
                            onTap: () => setState(() => _tab = _ApprovalsTab.history),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
                if (_bannerText != null)
                  Padding(
                    padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
                    child: _StatusBanner(
                      text: _bannerText!,
                      tone: _bannerTone,
                      onDismiss: () => setState(() => _bannerText = null),
                    ),
                  )
                else if (provider.error != null)
                  Padding(
                    padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
                    child: _StatusBanner(
                      text: provider.error!,
                      tone: _BannerTone.error,
                      onDismiss: provider.clearError,
                    ),
                  ),
                Flexible(
                  child: items.isEmpty
                      ? _EmptyState(isPendingTab: _tab == _ApprovalsTab.pending, isLoading: isLoading)
                      : ListView.separated(
                          shrinkWrap: true,
                          padding: const EdgeInsets.fromLTRB(16, 0, 16, 20),
                          itemCount: items.length,
                          separatorBuilder: (_, __) => const SizedBox(height: 12),
                          itemBuilder: (ctx, index) {
                            final item = items[index];
                            return _ApprovalCard(
                              item: item,
                              now: provider.now,
                              isExpanded: _expandedIds.contains(item.id),
                              isNoteOpen: _noteOpenIds.contains(item.id),
                              isSubmitting: provider.isSubmitting(item.id),
                              noteController: _noteOpenIds.contains(item.id) ? _controllerFor(item.id) : null,
                              onToggleDetails: () {
                                setState(() {
                                  if (!_expandedIds.remove(item.id)) {
                                    _expandedIds.add(item.id);
                                  }
                                });
                              },
                              onToggleNote: () {
                                setState(() {
                                  if (_noteOpenIds.remove(item.id)) {
                                    _noteControllers.remove(item.id)?.dispose();
                                  } else {
                                    _noteOpenIds.add(item.id);
                                    _controllerFor(item.id);
                                  }
                                });
                              },
                              onAllowOnce: () => _handleDecision(item, ApprovalDecision.allowOnce),
                              onDeny: () => _handleDecision(item, ApprovalDecision.deny),
                            );
                          },
                        ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _TabButton extends StatelessWidget {
  const _TabButton({
    super.key,
    required this.label,
    required this.selected,
    required this.onTap,
  });

  final String label;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(vertical: 8),
        decoration: BoxDecoration(
          color: selected ? OmiColors.surface2 : Colors.transparent,
          borderRadius: BorderRadius.circular(9),
        ),
        alignment: Alignment.center,
        child: Text(
          label,
          style: OmiType.footnote.copyWith(
            color: selected ? OmiColors.textPrimary : OmiColors.textSecondary,
            fontWeight: FontWeight.w600,
          ),
        ),
      ),
    );
  }
}

class _StatusBanner extends StatelessWidget {
  const _StatusBanner({
    required this.text,
    required this.tone,
    required this.onDismiss,
  });

  final String text;
  final _BannerTone tone;
  final VoidCallback onDismiss;

  @override
  Widget build(BuildContext context) {
    final color = switch (tone) {
      _BannerTone.success => OmiColors.success,
      _BannerTone.warning => OmiColors.warning,
      _BannerTone.error => OmiColors.danger,
    };

    return Container(
      key: const ValueKey('approvals_status_banner'),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: color.withValues(alpha: 0.36)),
      ),
      child: Row(
        children: [
          Expanded(
            child: Text(
              text,
              style: OmiType.footnote.copyWith(color: color, fontWeight: FontWeight.w500),
            ),
          ),
          const SizedBox(width: 8),
          GestureDetector(
            onTap: onDismiss,
            child: Text(
              'Dismiss',
              style: OmiType.caption.copyWith(color: OmiColors.textPrimary, fontWeight: FontWeight.w600),
            ),
          ),
        ],
      ),
    );
  }
}

class _EmptyState extends StatelessWidget {
  const _EmptyState({required this.isPendingTab, required this.isLoading});

  final bool isPendingTab;
  final bool isLoading;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 40),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(
            isPendingTab ? Icons.verified_user_outlined : Icons.history_rounded,
            color: OmiColors.textTertiary,
            size: 28,
          ),
          const SizedBox(height: 10),
          Text(
            isLoading
                ? 'Loading approvals...'
                : (isPendingTab ? 'No pending approvals' : 'No approval history yet'),
            style: OmiType.subhead.copyWith(fontWeight: FontWeight.w600),
            textAlign: TextAlign.center,
          ),
          const SizedBox(height: 4),
          Text(
            isPendingTab
                ? 'Agent actions and gated MCP writes will appear here.'
                : 'Resolved decisions from phone and watch will appear here.',
            style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
            textAlign: TextAlign.center,
          ),
        ],
      ),
    );
  }
}

class _ApprovalCard extends StatelessWidget {
  const _ApprovalCard({
    required this.item,
    required this.now,
    required this.isExpanded,
    required this.isNoteOpen,
    required this.isSubmitting,
    required this.noteController,
    required this.onToggleDetails,
    required this.onToggleNote,
    required this.onAllowOnce,
    required this.onDeny,
  });

  final ApprovalRequest item;
  final DateTime now;
  final bool isExpanded;
  final bool isNoteOpen;
  final bool isSubmitting;
  final TextEditingController? noteController;
  final VoidCallback onToggleDetails;
  final VoidCallback onToggleNote;
  final VoidCallback onAllowOnce;
  final VoidCallback onDeny;

  @override
  Widget build(BuildContext context) {
    final remaining = item.remainingAt(now);
    final isUrgent = remaining != null && remaining.inMinutes <= 5;
    final kindColor = item.kind == ApprovalKind.mcpMutation ? OmiColors.cyber : OmiColors.textSecondary;

    return Container(
      key: ValueKey('approval_card_${item.id}'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: OmiColors.surface2,
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: OmiColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Flexible(
                child: Text(
                  item.displaySourceName,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: OmiType.footnote.copyWith(fontWeight: FontWeight.w700),
                ),
              ),
              const SizedBox(width: 6),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                decoration: BoxDecoration(
                  color: kindColor.withValues(alpha: 0.12),
                  borderRadius: BorderRadius.circular(6),
                  border: Border.all(color: kindColor.withValues(alpha: 0.3)),
                ),
                child: Text(
                  item.kind.label,
                  style: OmiType.caption.copyWith(color: kindColor, fontWeight: FontWeight.w600),
                ),
              ),
              const Spacer(),
              if (item.isPending)
                Text(
                  _formatRemaining(remaining),
                  style: OmiType.mono.copyWith(
                    color: isUrgent ? OmiColors.warning : OmiColors.textSecondary,
                    fontWeight: isUrgent ? FontWeight.w700 : FontWeight.w500,
                  ),
                )
              else
                _ResolvedStatusPill(item: item),
            ],
          ),
          const SizedBox(height: 8),
          Text(
            item.title,
            style: OmiType.subhead.copyWith(fontWeight: FontWeight.w600),
          ),
          if (item.summary.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(
              item.summary,
              style: OmiType.footnote.copyWith(color: OmiColors.textSecondary, height: 1.35),
            ),
          ],
          if (!item.isPending && item.decisionNote != null) ...[
            const SizedBox(height: 8),
            Text(
              'Note: "${item.decisionNote}"',
              style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
            ),
          ],
          if (!item.isPending && item.executionError != null) ...[
            const SizedBox(height: 6),
            Text(
              'Execution error: ${item.executionError}',
              style: OmiType.footnote.copyWith(color: OmiColors.danger),
            ),
          ],
          const SizedBox(height: 10),
          Divider(height: 1, color: OmiColors.border),
          const SizedBox(height: 8),
          Row(
            children: [
              GestureDetector(
                key: ValueKey('approval_inspect_${item.id}'),
                onTap: onToggleDetails,
                child: Text(
                  isExpanded ? 'Hide details' : 'Inspect details',
                  style: OmiType.footnote.copyWith(
                    color: OmiColors.cyber,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
              const Spacer(),
              if (item.isPending)
                GestureDetector(
                  key: ValueKey('approval_note_toggle_${item.id}'),
                  onTap: isSubmitting ? null : onToggleNote,
                  child: Text(
                    isNoteOpen ? 'Hide note' : '+ Add note',
                    style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
                  ),
                )
              else if (item.resolvedAt != null)
                Text(
                  _formatRelativePast(item.resolvedAt!, now),
                  style: OmiType.caption.copyWith(color: OmiColors.textTertiary),
                ),
            ],
          ),
          if (isExpanded) ...[
            const SizedBox(height: 10),
            _DetailsBox(item: item),
          ],
          if (item.isPending && isNoteOpen && noteController != null) ...[
            const SizedBox(height: 10),
            TextField(
              key: ValueKey('approval_note_field_${item.id}'),
              controller: noteController,
              maxLength: 240,
              style: OmiType.footnote,
              decoration: InputDecoration(
                isDense: true,
                counterText: '',
                hintText: 'Optional note (e.g. wrong time)...',
                hintStyle: OmiType.footnote.copyWith(color: OmiColors.textTertiary),
                filled: true,
                fillColor: OmiColors.surface0,
                contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                border: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(12),
                  borderSide: BorderSide(color: OmiColors.border),
                ),
                enabledBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(12),
                  borderSide: BorderSide(color: OmiColors.border),
                ),
                focusedBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(12),
                  borderSide: BorderSide(color: OmiColors.cyber),
                ),
              ),
            ),
          ],
          if (item.isPending) ...[
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton(
                    key: ValueKey('approval_deny_${item.id}'),
                    onPressed: isSubmitting ? null : onDeny,
                    style: OutlinedButton.styleFrom(
                      foregroundColor: OmiColors.danger,
                      backgroundColor: OmiColors.danger.withValues(alpha: 0.10),
                      side: BorderSide(color: OmiColors.danger.withValues(alpha: 0.36)),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                      padding: const EdgeInsets.symmetric(vertical: 11),
                    ),
                    child: const Text('Deny'),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: ElevatedButton(
                    key: ValueKey('approval_allow_${item.id}'),
                    onPressed: isSubmitting ? null : onAllowOnce,
                    style: ElevatedButton.styleFrom(
                      backgroundColor: OmiColors.cyber,
                      foregroundColor: OmiColors.surface0,
                      elevation: 0,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                      padding: const EdgeInsets.symmetric(vertical: 11),
                    ),
                    child: isSubmitting
                        ? SizedBox(
                            width: 16,
                            height: 16,
                            child: CircularProgressIndicator(
                              strokeWidth: 2,
                              color: OmiColors.surface0,
                            ),
                          )
                        : const Text('Allow once', style: TextStyle(fontWeight: FontWeight.w700)),
                  ),
                ),
              ],
            ),
          ],
        ],
      ),
    );
  }
}

class _ResolvedStatusPill extends StatelessWidget {
  const _ResolvedStatusPill({required this.item});

  final ApprovalRequest item;

  @override
  Widget build(BuildContext context) {
    final color = switch (item.status) {
      ApprovalStatus.approved => OmiColors.success,
      ApprovalStatus.denied || ApprovalStatus.failed => OmiColors.danger,
      ApprovalStatus.expired || ApprovalStatus.pending => OmiColors.warning,
    };
    final via = item.decidedVia != null ? ' · via ${item.decidedVia}' : '';
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.14),
        borderRadius: OmiRadius.pillAll,
        border: Border.all(color: color.withValues(alpha: 0.34)),
      ),
      child: Text(
        '${item.status.label}$via',
        style: OmiType.caption.copyWith(color: color, fontWeight: FontWeight.w600),
      ),
    );
  }
}

class _DetailsBox extends StatelessWidget {
  const _DetailsBox({required this.item});

  final ApprovalRequest item;

  @override
  Widget build(BuildContext context) {
    final actionLine = item.scope != null ? '${item.actionType} (${item.scope})' : item.actionType;
    return Container(
      key: ValueKey('approval_details_${item.id}'),
      width: double.infinity,
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: OmiColors.surface0,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: OmiColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          _DetailRow(label: 'Action', value: actionLine),
          if (item.arguments.isNotEmpty) ...[
            const SizedBox(height: 8),
            Text('Arguments', style: OmiType.caption.copyWith(color: OmiColors.textTertiary)),
            const SizedBox(height: 4),
            ...item.arguments.entries.map(
              (entry) => _DetailRow(label: entry.key, value: _formatValue(entry.value)),
            ),
          ],
          if (item.preview != null && item.preview!.isNotEmpty) ...[
            const SizedBox(height: 8),
            Divider(height: 1, color: OmiColors.border),
            const SizedBox(height: 8),
            Text('Dry-run preview', style: OmiType.caption.copyWith(color: OmiColors.cyber)),
            const SizedBox(height: 4),
            ...item.preview!.entries.map(
              (entry) => _DetailRow(label: entry.key, value: _formatValue(entry.value)),
            ),
          ],
        ],
      ),
    );
  }

  static String _formatValue(dynamic value) {
    if (value == null) return 'null';
    if (value is String || value is num || value is bool) return value.toString();
    try {
      return jsonEncode(value);
    } catch (_) {
      return value.toString();
    }
  }
}

class _DetailRow extends StatelessWidget {
  const _DetailRow({required this.label, required this.value});

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(label, style: OmiType.caption.copyWith(color: OmiColors.textSecondary)),
          const SizedBox(width: 12),
          Expanded(
            child: Text(
              value,
              textAlign: TextAlign.right,
              style: OmiType.mono.copyWith(fontSize: 11),
            ),
          ),
        ],
      ),
    );
  }
}

String _formatRemaining(Duration? remaining) {
  if (remaining == null) return '';
  if (remaining.inSeconds <= 0) return 'Expired';
  if (remaining.inMinutes < 1) return '${remaining.inSeconds}s left';
  return '${remaining.inMinutes}m left';
}

String _formatRelativePast(DateTime timestamp, DateTime now) {
  final diff = now.toUtc().difference(timestamp.toUtc());
  if (diff.inSeconds < 60) return 'Just now';
  if (diff.inMinutes < 60) return '${diff.inMinutes}m ago';
  if (diff.inHours < 24) return '${diff.inHours}h ago';
  return '${diff.inDays}d ago';
}
