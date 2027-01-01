import 'package:flutter/material.dart';

import 'package:font_awesome_flutter/font_awesome_flutter.dart';

import 'package:omi/backend/preferences.dart';
import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/env.dart';
import 'package:omi/pages/settings/change_name_widget.dart';
import 'package:omi/pages/settings/selfhost_server_page.dart';
import 'package:omi/pages/settings/settings_destinations.dart';
import 'package:omi/pages/settings/settings_groups.dart';
import 'package:omi/pages/settings/settings_search_index.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/l10n_extensions.dart';
import 'package:omi/utils/other/temp.dart';
import 'package:omi/utils/platform/platform_manager.dart';

/// Account: who you are (name, email), your plan and referrals, your user id, and at the bottom
/// Sign Out and Delete Account. The Settings sheet's first row opens it.
///
/// The recording, voice and memory rows that used to live here are on the Settings group pages
/// (settings_groups.dart).
class ProfilePage extends StatefulWidget {
  const ProfilePage({super.key});

  @override
  State<ProfilePage> createState() => _ProfilePageState();
}

class _ProfilePageState extends State<ProfilePage> {
  final _prefs = SharedPreferencesUtil();

  Future<void> _open(SettingsDestination destination) async {
    await openSettingsDestination(context, destination);
    if (mounted) setState(() {});
  }

  Future<void> _editName() async {
    PlatformManager.instance.analytics.pageOpened('Profile Change Name');
    await showDialog(context: context, builder: (_) => const ChangeNameWidget());
    if (mounted) setState(() {});
  }

