import 'package:cached_network_image/cached_network_image.dart';
import 'package:flutter/material.dart';

import 'package:omi/backend/preferences.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/env/env.dart';
import 'package:omi/pages/settings/external_agents_page.dart';
import 'package:omi/providers/app_provider.dart';
import 'package:omi/providers/external_agents_provider.dart';
import 'package:omi/providers/message_provider.dart';
import 'package:omi/ui/selfhost/remind_brand.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/other/temp.dart';
import 'package:provider/provider.dart';

/// Resolves the Ask-Agent button label for the active external agent or built-in reMIND chat.
String askAgentButtonLabel({
  ExternalAgent? activeAgent,
  required bool selfhosted,
  required String fallbackLabel,
}) {
  if (activeAgent != null) {
    return 'Ask ${activeAgent.displayName}';
  }
  if (selfhosted) {
    return 'Ask reMIND';
  }
  return fallbackLabel;
}

/// Circular avatar for an external agent (or built-in reMIND mark when [agent] is null).
class ExternalAgentAvatar extends StatelessWidget {
  const ExternalAgentAvatar({
    super.key,
    required this.agent,
    this.size = 24,
  });

  final ExternalAgent? agent;
  final double size;

  @override
  Widget build(BuildContext context) {
    final current = agent;
    if (current == null) {
      return ClipOval(
        child: SizedBox.square(
          dimension: size,
          child: RemindBrandMark(size: size),
        ),
      );
    }

    final apiBaseUrl = _safeApiBaseUrl();
    final url = current.resolvedAvatarUrl(apiBaseUrl);
    if (url == null) {
      return _AgentInitialsAvatar(initials: current.initials, size: size);
    }

    Map<String, String>? headers;
    if (current.usesBackendAvatarProxy(apiBaseUrl)) {
      final token = _safeAuthToken();
      if (token.isNotEmpty) {
        headers = {'Authorization': 'Bearer $token'};
      }
    }

    return ClipOval(
      child: SizedBox.square(
        dimension: size,
        child: CachedNetworkImage(
          imageUrl: url,
          httpHeaders: headers,
          fit: BoxFit.cover,
          placeholder: (_, __) => _AgentInitialsAvatar(initials: current.initials, size: size),
          errorWidget: (_, __, ___) => _AgentInitialsAvatar(initials: current.initials, size: size),
        ),
      ),
    );
  }

  String? _safeApiBaseUrl() {
    try {
      return Env.apiBaseUrl;
    } catch (_) {
      return null;
    }
  }

  String _safeAuthToken() {
    try {
      return SharedPreferencesUtil().authToken;
    } catch (_) {
      return '';
    }
  }
}

class _AgentInitialsAvatar extends StatelessWidget {
  const _AgentInitialsAvatar({required this.initials, required this.size});

  final String initials;
  final double size;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: size,
      height: size,
      alignment: Alignment.center,
      decoration: BoxDecoration(
        color: OmiColors.surface3,
        shape: BoxShape.circle,
        border: Border.all(color: OmiColors.cyber.withValues(alpha: 0.45), width: 1),
      ),
      child: Text(
        initials,
        style: OmiType.caption.copyWith(
          fontSize: (size * 0.42).clamp(9, 16),
          fontWeight: FontWeight.w700,
          color: OmiColors.textPrimary,
          height: 1,
        ),
      ),
    );
  }
}

/// Compact pill showing the active agent's avatar and name (e.g. "Ask Gaia" or "Ask reMIND").
class AskAgentPillRow extends StatelessWidget {
  const AskAgentPillRow({
    super.key,
    required this.agent,
    required this.label,
    this.avatarSize = 24,
    this.textStyle,
  });

  final ExternalAgent? agent;
  final String label;
  final double avatarSize;
  final TextStyle? textStyle;

  @override
  Widget build(BuildContext context) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      mainAxisAlignment: MainAxisAlignment.center,
      children: [
        ExternalAgentAvatar(agent: agent, size: avatarSize),
        const SizedBox(width: OmiSpacing.xs),
        Flexible(
          child: Text(
            label,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            textAlign: TextAlign.center,
            style: textStyle ??
                OmiType.subhead.copyWith(
                  color: OmiColors.textPrimary,
                  fontWeight: FontWeight.w500,
                ),
          ),
        ),
      ],
    );
  }
}

