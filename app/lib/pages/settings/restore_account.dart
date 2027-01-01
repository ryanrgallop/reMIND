import 'package:flutter/material.dart';

import 'package:omi/backend/http/api/account_deletion.dart';
import 'package:omi/backend/http/api_result.dart';
import 'package:omi/backend/preferences.dart';
import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/env.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/services/connectivity_service.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/l10n_extensions.dart';
import 'package:omi/utils/auth/finish_account_deletion.dart';

class RestoreAccount extends StatefulWidget {
  const RestoreAccount({
    super.key,
    required this.status,
    required this.onRestored,
    required this.onFinished,
    this.restore,
    this.finish,
  });

  final AccountDeletionStatus status;
  final VoidCallback onRestored;
  final VoidCallback onFinished;
  final Future<ApiResult<bool>> Function()? restore;
  final Future<ApiResult<bool>> Function()? finish;

  @override
  State<RestoreAccount> createState() => _RestoreAccountState();
}

class _RestoreAccountState extends State<RestoreAccount> {
  bool _busy = false;
  bool _restoring = true;
  bool _confirmFinish = false;

  Future<void> _act(bool restoring) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _restoring = restoring;
    });
    try {
      final result = restoring
          ? await (widget.restore ?? const AccountDeletionApi().restore)()
          : await (widget.finish ?? const AccountDeletionApi().finishDeleting)();
      if (!mounted) return;
      if (result case ApiSuccess<bool>(data: true)) {
        if (restoring) {
          widget.onRestored();
        } else {
          await clearFinishedDeletion(context);
          if (mounted) widget.onFinished();
        }
      } else {
        OmiFeedback.error(context, restoring ? context.l10n.somethingWentWrong : context.l10n.deleteAccountFailed);
      }
    } catch (_) {
      if (mounted) {
        OmiFeedback.error(context, restoring ? context.l10n.somethingWentWrong : context.l10n.deleteAccountFailed);
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  void _confirmFinishDeleting() {
    final label = context.l10n.deleteFinishNowButton;
    _showFinishConfirmation().catchError((Object error, StackTrace stack) {
      OmiButton.reportOnPressedError(error, stack, label: label);
    });
  }

  Future<void> _showFinishConfirmation() async {
    if (_busy) return;
    final confirmed = await showOmiConfirm(
      context,
      title: context.l10n.deleteFinishNowTitle,
      message: context.l10n.deleteFinishNowWarning,
      confirmLabel: context.l10n.deleteFinishNowButton,
      destructive: true,
    );
    if (confirmed && mounted) await _act(false);
  }

  @override
  Widget build(BuildContext context) {
    final remaining = widget.status.restoreDaysRemainingAt(DateTime.now());
    return Scaffold(
      backgroundColor: OmiColors.surface0,
      body: SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(OmiSpacing.xl),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const SizedBox(height: OmiSpacing.xl),
              Text(context.l10n.deleteRestoreTitle, style: OmiType.title2),
              const SizedBox(height: OmiSpacing.sm),
              Text(context.l10n.deleteRestoreSubtitle, style: OmiType.subhead.copyWith(color: OmiColors.textSecondary)),
              const SizedBox(height: OmiSpacing.lg),
              Expanded(
                child: ListView(
                  children: [
                    OmiSettingsGroup(children: [
                      OmiSettingsRow(title: context.l10n.deleteRestoreKeepData),
                      OmiSettingsRow(title: context.l10n.deleteRestoreBillingNotice),
                    ]),
                    const SizedBox(height: OmiSpacing.md),
                    if (remaining.available) ...[
                      Text(
                        remaining.days == 0
                            ? context.l10n.deleteRestoreLessThanDayRemaining
                            : context.l10n.deleteRestoreDaysRemaining(remaining.days),
                        style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
                      ),
                    ],
                  ],
                ),
              ),
              OmiButton(
                key: const Key('restore_my_account'),
                label: context.l10n.deleteRestoreButton,
                expand: true,
                isLoading: _busy && _restoring,
                onPressed: _busy ? null : () => _act(true),
              ),
              const SizedBox(height: OmiSpacing.xs),
              if (_confirmFinish)
                OmiButton.destructive(
                  key: const Key('finish_deleting_confirm'),
                  isLoading: _busy && !_restoring,
                  label: context.l10n.deleteFinishNowButton,
                  expand: true,
                  onPressed: _busy ? null : _confirmFinishDeleting,
                )
              else
                OmiButton.secondary(
                  key: const Key('finish_deleting'),
                  label: context.l10n.deleteFinishButton,
                  expand: true,
                  onPressed: _busy ? null : () => setState(() => _confirmFinish = true),
                ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Construct product widgets only after status is known. Older endpoints are
/// supported, while network failures remain retryable rather than masquerading as active accounts.
class AccountDeletionGate extends StatefulWidget {
  const AccountDeletionGate({
    super.key,
    required this.check,
    required this.productBuilder,
    required this.onFinished,
    required this.onRestored,
    this.selfhostServerRecovery = false,
    this.apiBaseUrlProvider,
    this.probeServer,
    this.applyServerUrl,
    this.onHostChangedSignOut,
  });
  final Future<ApiResult<AccountDeletionStatus>> Function({bool refresh}) check;
  final WidgetBuilder productBuilder;
  final VoidCallback onFinished;
  final VoidCallback onRestored;
  final bool selfhostServerRecovery;
  final String Function()? apiBaseUrlProvider;
  final Future<SelfhostServerProbe> Function(String url)? probeServer;
  final void Function(String normalizedUrl)? applyServerUrl;
  final Future<void> Function()? onHostChangedSignOut;

  @override
  State<AccountDeletionGate> createState() => _AccountDeletionGateState();
}

class _AccountDeletionGateState extends State<AccountDeletionGate> {
  Future<ApiResult<AccountDeletionStatus>>? _status;
  late final TextEditingController _serverUrlController;
  bool _editingServerUrl = false;
  bool _probingServer = false;
  String? _serverError;

  bool get _isSelfhost => widget.selfhostServerRecovery;

  String get _currentApiBaseUrl => (widget.apiBaseUrlProvider?.call() ?? Env.apiBaseUrl ?? '').trim();

  @override
  void initState() {
    super.initState();
    final initialUrl = _currentApiBaseUrl.replaceFirst(RegExp(r'/+$'), '');
    _serverUrlController = TextEditingController(text: initialUrl);
    if (_isSelfhost && initialUrl.isEmpty) {
      _editingServerUrl = true;
    } else {
      _status = widget.check();
    }
  }

  @override
  void dispose() {
    _serverUrlController.dispose();
    super.dispose();
  }

  static bool _sameOrigin(String a, String b) {
    final uriA = Uri.tryParse(a.trim());
    final uriB = Uri.tryParse(b.trim());
    if (uriA == null || uriB == null || uriA.host.isEmpty || uriB.host.isEmpty) {
      return false;
    }
    return uriA.scheme.toLowerCase() == uriB.scheme.toLowerCase() &&
        uriA.host.toLowerCase() == uriB.host.toLowerCase() &&
        uriA.port == uriB.port;
  }

  void _applyNormalizedServerUrl(String normalized) {
    final customApply = widget.applyServerUrl;
    if (customApply != null) {
      customApply(normalized);
      return;
    }
    SharedPreferencesUtil().customBackendUrl = normalized;
    BackendUrlOverride.restore(normalized);
    ConnectivityService().refreshForBackendChange();
  }

  Future<void> _connectServer() async {
    if (_probingServer) return;
    final trimmed = _serverUrlController.text.trim();
    if (trimmed.isEmpty) {
      setState(() => _serverError = 'Enter your server URL (for example https://omi.example.com).');
      return;
    }
    String normalized;
    try {
      normalized = BackendUrlOverride.parse(trimmed).url;
    } on FormatException catch (e) {
      setState(() => _serverError = e.message);
      return;
    }
    setState(() {
      _probingServer = true;
      _serverError = null;
    });
    final probeFn = widget.probeServer ?? AuthService.instance.probeSelfhostServer;
    final probe = await probeFn(normalized);
    if (!mounted) return;
    if (!probe.healthy) {
      setState(() {
        _probingServer = false;
        _serverError = probe.error ?? 'Could not connect to server.';
      });
      return;
    }
    final previousUrl = _currentApiBaseUrl;
    final switchingHost = previousUrl.isNotEmpty && !_sameOrigin(previousUrl, normalized);
    if (switchingHost) {
      final signOutFn = widget.onHostChangedSignOut ?? AuthService.instance.signOut;
      await signOutFn();
      if (!mounted) return;
    }
    _applyNormalizedServerUrl(normalized);
    setState(() {
      _probingServer = false;
      _serverError = null;
      _editingServerUrl = false;
      _serverUrlController.text = normalized.replaceFirst(RegExp(r'/+$'), '');
    });
    if (!switchingHost) {
      await _retry();
    }
  }

  Future<void> _retry() async {
    if (_isSelfhost && _currentApiBaseUrl.isEmpty) {
      setState(() => _editingServerUrl = true);
      return;
    }
    final next = widget.check(refresh: true);
    setState(() {
      _status = next;
    });
    final result = await next;
    if (!mounted) return;
    // Restart shell initialization too: its first attempt may have stopped
    // behind the unavailable status, before loading any product providers.
    if (result case ApiSuccess<AccountDeletionStatus>(data: final status) when !status.pendingDeletion) {
      widget.onRestored();
    }
  }

  Widget _buildServerSetup(BuildContext context) {
    final canCancel = _currentApiBaseUrl.isNotEmpty;
    return Scaffold(
      key: const Key('deletion_gate_server_setup'),
      backgroundColor: OmiColors.surface0,
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.symmetric(horizontal: OmiSpacing.xl, vertical: OmiSpacing.lg),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    'Connect to your server',
                    style: OmiType.title2,
                    textAlign: TextAlign.center,
                  ),
                  const SizedBox(height: OmiSpacing.sm),
                  Text(
                    'Enter your self-hosted reMIND server URL to continue.',
                    style: OmiType.subhead.copyWith(color: OmiColors.textSecondary),
                    textAlign: TextAlign.center,
                  ),
                  const SizedBox(height: OmiSpacing.lg),
                  TextField(
                    key: const Key('deletion_gate_server_url_field'),
                    controller: _serverUrlController,
                    keyboardType: TextInputType.url,
                    autocorrect: false,
                    enableSuggestions: false,
                    textInputAction: TextInputAction.done,
                    onSubmitted: (_) => _connectServer(),
                    decoration: InputDecoration(
                      labelText: 'Server URL',
                      hintText: 'https://remind.example.com',
                      errorText: _serverError,
                    ),
                  ),
                  const SizedBox(height: OmiSpacing.md),
                  OmiButton(
                    key: const Key('deletion_gate_connect_server'),
                    label: _probingServer ? 'Connecting...' : 'Connect',
                    expand: true,
                    isLoading: _probingServer,
                    onPressed: _probingServer ? null : _connectServer,
                  ),
                  if (canCancel) ...[
                    const SizedBox(height: OmiSpacing.sm),
                    OmiButton.secondary(
                      label: 'Cancel',
                      expand: true,
                      onPressed: _probingServer ? null : () => setState(() => _editingServerUrl = false),
                    ),
                  ],
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    if (_editingServerUrl) {
      return _buildServerSetup(context);
    }
    return FutureBuilder<ApiResult<AccountDeletionStatus>>(
      future: _status,
      builder: (context, snapshot) {
        final result = snapshot.data;
        if (result case ApiSuccess<AccountDeletionStatus>(:final data)) {
          if (!data.pendingDeletion) return widget.productBuilder(context);
          return RestoreAccount(
            status: data,
            onRestored: () {
              _status = widget.check(refresh: true);
              widget.onRestored();
            },
            onFinished: widget.onFinished,
          );
        }
        return Scaffold(
          backgroundColor: OmiColors.surface0,
          body: snapshot.connectionState != ConnectionState.done
              ? const OmiLoadingState()
              : Column(
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    OmiErrorState(
                      key: const Key('deletion_status_retry'),
                      message: context.l10n.somethingWentWrong,
                      onRetry: _retry,
                    ),
                    if (_isSelfhost)
                      Padding(
                        padding: const EdgeInsets.only(top: OmiSpacing.xs),
                        child: OmiButton.secondary(
                          key: const Key('deletion_gate_change_server'),
                          label: 'Change Server',
                          size: OmiButtonSize.compact,
                          onPressed: () {
                            _serverUrlController.text = _currentApiBaseUrl.replaceFirst(RegExp(r'/+$'), '');
                            setState(() {
                              _serverError = null;
                              _editingServerUrl = true;
                            });
                          },
                        ),
                      ),
                  ],
                ),
        );
      },
    );
  }
}
