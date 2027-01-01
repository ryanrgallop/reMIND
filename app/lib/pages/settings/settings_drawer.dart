import 'package:flutter/material.dart';

import 'package:font_awesome_flutter/font_awesome_flutter.dart';
import 'package:provider/provider.dart';

import 'package:omi/backend/preferences.dart';
import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/env.dart';
import 'package:omi/pages/settings/external_agents_page.dart';
import 'package:omi/pages/settings/selfhost_server_page.dart';
import 'package:omi/pages/settings/settings_destinations.dart';
import 'package:omi/pages/settings/settings_groups.dart';
import 'package:omi/providers/usage_provider.dart';
import 'package:omi/pages/settings/widgets/plans/plan_display_name.dart';
import 'package:omi/pages/settings/settings_search_index.dart';
import 'package:omi/providers/approvals_provider.dart';
import 'package:omi/providers/device_provider.dart';
import 'package:omi/providers/external_agents_provider.dart';
import 'package:omi/providers/wear_device_provider.dart';
import 'package:omi/ui/selfhost/approvals_sheet.dart';
import 'package:omi/ui/selfhost/wear_device_sheet.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/l10n_extensions.dart';
import 'package:omi/utils/other/temp.dart';
import 'package:omi/utils/platform/platform_service.dart';

/// The Settings sheet: Account, then eight groups (Device, Recording & Transcription, Voice,
/// Notifications & Display, Integrations, Privacy & Data, Help & About, Developer Settings), plus
/// search over every row in Settings and its pages ([settingsSearchEntries]).
///
/// Every setting is at most one tap below the sheet: a group row opens its group page
/// (settings_groups.dart), whose rows open the same pages the sheet used to open directly.
/// Developer Settings keeps only developer tools.
class SettingsDrawer extends StatefulWidget {
  const SettingsDrawer({super.key});

  @override
  State<SettingsDrawer> createState() => _SettingsDrawerState();

  /// Opens Settings; resolves when the sheet closes (callers compare settings after that).
  static Future<void> show(BuildContext context) {
    // Settings is a grouped list: surface1 rows on the page colour, so the sheet itself is surface0
    // (showOmiSheet paints surface1). Same shell otherwise: framework drag handle, own header with
    // a trailing close X. The surface is read on every rebuild, so switching Light/Dark from a page
    // opened here repaints the sheet too.
    return showOmiSurfaceSheet<void>(
      context: context,
      surface: () => OmiColors.surface0,
      builder: (context) => const FractionallySizedBox(heightFactor: 0.92, child: SettingsDrawer()),
    );
  }
}

class _SettingsDrawerState extends State<SettingsDrawer> {
  bool _isSearching = false;
  String _searchQuery = '';
  final _searchController = TextEditingController();
  final _searchFocusNode = FocusNode();

  @override
  void dispose() {
    _searchController.dispose();
    _searchFocusNode.dispose();
    super.dispose();
  }

  Future<void> _open(SettingsDestination destination) async {
    await openSettingsDestination(context, destination);
    // The Account row shows the name, which may have changed on the page just closed.
    if (mounted) setState(() {});
  }

  void _startSearch() {
    setState(() => _isSearching = true);
    Future.microtask(() => _searchFocusNode.requestFocus());
  }

  void _stopSearch() {
    setState(() {
      _isSearching = false;
      _searchQuery = '';
      _searchController.clear();
    });
    _searchFocusNode.unfocus();
  }

  SettingsSearchScope _searchScope(BuildContext context) => SettingsSearchScope(
        deviceConnected: context.read<DeviceProvider>().isConnected,
        supportLinks: !Env.selfhosted && PlatformService.isIntercomSupported,
        android: PlatformService.isAndroid,
        rememberedDevice: context.read<DeviceProvider>().hasRememberedDevice,
        selfhosted: Env.selfhosted,
      );

  // ---------------------------------------------------------------------------------------------
  // Rows