/// Opens the quick chat agent switcher sheet from the mobile chat header.
Future<void> showChatAgentSwitcherSheet(BuildContext context) async {
  final agentsProvider = maybeReadExternalAgents(context);
  if (agentsProvider == null) return;
  agentsProvider.scheduleEnsureLoaded();

  final messageProvider = _maybeRead<MessageProvider>(context);
  final appProvider = _maybeRead<AppProvider>(context);

  await showOmiSheet<void>(
    context: context,
    title: 'Choose Agent',
    builder: (sheetContext) {
      return ChangeNotifierProvider<ExternalAgentsProvider>.value(
        value: agentsProvider,
        child: Consumer<ExternalAgentsProvider>(
          builder: (ctx, provider, _) {
            final active = provider.activeAgent;
            final hasDefaultExternal = provider.defaultAgent != null;

            void pickTarget(String? agentId) {
              Navigator.of(sheetContext).pop();
              OmiHaptics.selection();
              if (appProvider != null && appProvider.selectedChatAppId.isNotEmpty) {
                appProvider.setSelectedChatAppId('no_selected');
              }
              provider.selectAgent(agentId);
              messageProvider?.onExternalAgentSelected();
            }

            return Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (provider.isLoading && provider.agents.isEmpty)
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: OmiSpacing.lg),
                    child: Center(child: OmiSpinner(size: OmiSpinnerSize.small)),
                  )
                else ...[
                  OmiSettingsGroup(
                    children: [
                      OmiSettingsRow(
                        key: const ValueKey('agent_switcher_builtin'),
                        leading: const ExternalAgentAvatar(agent: null, size: 28),
                        title: 'Built-in Chat',
                        subtitle: hasDefaultExternal
                            ? 'reMIND local memory chat'
                            : 'reMIND local memory chat · Default',
                        trailing: active == null
                            ? Icon(Icons.check_rounded, color: OmiColors.cyber, size: 20)
                            : null,
                        showChevron: false,
                        onTap: () => pickTarget(kBuiltinExternalAgentSelector),
                      ),
                      for (final agent in provider.agents)
                        OmiSettingsRow(
                          key: ValueKey('agent_switcher_${agent.id}'),
                          leading: ExternalAgentAvatar(agent: agent, size: 28),
                          title: agent.displayName,
                          subtitle: _agentSwitcherSubtitle(agent),
                          trailing: active?.id == agent.id
                              ? Icon(Icons.check_rounded, color: OmiColors.cyber, size: 20)
                              : null,
                          showChevron: false,
                          onTap: () => pickTarget(agent.id),
                        ),
                    ],
                  ),
                  if (provider.error != null) ...[
                    const SizedBox(height: OmiSpacing.xs),
                    Text(
                      provider.error!,
                      style: OmiType.caption.copyWith(color: OmiColors.danger),
                    ),
                  ],
                  const SizedBox(height: OmiSpacing.md),
                  OmiSettingsGroup(
                    children: [
                      OmiSettingsRow(
                        key: const ValueKey('agent_switcher_manage'),
                        leading: const Icon(Icons.tune_rounded, size: 20),
                        title: 'Manage Agents',
                        subtitle: 'Add, test, or set default external agents',
                        showChevron: true,
                        onTap: () async {
                          Navigator.of(sheetContext).pop();
                          await routeToPage(context, const ExternalAgentsSettingsPage());
                        },
                      ),
                    ],
                  ),
                ],
              ],
            );
          },
        ),
      );
    },
  );
}

String _agentSwitcherSubtitle(ExternalAgent agent) {
  final parts = <String>[
    agent.adapter.label,
    agent.threadMode.wireValue,
    if (agent.isDefault) 'Default',
  ];
  return parts.join(' · ');
}

T? _maybeRead<T>(BuildContext context) {
  try {
    return context.read<T>();
  } on ProviderNotFoundException {
    return null;
  }
}