  Future<void> _changePassword() async {
    final updated = await showDialog<bool>(context: context, builder: (_) => const _SelfhostChangePasswordDialog());
    if (updated == true && mounted) {
      OmiFeedback.confirm(context, 'Password updated');
    }
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final uid = _prefs.uid;
    final truncatedUid = uid.length > 6 ? '${uid.substring(0, 3)}•••••${uid.substring(uid.length - 3)}' : uid;

    return Scaffold(
      key: const ValueKey('settings_page_account'),
      appBar: AppBar(leading: const OmiBackButton(), title: Text(l10n.account)),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(OmiSpacing.lg, OmiSpacing.lg, OmiSpacing.lg, OmiSpacing.xxl),
        children: [
          OmiSettingsGroup(
            children: [
              OmiSettingsRow(
                key: const ValueKey('settings_row_name'),
                leading: const FaIcon(FontAwesomeIcons.solidUser),
                title: l10n.name,
                value: _prefs.givenName.isEmpty ? l10n.notSet : _prefs.givenName,
                onTap: _editName,
              ),
              OmiSettingsRow(
                key: const ValueKey('settings_row_email'),
                leading: const FaIcon(FontAwesomeIcons.solidEnvelope),
                title: l10n.email,
                value: _prefs.email.isEmpty ? l10n.notSet : _prefs.email,
              ),
              OmiSettingsRow(
                key: const ValueKey('settings_row_userId'),
                leading: const FaIcon(FontAwesomeIcons.solidClipboard),
                title: l10n.userId,
                value: truncatedUid,
                showChevron: false,
                onTap: () => OmiClipboard.copy(context, uid, what: l10n.userId),
              ),
            ],
          ),
          if (Env.selfhostedAuth) ...[
            const SizedBox(height: OmiSpacing.xl),
            OmiSettingsGroup(
              header: 'Self-Hosted Account',
              children: [
                OmiSettingsRow(
                  key: const ValueKey('settings_row_account_server'),
                  leading: const FaIcon(FontAwesomeIcons.server),
                  title: 'Server',
                  value: BackendUrlOverride.formatDisplayHost(Env.apiBaseUrl).isEmpty
                      ? 'Not configured'
                      : BackendUrlOverride.formatDisplayHost(Env.apiBaseUrl),
                  showChevron: true,
                  onTap: () => routeToPage(context, const SelfhostServerPage()),
                ),
                OmiSettingsRow(
                  key: const ValueKey('settings_row_change_password'),
                  leading: const FaIcon(FontAwesomeIcons.key),
                  title: 'Change Password',
                  showChevron: true,
                  onTap: _changePassword,
                ),
              ],
            ),
          ],
          const SizedBox(height: OmiSpacing.xl),
          OmiSettingsGroup(
            children: [
              OmiSettingsRow(
                key: settingsRowKey(SettingsDestination.signOut),
                leading: const FaIcon(FontAwesomeIcons.rightFromBracket),
                title: l10n.signOut,
                isDestructive: true,
                showChevron: false,
                onTap: () => _open(SettingsDestination.signOut),
              ),
              OmiSettingsRow(
                key: settingsRowKey(SettingsDestination.deleteAccount),
                leading: const FaIcon(FontAwesomeIcons.triangleExclamation),
                title: l10n.deleteAccountTitle,
                isDestructive: true,
                showChevron: true,
                onTap: () => _open(SettingsDestination.deleteAccount),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

class _SelfhostChangePasswordDialog extends StatefulWidget {
  const _SelfhostChangePasswordDialog();

  @override
  State<_SelfhostChangePasswordDialog> createState() => _SelfhostChangePasswordDialogState();
}

class _SelfhostChangePasswordDialogState extends State<_SelfhostChangePasswordDialog> {
  final _currentController = TextEditingController();
  final _newController = TextEditingController();
  final _confirmController = TextEditingController();
  bool _saving = false;
  bool _obscure = true;
  String? _error;

  @override
  void dispose() {
    _currentController.dispose();
    _newController.dispose();
    _confirmController.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    final current = _currentController.text;
    final next = _newController.text;
    final confirm = _confirmController.text;
    if (current.isEmpty) {
      setState(() => _error = 'Enter your current password.');
      return;
    }
    if (next.length < 8) {
      setState(() => _error = 'New password must be at least 8 characters.');
      return;
    }
    if (next != confirm) {
      setState(() => _error = 'New passwords do not match.');
      return;
    }
    if (next == current) {
      setState(() => _error = 'New password must be different from your current password.');
      return;
    }
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      await AuthService.instance.changeSelfhostPassword(
        currentPassword: current,
        newPassword: next,
      );
      if (mounted) Navigator.of(context).pop(true);
    } catch (e) {
      if (mounted) {
        setState(() {
          _saving = false;
          _error = e.toString();
        });
      }
    }
  }

  InputDecoration _decoration(String hint) => InputDecoration(
        hintText: hint,
        hintStyle: OmiType.body.copyWith(color: OmiColors.textTertiary),
        filled: true,
        fillColor: OmiColors.surface2,
        isDense: true,
        contentPadding: const EdgeInsets.symmetric(horizontal: OmiSpacing.sm, vertical: OmiSpacing.sm),
        border: const OutlineInputBorder(borderRadius: OmiRadius.smAll, borderSide: BorderSide.none),
        enabledBorder: const OutlineInputBorder(borderRadius: OmiRadius.smAll, borderSide: BorderSide.none),
        focusedBorder: OutlineInputBorder(
          borderRadius: OmiRadius.smAll,
          borderSide: BorderSide(color: OmiColors.textTertiary),
        ),
      );

  @override
  Widget build(BuildContext context) {
    return OmiAlertDialog(
      title: 'Change Password',
      message: 'Updates your password on this self-hosted server and signs out other sessions.',
      content: Material(
        type: MaterialType.transparency,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            TextField(
              controller: _currentController,
              obscureText: _obscure,
              enabled: !_saving,
              textInputAction: TextInputAction.next,
              style: OmiType.body,
              decoration: _decoration('Current password'),
            ),
            const SizedBox(height: OmiSpacing.xs),
            TextField(
              controller: _newController,
              obscureText: _obscure,
              enabled: !_saving,
              textInputAction: TextInputAction.next,
              style: OmiType.body,
              decoration: _decoration('New password (8+ characters)'),
            ),
            const SizedBox(height: OmiSpacing.xs),
            TextField(
              controller: _confirmController,
              obscureText: _obscure,
              enabled: !_saving,
              textInputAction: TextInputAction.done,
              onSubmitted: (_) {
                if (!_saving) _submit();
              },
              style: OmiType.body,
              decoration: _decoration('Confirm new password'),
            ),
            const SizedBox(height: OmiSpacing.xs),
            Align(
              alignment: Alignment.centerRight,
              child: TextButton(
                onPressed: _saving ? null : () => setState(() => _obscure = !_obscure),
                child: Text(_obscure ? 'Show passwords' : 'Hide passwords'),
              ),
            ),
            if (_error != null) ...[
              const SizedBox(height: OmiSpacing.xxs),
              Text(
                _error!,
                style: OmiType.footnote.copyWith(color: OmiColors.danger),
                textAlign: TextAlign.center,
              ),
            ],
          ],
        ),
      ),
      actions: [
        OmiDialogAction(label: context.l10n.cancel, onPressed: _saving ? null : () => Navigator.of(context).pop(false)),
        OmiDialogAction(
          label: _saving ? 'Saving...' : context.l10n.save,
          isDefault: true,
          onPressed: _saving ? null : _submit,
        ),
      ],
    );
  }
}
