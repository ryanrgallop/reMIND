import 'package:flutter/material.dart';
import 'package:font_awesome_flutter/font_awesome_flutter.dart';

import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/env.dart';
import 'package:omi/pages/settings/sign_out.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/ui/selfhost/remind_brand.dart';
import 'package:omi/ui/ui.dart';

class SelfhostServerPage extends StatefulWidget {
  const SelfhostServerPage({super.key});

  @override
  State<SelfhostServerPage> createState() => _SelfhostServerPageState();
}

class _SelfhostServerPageState extends State<SelfhostServerPage> {
  bool _testing = false;
  SelfhostServerProbe? _probe;

  @override
  void initState() {
    super.initState();
    _runProbe();
  }

  Future<void> _runProbe() async {
    final url = (Env.apiBaseUrl ?? '').trim();
    if (url.isEmpty) return;
    setState(() => _testing = true);
    final result = await AuthService.instance.probeSelfhostServer(url);
    if (!mounted) return;
    setState(() {
      _testing = false;
      _probe = result;
    });
  }

  String _registrationSummary(SelfhostAuthMode mode) {
    if (mode.canRegister) return 'OPEN';
    if (mode.singleUser) return 'SINGLE USER';
    return 'CLOSED';
  }

  @override
  Widget build(BuildContext context) {
    final rawUrl = (Env.apiBaseUrl ?? '').trim().replaceFirst(RegExp(r'/+$'), '');
    final isHttps = rawUrl.toLowerCase().startsWith('https://');
    final probe = _probe;

    final String statusTitle;
    final Color statusColor;
    if (_testing) {
      statusTitle = 'PROBING...';
      statusColor = OmiColors.gold;
    } else if (probe == null) {
      statusTitle = rawUrl.isEmpty ? 'NOT SET' : 'UNKNOWN';
      statusColor = OmiColors.textTertiary;
    } else if (probe.healthy) {
      statusTitle = 'OK · ${probe.latencyMs}ms';
      statusColor = OmiColors.cyber;
    } else {
      statusTitle = 'UNREACHABLE';
      statusColor = OmiColors.danger;
    }

    return Scaffold(
      key: const ValueKey('settings_page_selfhost_server'),
      appBar: AppBar(leading: const OmiBackButton(), title: const Text('Server')),
      body: Stack(
        children: [
          const Positioned(top: 0, left: 0, right: 0, height: 150, child: RemindTopSheen()),
          ListView(
            padding: const EdgeInsets.fromLTRB(OmiSpacing.lg, OmiSpacing.lg, OmiSpacing.lg, OmiSpacing.xxl),
            children: [
              RemindGradientFrame(
                borderRadius: OmiRadius.lg,
                strokeWidth: 1.2,
                child: Container(
                  color: OmiColors.surface1,
                  padding: const EdgeInsets.all(OmiSpacing.md),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Row(
                        children: [
                          Expanded(
                            child: GestureDetector(
                              onTap: rawUrl.isEmpty
                                  ? null
                                  : () => OmiClipboard.copy(context, rawUrl, what: 'Server URL'),
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text('CONNECTED NODE', style: OmiType.monoCaption),
                                  const SizedBox(height: 4),
                                  Text(
                                    rawUrl.isEmpty ? 'Not configured' : rawUrl,
                                    style: OmiType.mono.copyWith(fontSize: 13),
                                  ),
                                ],
                              ),
                            ),
                          ),
                          const SizedBox(width: OmiSpacing.xs),
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                            decoration: BoxDecoration(
                              color: OmiColors.surface2,
                              borderRadius: OmiRadius.pillAll,
                              border: Border.all(
                                color: (isHttps ? OmiColors.cyber : OmiColors.warning).withValues(alpha: 0.45),
                              ),
                            ),
                            child: Text(
                              rawUrl.isEmpty ? 'NONE' : (isHttps ? 'HTTPS' : 'HTTP'),
                              style: OmiType.monoCaption.copyWith(
                                color: isHttps ? OmiColors.cyber : OmiColors.warning,
                              ),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: OmiSpacing.md),
                      Row(
                        children: [
                          Expanded(
                            child: Container(
                              padding: const EdgeInsets.all(OmiSpacing.sm),
                              decoration: BoxDecoration(
                                color: OmiColors.surface2,
                                borderRadius: OmiRadius.mdAll,
                              ),
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text('STATUS', style: OmiType.monoCaption),
                                  const SizedBox(height: 4),
                                  Text(statusTitle, style: OmiType.mono.copyWith(color: statusColor)),
                                ],
                              ),
                            ),
                          ),
                          const SizedBox(width: OmiSpacing.sm),
                          Expanded(
                            child: Container(
                              padding: const EdgeInsets.all(OmiSpacing.sm),
                              decoration: BoxDecoration(
                                color: OmiColors.surface2,
                                borderRadius: OmiRadius.mdAll,
                              ),
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text('SIGNUPS', style: OmiType.monoCaption),
                                  const SizedBox(height: 4),
                                  Text(
                                    probe?.authMode != null ? _registrationSummary(probe!.authMode!) : '—',
                                    style: OmiType.mono,
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ],
                      ),
                      if (probe != null && !probe.healthy && probe.error != null) ...[
                        const SizedBox(height: OmiSpacing.sm),
                        Text(
                          probe.error!,
                          style: OmiType.footnote.copyWith(color: OmiColors.danger),
                        ),
                      ],
                      const SizedBox(height: OmiSpacing.md),
                      OmiButton(
                        label: _testing ? 'Testing...' : 'Test Connection',
                        expand: true,
                        isLoading: _testing,
                        onPressed: _testing || rawUrl.isEmpty ? null : _runProbe,
                      ),
                    ],
                  ),
                ),
              ),
              const SizedBox(height: OmiSpacing.xxl),
              OmiSettingsGroup(
                header: 'Switch Server',
                headerSubtitle:
                    'Sign out to connect to a different server URL. Your paired device stays remembered on this phone.',
                children: [
                  OmiSettingsRow(
                    leading: const FaIcon(FontAwesomeIcons.rightFromBracket),
                    title: 'Sign Out & Switch Server',
                    isDestructive: true,
                    showChevron: false,
                    onTap: () => confirmAndSignOut(context),
                  ),
                ],
              ),
              if (Env.defaultSelfhostApiBaseUrl.isNotEmpty) ...[
                const SizedBox(height: OmiSpacing.xl),
                Text(
                  'DEFAULT BUILD SERVER · ${BackendUrlOverride.formatDisplayHost(Env.defaultSelfhostApiBaseUrl)}',
                  textAlign: TextAlign.center,
                  style: OmiType.monoCaption,
                ),
              ],
            ],
          ),
        ],
      ),
    );
  }
}