  /// A top-level row; [key] is the widget key a UI harness taps (`settings_account`,
  /// `settings_group_<group>`).
  Widget _row(
    SettingsDestination destination, {
    required String key,
    required FaIconData icon,
    required String title,
    String? subtitle,
    String? value,
    Widget? tag,
  }) {
    return OmiSettingsRow(
      key: ValueKey(key),
      leading: FaIcon(icon),
      title: title,
      subtitle: subtitle,
      value: value,
      trailing: tag,
      showChevron: true,
      onTap: () => _open(destination),
    );
  }

  /// Show the subscriber's actual tier on the Plan & Usage row.
  String? _planValue(UsageProvider usage) {
    final plan = usage.subscription?.subscription.plan;
    if (plan == null || !plan.isPaid) return null;
    return currentPlanDisplayName(context, usage.subscription);
  }

  /// Free readers who can still start a trial get Pocket's Upgrade row above Plan & Usage.
  bool _showUpgradeRow(UsageProvider usage) {
    final subscription = usage.subscription;
    if (subscription == null || subscription.subscription.plan.isPaid) return false;
    if (subscription.trialEligible != true) return false;
    return usage.showSubscriptionUI;
  }

  Widget _buildSettings(BuildContext context) {
    final l10n = context.l10n;
    final usage = context.watch<UsageProvider>();
    final planValue = _planValue(usage);
    final showUpgrade = _showUpgradeRow(usage);
    final prefs = SharedPreferencesUtil();
    final name = prefs.givenName;
    final email = prefs.email;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        OmiSettingsGroup(
          children: [
            _row(
              SettingsDestination.profile,
              key: 'settings_account',
              icon: FontAwesomeIcons.solidUser,
              title: name.isEmpty ? l10n.account : name,
              subtitle: email.isEmpty ? null : email,
            ),
          ],
        ),
        const SizedBox(height: OmiSpacing.xl),
        if (Env.selfhosted)
          OmiSettingsGroup(
            children: [
              OmiSettingsRow(
                key: const ValueKey('settings_row_selfhost_server'),
                leading: const FaIcon(FontAwesomeIcons.server),
                title: 'Server',
                subtitle: BackendUrlOverride.formatDisplayHost(Env.apiBaseUrl).isEmpty
                    ? 'Not configured'
                    : BackendUrlOverride.formatDisplayHost(Env.apiBaseUrl),
                trailing: (Env.apiBaseUrl ?? '').toLowerCase().startsWith('https://')
                    ? SettingsTag('HTTPS', OmiColors.success)
                    : SettingsTag('HTTP', OmiColors.warning),
                showChevron: true,
                onTap: () async {
                  await routeToPage(context, const SelfhostServerPage());
                  if (mounted) setState(() {});
                },
              ),
              Builder(
                builder: (ctx) {
                  final agentsProvider = maybeWatchExternalAgents(ctx);
                  agentsProvider?.scheduleEnsureLoaded();
                  final defaultAgent = agentsProvider?.defaultAgent;
                  final count = agentsProvider?.agents.length ?? 0;
                  final subtitle = defaultAgent != null
                      ? 'Default: ${defaultAgent.displayName}${count > 1 ? ' · $count configured' : ''}'
                      : (count > 0
                          ? 'Built-in reMIND · $count external ${count == 1 ? 'agent' : 'agents'}'
                          : 'Built-in reMIND chat · Add external agents');
                  return OmiSettingsRow(
                    key: const ValueKey('settings_row_external_agents'),
                    leading: const Icon(Icons.smart_toy_outlined),
                    title: 'Agents',
                    subtitle: subtitle,
                    showChevron: true,
                    onTap: () async {
                      await routeToPage(ctx, const ExternalAgentsSettingsPage());
                      if (mounted) setState(() {});
                    },
                  );
                },
              ),
              Builder(
                builder: (ctx) {
                  final approvalsProvider = maybeWatchApprovals(ctx);
                  approvalsProvider?.scheduleEnsureLoaded();
                  final pendingCount = approvalsProvider?.pendingCount ?? 0;
                  final subtitle = pendingCount > 0
                      ? '$pendingCount ${pendingCount == 1 ? 'action' : 'actions'} waiting for confirmation'
                      : 'Review pending agent actions & history';
                  return OmiSettingsRow(
                    key: const ValueKey('settings_row_approvals'),
                    leading: const Icon(Icons.verified_user_outlined),
                    title: 'Approvals',
                    subtitle: subtitle,
                    trailing: pendingCount > 0 ? SettingsTag('$pendingCount', OmiColors.warning) : null,
                    showChevron: true,
                    onTap: () async {
                      await showApprovalsSheet(ctx);
                      if (mounted) setState(() {});
                    },
                  );
                },
              ),
              Builder(
                builder: (ctx) {
                  final wear = ctx.watch<WearDeviceProvider>();
                  final omiConnected = ctx.select<DeviceProvider, bool>((d) => d.connectedDevice != null);
                  final statusParts = <String>[
                    if (wear.isConnected) wear.isRecording ? 'Watch REC' : 'Watch',
                    if (omiConnected) 'Omi Pendant',
                  ];
                  return OmiSettingsRow(
                    key: const ValueKey('settings_row_recording_devices'),
                    leading: const Icon(Icons.devices_other_rounded),
                    title: 'Recording Devices',
                    subtitle: statusParts.isEmpty
                        ? 'Watch, Omi Pendant, Phone Mic'
                        : '${statusParts.join(' + ')} connected',
                    showChevron: true,
                    onTap: () => showRecordingDevicesSheet(ctx),
                  );
                },
              ),
            ],
          )
        else
          // Plan, referrals and feedback stay one tap from the sheet (David, 2026-09-24).
          OmiSettingsGroup(
            children: [
              if (showUpgrade)
                _row(
                  SettingsDestination.upgrade,
                  key: 'settings_row_upgrade',
                  icon: FontAwesomeIcons.crown,
                  title: l10n.upgrade,
                  subtitle: l10n.settingsUpgradeTrialSubtitle(7),
                ),
              _row(
                SettingsDestination.planAndUsage,
                key: 'settings_row_planAndUsage',
                icon: FontAwesomeIcons.chartLine,
                title: l10n.planAndUsage,
                value: planValue,
              ),
              _row(
                SettingsDestination.referral,
                key: 'settings_row_referral',
                icon: FontAwesomeIcons.gift,
                title: l10n.referralProgram,
                tag: SettingsTag(l10n.newTag, OmiColors.success),
              ),
            ],
          ),
        const SizedBox(height: OmiSpacing.xl),
        OmiSettingsGroup(
          children: [
            _row(
              SettingsDestination.deviceGroup,
              key: 'settings_group_device',
              icon: FontAwesomeIcons.bluetooth,
              title: l10n.device,
            ),
            _row(
              SettingsDestination.recordingGroup,
              key: 'settings_group_recording',
              icon: FontAwesomeIcons.microphone,
              title: l10n.recordingAndTranscription,
            ),
            _row(
              SettingsDestination.voice,
              key: 'settings_group_voice',
              icon: FontAwesomeIcons.volumeHigh,
              title: l10n.assistantVoiceSettingsTitle,
            ),
            _row(
              SettingsDestination.notificationsGroup,
              key: 'settings_group_notifications',
              icon: FontAwesomeIcons.solidBell,
              title: l10n.notificationsAndDisplay,
            ),
            _row(
              SettingsDestination.integrations,
              key: 'settings_group_integrations',
              icon: FontAwesomeIcons.networkWired,
              title: l10n.integrations,
              tag: SettingsTag(l10n.beta, OmiColors.warning),
            ),
            if (!Env.selfhosted)
              _row(
                SettingsDestination.connectAgent,
                key: 'settings_row_connect_agent',
                icon: FontAwesomeIcons.terminal,
                title: l10n.connectAnAgent,
              ),
            _row(
              SettingsDestination.privacyGroup,
              key: 'settings_group_privacy',
              icon: FontAwesomeIcons.shield,
              title: l10n.dataAndPrivacy,
            ),
          ],
        ),
        const SizedBox(height: OmiSpacing.xl),
        // Memories and Goals left the Home tabs (David, 2026-09-29): one tap from the sheet.
        OmiSettingsGroup(
          children: [
            _row(
              SettingsDestination.memories,
              key: 'settings_row_memories',
              icon: FontAwesomeIcons.brain,
              title: l10n.memories,
            ),
            _row(
              SettingsDestination.goals,
              key: 'settings_row_goals',
              icon: FontAwesomeIcons.bullseye,
              title: l10n.goals,
            ),
          ],
        ),
        const SizedBox(height: OmiSpacing.xl),
        OmiSettingsGroup(
          children: [
            _row(
              SettingsDestination.helpGroup,
              key: 'settings_group_help',
              icon: FontAwesomeIcons.circleQuestion,
              title: l10n.helpAndAbout,
            ),
            if (!Env.selfhosted && PlatformService.isIntercomSupported)
              _row(
                SettingsDestination.feedback,
                key: 'settings_row_feedback',
                icon: FontAwesomeIcons.solidEnvelope,
                title: l10n.feedbackBug,
              ),
          ],
        ),
        const SizedBox(height: OmiSpacing.xl),
        OmiSettingsGroup(
          children: [
            _row(
              SettingsDestination.developer,
              key: 'settings_group_developer',
              icon: FontAwesomeIcons.code,
              title: l10n.developerSettings,
            ),
          ],
        ),
        const SizedBox(height: OmiSpacing.xl),
      ],
    );
  }

  Widget _buildSearchResults(BuildContext context) {
    final results = searchSettings(context.l10n, _searchQuery, _searchScope(context));
    if (results.isEmpty) {
      return OmiEmptyState(icon: Icons.search, title: context.l10n.noResultsFound);
    }
    return OmiSettingsGroup(
      children: [
        for (final entry in results)
          OmiSettingsRow(
            title: entry.title(context.l10n),
            isDestructive: entry.destination == SettingsDestination.signOut,
            onTap: () => _open(entry.destination),
          ),
      ],
    );
  }

  // ---------------------------------------------------------------------------------------------
  // Header

  Widget _buildHeader(BuildContext context) {
    final l10n = context.l10n;
    if (_isSearching) {
      // One header height (48 pt) and 20 pt left padding (OmiSpacing.lg) so opening search
      // never shifts the settings rows below it and the field aligns with the cards (#19241).
      return SizedBox(
        key: const ValueKey('search-header'),
        height: 48,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(OmiSpacing.lg, 0, OmiSpacing.xs, 0),
          child: Row(
            children: [
              Expanded(
                child: OmiSearchField(
                  placeholder: l10n.searchSettings,
                  controller: _searchController,
                  focusNode: _searchFocusNode,
                  autofocus: true,
                  onChanged: (value) => setState(() => _searchQuery = value),
                ),
              ),
              OmiButton.tertiary(label: l10n.cancel, size: OmiButtonSize.compact, onPressed: _stopSearch),
            ],
          ),
        ),
      );
    }
    return SizedBox(
      key: const ValueKey('normal-header'),
      height: 48,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: OmiSpacing.xxs),
        child: Row(
          children: [
            OmiIconButton(icon: const Icon(Icons.search), label: l10n.search, onPressed: _startSearch),
            Expanded(
              child: Semantics(
                header: true,
                child: Text(l10n.settings, textAlign: TextAlign.center, style: OmiType.headline),
              ),
            ),
            const OmiCloseButton(),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final motion = OmiMotion.of(context);
    return Column(
      children: [
        AnimatedSwitcher(duration: motion.quick, child: _buildHeader(context)),
        const SizedBox(height: OmiSpacing.xs),
        Expanded(
          child: SingleChildScrollView(
            padding: const EdgeInsets.symmetric(horizontal: OmiSpacing.lg),
            keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
            child:
                _isSearching && _searchQuery.trim().isNotEmpty ? _buildSearchResults(context) : _buildSettings(context),
          ),
        ),
      ],
    );
  }
}
