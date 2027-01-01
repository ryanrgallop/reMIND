import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/providers/external_agents_provider.dart';
import 'package:omi/providers/message_provider.dart';
import 'package:omi/providers/wear_device_provider.dart';
import 'package:omi/ui/selfhost/external_agent_widgets.dart';
import 'package:omi/ui/selfhost/remind_brand.dart';
import 'package:omi/ui/ui.dart';

/// Settings -> Agents screen for registering, editing, testing, and selecting external agents.
class ExternalAgentsSettingsPage extends StatefulWidget {
  const ExternalAgentsSettingsPage({super.key});

  @override
  State<ExternalAgentsSettingsPage> createState() => _ExternalAgentsSettingsPageState();
}

class _ExternalAgentsSettingsPageState extends State<ExternalAgentsSettingsPage> {
  final Set<String> _busyDefaultIds = {};

  MessageProvider? _maybeReadMessageProvider(BuildContext context) {
    try {
      return context.read<MessageProvider>();
    } on ProviderNotFoundException {
      return null;
    }
  }

  WearDeviceProvider? _maybeWatchWearDeviceProvider(BuildContext context) {
    try {
      return context.watch<WearDeviceProvider>();
    } on ProviderNotFoundException {
      return null;
    }
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final provider = maybeReadExternalAgents(context);
      if (provider != null && !provider.hasLoaded && !provider.isLoading) {
        unawaited(provider.fetchAgents());
      }
    });
  }

  Future<void> _openEditor({ExternalAgent? existing}) async {
    final provider = maybeReadExternalAgents(context);
    if (provider == null) return;
    final saved = await showOmiSheet<ExternalAgent>(
      context: context,
      title: existing != null ? 'Edit External Agent' : 'Add External Agent',
      builder: (_) => ChangeNotifierProvider<ExternalAgentsProvider>.value(
        value: provider,
        child: ExternalAgentEditorSheet(existing: existing),
      ),
    );
    if (saved != null && mounted) {
      OmiFeedback.confirm(context, existing == null ? 'Added ${saved.displayName}' : 'Saved ${saved.displayName}');
    }
  }

  Future<void> _runTest(ExternalAgent agent) async {
    final provider = maybeReadExternalAgents(context);
    if (provider == null) return;
    try {
      final result = await provider.testAgent(agent.id);
      if (!mounted) return;
      if (result.ok) {
        OmiFeedback.confirm(context, '${agent.displayName}: OK (${result.latencyMs}ms)');
      } else {
        OmiFeedback.error(context, result.error ?? 'Probe failed');
      }
    } catch (e) {
      if (!mounted) return;
      OmiFeedback.error(context, e.toString());
    }
  }

  Future<void> _toggleDefault(ExternalAgent agent) async {
    final provider = maybeReadExternalAgents(context);
    if (provider == null) return;
    setState(() => _busyDefaultIds.add(agent.id));
    try {
      await provider.setDefaultAgent(agent.isDefault ? null : agent.id);
      if (!mounted) return;
      provider.followDefaultAgent();
      _maybeReadMessageProvider(context)?.onExternalAgentSelected();
      OmiFeedback.confirm(
        context,
        agent.isDefault ? 'Default set to Built-in Chat' : '${agent.displayName} set as default',
      );
    } catch (e) {
      if (!mounted) return;
      OmiFeedback.error(context, e.toString());
    } finally {
      if (mounted) setState(() => _busyDefaultIds.remove(agent.id));
    }
  }

  Future<void> _resetBuiltinDefault() async {
    final provider = maybeReadExternalAgents(context);
    if (provider == null || provider.defaultAgent == null) return;
    final currentId = provider.defaultAgent!.id;
    setState(() => _busyDefaultIds.add(currentId));
    try {
      await provider.setDefaultAgent(null);
      if (!mounted) return;
      provider.followDefaultAgent();
      _maybeReadMessageProvider(context)?.onExternalAgentSelected();
      OmiFeedback.confirm(context, 'Default set to Built-in Chat');
    } catch (e) {
      if (!mounted) return;
      OmiFeedback.error(context, e.toString());
    } finally {
      if (mounted) setState(() => _busyDefaultIds.remove(currentId));
    }
  }

  Future<void> _deleteAgent(ExternalAgent agent) async {
    final provider = maybeReadExternalAgents(context);
    if (provider == null) return;
    final confirmed = await showOmiConfirm(
      context,
      title: 'Delete ${agent.displayName}?',
      message: 'This removes the external agent configuration and encrypted auth header from your server.',
      confirmLabel: 'Delete',
      destructive: true,
    );
    if (!confirmed || !mounted) return;
    try {
      await provider.deleteAgent(agent.id);
      if (!mounted) return;
      OmiFeedback.confirm(context, 'Deleted ${agent.displayName}');
    } catch (e) {
      if (!mounted) return;
      OmiFeedback.error(context, e.toString());
    }
  }

  @override
  Widget build(BuildContext context) {
    final provider = maybeWatchExternalAgents(context);
    if (provider == null) {
      return Scaffold(
        key: const ValueKey('settings_page_external_agents'),
        appBar: AppBar(leading: const OmiBackButton(), title: const Text('Agents')),
        body: const OmiEmptyState(icon: Icons.smart_toy_outlined, title: 'Agents unavailable'),
      );
    }

    final agents = provider.agents;
    final defaultExternal = provider.defaultAgent;
    final wearProvider = _maybeWatchWearDeviceProvider(context);

    return Scaffold(
      key: const ValueKey('settings_page_external_agents'),
      appBar: AppBar(
        leading: const OmiBackButton(),
        title: const Text('Agents'),
        actions: [
          OmiIconButton(
            key: const ValueKey('external_agents_refresh'),
            icon: const Icon(Icons.refresh_rounded, size: 20),
            label: 'Refresh agents',
            onPressed: provider.isLoading ? null : () => provider.fetchAgents(refresh: true),
          ),
          OmiIconButton(
            key: const ValueKey('external_agents_add'),
            icon: const Icon(Icons.add_rounded, size: 22),
            label: 'Add external agent',
            onPressed: () {
              unawaited(_openEditor());
            },
          ),
        ],
      ),
      body: Stack(
        children: [
          const Positioned(top: 0, left: 0, right: 0, height: 140, child: RemindTopSheen()),
          RefreshIndicator(
            onRefresh: () => provider.fetchAgents(refresh: true),
            child: ListView(
              padding: const EdgeInsets.fromLTRB(OmiSpacing.lg, OmiSpacing.lg, OmiSpacing.lg, OmiSpacing.xxl),
              children: [
                _BuiltinDefaultCard(
                  defaultExternal: defaultExternal,
                  busy: defaultExternal != null && _busyDefaultIds.contains(defaultExternal.id),
                  onResetToBuiltin: defaultExternal == null ? null : _resetBuiltinDefault,
                ),
                if (wearProvider != null && wearProvider.isSupported) ...[
                  const SizedBox(height: OmiSpacing.md),
                  _BackgroundCallsToggleCard(
                    enabled: wearProvider.backgroundCallsEnabled,
                    onChanged: (value) {
                      unawaited(wearProvider.setBackgroundCallsEnabled(value));
                    },
                  ),
                ],
                const SizedBox(height: OmiSpacing.xl),
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        'External Agents',
                        style: OmiType.footnote.copyWith(
                          color: OmiColors.textSecondary,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                    OmiButton.secondary(
                      key: const ValueKey('external_agents_add_button'),
                      label: 'Add Agent',
                      size: OmiButtonSize.compact,
                      onPressed: () {
                        unawaited(_openEditor());
                      },
                    ),
                  ],
                ),
                const SizedBox(height: OmiSpacing.sm),
                if (provider.isLoading && agents.isEmpty)
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: OmiSpacing.xl),
                    child: Center(child: OmiSpinner()),
                  )
                else if (provider.error != null && agents.isEmpty)
                  OmiErrorState(
                    message: provider.error!,
                    onRetry: () => provider.fetchAgents(refresh: true),
                  )
                else if (agents.isEmpty)
                  Container(
                    padding: const EdgeInsets.all(OmiSpacing.lg),
                    decoration: BoxDecoration(
                      color: OmiColors.surface1,
                      borderRadius: OmiRadius.lgAll,
                      border: Border.all(color: OmiColors.border),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        Text('No external agents configured', style: OmiType.headline),
                        const SizedBox(height: OmiSpacing.xs),
                        Text(
                          'Connect a reMIND Agent adapter or any OpenAI-compatible SSE endpoint. Data scopes remain managed via MCP keys.',
                          style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
                        ),
                        const SizedBox(height: OmiSpacing.md),
                        OmiButton(
                          key: const ValueKey('external_agents_empty_add'),
                          label: 'Add External Agent',
                          expand: true,
                          onPressed: () {
                            unawaited(_openEditor());
                          },
                        ),
                      ],
                    ),
                  )
                else ...[
                  if (provider.error != null) ...[
                    Padding(
                      padding: const EdgeInsets.only(bottom: OmiSpacing.sm),
                      child: Text(
                        provider.error!,
                        style: OmiType.footnote.copyWith(color: OmiColors.danger),
                      ),
                    ),
                  ],
                  for (final agent in agents) ...[
                    _ExternalAgentCard(
                      agent: agent,
                      testResult: provider.testResultFor(agent.id),
                      isTesting: provider.isTesting(agent.id),
                      isUpdatingDefault: _busyDefaultIds.contains(agent.id),
                      onTest: () {
                        unawaited(_runTest(agent));
                      },
                      onToggleDefault: () {
                        unawaited(_toggleDefault(agent));
                      },
                      onEdit: () {
                        unawaited(_openEditor(existing: agent));
                      },
                      onDelete: () {
                        unawaited(_deleteAgent(agent));
                      },
                    ),
                    const SizedBox(height: OmiSpacing.md),
                  ],
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _BuiltinDefaultCard extends StatelessWidget {
  const _BuiltinDefaultCard({
    required this.defaultExternal,
    required this.busy,
    this.onResetToBuiltin,
  });

  final ExternalAgent? defaultExternal;
  final bool busy;
  final VoidCallback? onResetToBuiltin;

  @override
  Widget build(BuildContext context) {
    final isBuiltinDefault = defaultExternal == null;
    return Container(
      padding: const EdgeInsets.all(OmiSpacing.md),
      decoration: BoxDecoration(
        color: OmiColors.surface1,
        borderRadius: OmiRadius.lgAll,
        border: Border.all(
          color: isBuiltinDefault ? OmiColors.cyber.withValues(alpha: 0.45) : OmiColors.border,
        ),
      ),
      child: Row(
        children: [
          const ExternalAgentAvatar(agent: null, size: 36),
          const SizedBox(width: OmiSpacing.sm),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Text('Built-in Chat', style: OmiType.callout.copyWith(fontWeight: FontWeight.w600)),
                    if (isBuiltinDefault) ...[
                      const SizedBox(width: OmiSpacing.xs),
                      _SmallPill(label: 'DEFAULT', color: OmiColors.cyber),
                    ],
                  ],
                ),
                const SizedBox(height: 2),
                Text(
                  isBuiltinDefault
                      ? 'Local reMIND memory chat · Active default for Ask button.'
                      : 'Local reMIND memory chat · Default is ${defaultExternal!.displayName}.',
                  style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
                ),
              ],
            ),
          ),
          if (!isBuiltinDefault) ...[
            const SizedBox(width: OmiSpacing.xs),
            OmiButton.secondary(
              key: const ValueKey('external_agents_use_builtin_default'),
              label: 'Set Default',
              size: OmiButtonSize.compact,
              isLoading: busy,
              onPressed: busy
                  ? null
                  : () {
                      onResetToBuiltin?.call();
                    },
            ),
          ],
        ],
      ),
    );
  }
}

class _BackgroundCallsToggleCard extends StatelessWidget {
  const _BackgroundCallsToggleCard({
    required this.enabled,
    required this.onChanged,
  });

  final bool enabled;
  final ValueChanged<bool> onChanged;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: OmiSpacing.md, vertical: OmiSpacing.sm),
      decoration: BoxDecoration(
        color: OmiColors.surface1,
        borderRadius: OmiRadius.lgAll,
        border: Border.all(color: OmiColors.border),
      ),
      child: Row(
        children: [
          Icon(
            enabled ? Icons.ring_volume_rounded : Icons.notifications_paused_outlined,
            size: 20,
            color: enabled ? OmiColors.cyber : OmiColors.textSecondary,
          ),
          const SizedBox(width: OmiSpacing.sm),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Background Agent Calls',
                  style: OmiType.callout.copyWith(fontWeight: FontWeight.w600),
                ),
                const SizedBox(height: 2),
                Text(
                  enabled
                      ? 'Stay ready for incoming agent calls and watch approvals.'
                      : 'Paused · turn on to receive proactive calls while the app is closed.',
                  style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
                ),
              ],
            ),
          ),
          const SizedBox(width: OmiSpacing.xs),
          Switch.adaptive(
            key: const ValueKey('external_agents_background_calls_toggle'),
            value: enabled,
            onChanged: onChanged,
          ),
        ],
      ),
    );
  }
}

class _ExternalAgentCard extends StatelessWidget {
  const _ExternalAgentCard({
    required this.agent,
    required this.testResult,
    required this.isTesting,
    required this.isUpdatingDefault,
    required this.onTest,
    required this.onToggleDefault,
    required this.onEdit,
    required this.onDelete,
  });

  final ExternalAgent agent;
  final ExternalAgentTestResult? testResult;
  final bool isTesting;
  final bool isUpdatingDefault;
  final VoidCallback onTest;
  final VoidCallback onToggleDefault;
  final VoidCallback onEdit;
  final VoidCallback onDelete;

  @override
  Widget build(BuildContext context) {
    final discovered = testResult?.discovered ?? agent.discovered;
    final features = (testResult?.features.isNotEmpty == true ? testResult!.features : discovered.features);
    final effectiveVoice = agent.voiceOverrideId ?? discovered.voiceId ?? agent.effectiveVoiceId;

    return Container(
      key: ValueKey('external_agent_card_${agent.id}'),
      padding: const EdgeInsets.all(OmiSpacing.md),
      decoration: BoxDecoration(
        color: OmiColors.surface1,
        borderRadius: OmiRadius.lgAll,
        border: Border.all(
          color: agent.isDefault ? OmiColors.cyber.withValues(alpha: 0.5) : OmiColors.border,
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              ExternalAgentAvatar(agent: agent, size: 40),
              const SizedBox(width: OmiSpacing.sm),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Wrap(
                      spacing: OmiSpacing.xs,
                      runSpacing: 4,
                      crossAxisAlignment: WrapCrossAlignment.center,
                      children: [
                        Text(
                          agent.displayName,
                          style: OmiType.callout.copyWith(fontWeight: FontWeight.w600),
                        ),
                        if (agent.isDefault) _SmallPill(label: 'DEFAULT', color: OmiColors.cyber),
                        _SmallPill(label: agent.adapter.label, color: OmiColors.textSecondary),
                      ],
                    ),
                    const SizedBox(height: 3),
                    Text(
                      agent.endpointUrl,
                      style: OmiType.monoCaption.copyWith(color: OmiColors.textSecondary),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                    const SizedBox(height: 4),
                    Text(
                      _metaLine(effectiveVoice),
                      style: OmiType.caption.copyWith(color: OmiColors.textTertiary),
                    ),
                  ],
                ),
              ),
              OmiIconButton(
                key: ValueKey('external_agent_edit_${agent.id}'),
                icon: const Icon(Icons.edit_outlined, size: 18),
                label: 'Edit ${agent.displayName}',
                onPressed: onEdit,
              ),
              OmiIconButton(
                key: ValueKey('external_agent_delete_${agent.id}'),
                icon: Icon(Icons.delete_outline_rounded, size: 18, color: OmiColors.danger),
                label: 'Delete ${agent.displayName}',
                onPressed: onDelete,
              ),
            ],
          ),
          if (features.isNotEmpty) ...[
            const SizedBox(height: OmiSpacing.sm),
            Wrap(
              spacing: 6,
              runSpacing: 6,
              children: [
                for (final feature in features)
                  _SmallPill(
                    label: feature,
                    color: feature == 'native_tts' ? OmiColors.hermes : OmiColors.textSecondary,
                  ),
              ],
            ),
          ],
          if (testResult != null) ...[
            const SizedBox(height: OmiSpacing.sm),
            _ProbeResultBanner(result: testResult!),
          ] else if (discovered.error != null) ...[
            const SizedBox(height: OmiSpacing.xs),
            Text(
              'Discovery: ${discovered.error!}',
              style: OmiType.caption.copyWith(color: OmiColors.warning),
            ),
          ],
          const SizedBox(height: OmiSpacing.md),
          Row(
            children: [
              Expanded(
                child: OmiButton.secondary(
                  key: ValueKey('external_agent_test_${agent.id}'),
                  label: isTesting ? 'Testing...' : 'Test',
                  size: OmiButtonSize.compact,
                  isLoading: isTesting,
                  onPressed: isTesting ? null : onTest,
                ),
              ),
              const SizedBox(width: OmiSpacing.sm),
              Expanded(
                child: agent.isDefault
                    ? OmiButton.secondary(
                        key: ValueKey('external_agent_default_${agent.id}'),
                        label: 'Default Active',
                        size: OmiButtonSize.compact,
                        isLoading: isUpdatingDefault,
                        onPressed: isUpdatingDefault ? null : onToggleDefault,
                      )
                    : OmiButton(
                        key: ValueKey('external_agent_default_${agent.id}'),
                        label: 'Set Default',
                        size: OmiButtonSize.compact,
                        isLoading: isUpdatingDefault,
                        onPressed: isUpdatingDefault ? null : onToggleDefault,
                      ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  String _metaLine(String? effectiveVoice) {
    final parts = <String>[
      'Thread: ${agent.threadMode.wireValue}',
      if (agent.model != null) 'Model: ${agent.model}',
      if (agent.hasAuthHeader) 'Auth: saved',
      if (effectiveVoice != null)
        agent.voiceOverrideId != null ? 'Voice: $effectiveVoice (override)' : 'Voice: $effectiveVoice',
      if (agent.avatarOverrideUrl != null) 'Avatar: override',
    ];
    return parts.join(' · ');
  }
}

class _ProbeResultBanner extends StatelessWidget {
  const _ProbeResultBanner({required this.result});

  final ExternalAgentTestResult result;

  @override
  Widget build(BuildContext context) {
    final color = result.ok ? OmiColors.success : OmiColors.danger;
    final discovered = result.discovered;
    final details = <String>[
      if (discovered.displayName != null) 'Name: ${discovered.displayName}',
      if (discovered.voiceId != null) 'Voice: ${discovered.voiceId}',
      if (discovered.avatarUrl != null) 'Avatar: discovered',
      'Source: ${discovered.source}',
    ];

    return Container(
      key: ValueKey('external_agent_probe_${result.agentId}'),
      width: double.infinity,
      padding: const EdgeInsets.all(OmiSpacing.sm),
      decoration: BoxDecoration(
        color: OmiColors.surface2,
        borderRadius: OmiRadius.mdAll,
        border: Border.all(color: color.withValues(alpha: 0.45)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(
                result.ok ? Icons.check_circle_outline_rounded : Icons.error_outline_rounded,
                size: 16,
                color: color,
              ),
              const SizedBox(width: 6),
              Expanded(
                child: Text(
                  result.ok
                      ? 'Probe OK · ${result.latencyMs}ms'
                      : 'Probe failed${result.statusCode != null ? ' (HTTP ${result.statusCode})' : ''} · ${result.latencyMs}ms',
                  style: OmiType.footnote.copyWith(color: color, fontWeight: FontWeight.w600),
                ),
              ),
            ],
          ),
          if (details.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(
              details.join(' · '),
              style: OmiType.caption.copyWith(color: OmiColors.textSecondary),
            ),
          ],
          if (result.error != null) ...[
            const SizedBox(height: 4),
            Text(
              result.error!,
              style: OmiType.caption.copyWith(color: OmiColors.danger),
            ),
          ],
        ],
      ),
    );
  }
}

class _SmallPill extends StatelessWidget {
  const _SmallPill({required this.label, required this.color});

  final String label;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.14),
        borderRadius: OmiRadius.pillAll,
        border: Border.all(color: color.withValues(alpha: 0.35)),
      ),
      child: Text(
        label,
        style: OmiType.caption.copyWith(color: color, fontWeight: FontWeight.w600, fontSize: 11),
      ),
    );
  }
}

/// Modal form sheet for creating or editing an External Agent.
class ExternalAgentEditorSheet extends StatefulWidget {
  const ExternalAgentEditorSheet({super.key, this.existing});

  final ExternalAgent? existing;

  @override
  State<ExternalAgentEditorSheet> createState() => _ExternalAgentEditorSheetState();
}

class _ExternalAgentEditorSheetState extends State<ExternalAgentEditorSheet> {
  final _formKey = GlobalKey<FormState>();
  late final TextEditingController _nameController;
  late final TextEditingController _endpointController;
  late final TextEditingController _authController;
  late final TextEditingController _modelController;
  late final TextEditingController _avatarOverrideController;
  late final TextEditingController _voiceOverrideController;

  late ExternalAgentAdapter _adapter;
  late ExternalAgentThreadMode _threadMode;
  late bool _isDefault;
  bool _clearAuthHeader = false;
  bool _obscureAuth = true;
  bool _showOverrides = false;
  bool _saving = false;
  String? _submitError;

  bool get _isEditing => widget.existing != null;

  @override
  void initState() {
    super.initState();
    final existing = widget.existing;
    _nameController = TextEditingController(text: existing?.name ?? '');
    _endpointController = TextEditingController(text: existing?.endpointUrl ?? '');
    _authController = TextEditingController();
    _modelController = TextEditingController(text: existing?.model ?? '');
    _avatarOverrideController = TextEditingController(text: existing?.avatarOverrideUrl ?? '');
    _voiceOverrideController = TextEditingController(text: existing?.voiceOverrideId ?? '');
    _adapter = existing?.adapter ?? ExternalAgentAdapter.remindAgent;
    _threadMode = existing?.threadMode ?? ExternalAgentThreadMode.main;
    _isDefault = existing?.isDefault ?? false;
    _showOverrides = (existing?.avatarOverrideUrl != null || existing?.voiceOverrideId != null);
  }

  @override
  void dispose() {
    _nameController.dispose();
    _endpointController.dispose();
    _authController.dispose();
    _modelController.dispose();
    _avatarOverrideController.dispose();
    _voiceOverrideController.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (_saving) return;
    if (!(_formKey.currentState?.validate() ?? false)) return;
    final provider = maybeReadExternalAgents(context);
    if (provider == null) return;

    setState(() {
      _saving = true;
      _submitError = null;
    });

    try {
      final ExternalAgent saved;
      if (_isEditing) {
        saved = await provider.updateAgent(
          widget.existing!.id,
          ExternalAgentUpdatePayload(
            name: _nameController.text,
            adapter: _adapter,
            endpointUrl: _endpointController.text,
            authHeader: _clearAuthHeader ? null : _authController.text,
            clearAuthHeader: _clearAuthHeader,
            model: _modelController.text,
            includeModel: true,
            isDefault: _isDefault,
            threadMode: _threadMode,
            avatarOverrideUrl: _avatarOverrideController.text,
            includeAvatarOverrideUrl: true,
            voiceOverrideId: _voiceOverrideController.text,
            includeVoiceOverrideId: true,
          ),
        );
      } else {
        saved = await provider.createAgent(
          ExternalAgentCreatePayload(
            name: _nameController.text,
            adapter: _adapter,
            endpointUrl: _endpointController.text,
            authHeader: _authController.text,
            model: _modelController.text,
            isDefault: _isDefault,
            threadMode: _threadMode,
            avatarOverrideUrl: _avatarOverrideController.text,
            voiceOverrideId: _voiceOverrideController.text,
          ),
        );
      }
      if (!mounted) return;
      Navigator.of(context).pop(saved);
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _submitError = e.toString();
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final existing = widget.existing;
    return SingleChildScrollView(
      child: Form(
        key: _formKey,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            TextFormField(
                  key: const ValueKey('agent_form_name'),
                  controller: _nameController,
                  enabled: !_saving,
                  textInputAction: TextInputAction.next,
                  style: OmiType.body,
                  decoration: _fieldDecoration('Name', hint: 'e.g. Research Agent'),
                  validator: (val) {
                    final cleaned = (val ?? '').trim();
                    if (cleaned.isEmpty) return 'Name is required';
                    if (cleaned.length > 120) return 'Name must be 120 characters or fewer';
                    return null;
                  },
                ),
                const SizedBox(height: OmiSpacing.md),
                Text(
                  'Adapter',
                  style: OmiType.footnote.copyWith(color: OmiColors.textSecondary, fontWeight: FontWeight.w600),
                ),
                const SizedBox(height: OmiSpacing.xs),
                Wrap(
                  spacing: OmiSpacing.xs,
                  children: [
                    for (final kind in ExternalAgentAdapter.values)
                      ChoiceChip(
                        key: ValueKey('agent_form_adapter_${kind.wireValue}'),
                        label: Text(kind.label, style: OmiType.caption),
                        selected: _adapter == kind,
                        onSelected: _saving ? null : (_) => setState(() => _adapter = kind),
                      ),
                  ],
                ),
                const SizedBox(height: OmiSpacing.md),
                TextFormField(
                  key: const ValueKey('agent_form_endpoint'),
                  controller: _endpointController,
                  enabled: !_saving,
                  keyboardType: TextInputType.url,
                  textInputAction: TextInputAction.next,
                  style: OmiType.mono.copyWith(fontSize: 13),
                  decoration: _fieldDecoration(
                    'Endpoint URL',
                    hint: _adapter == ExternalAgentAdapter.remindAgent
                        ? 'http://host.docker.internal:8765'
                        : 'http://host.docker.internal:8642/v1',
                  ),
                  validator: (val) => validateExternalAgentUrl(val, fieldLabel: 'Endpoint URL', requiredField: true),
                ),
                const SizedBox(height: OmiSpacing.md),
                TextFormField(
                  key: const ValueKey('agent_form_auth'),
                  controller: _authController,
                  enabled: !_saving && !_clearAuthHeader,
                  obscureText: _obscureAuth,
                  textInputAction: TextInputAction.next,
                  style: OmiType.mono.copyWith(fontSize: 13),
                  decoration: _fieldDecoration(
                    'Auth Header (optional)',
                    hint: existing?.hasAuthHeader == true
                        ? 'Saved on server — leave blank to keep'
                        : 'Bearer <token> or X-API-Key: <token>',
                    suffixIcon: IconButton(
                      icon: Icon(_obscureAuth ? Icons.visibility_outlined : Icons.visibility_off_outlined, size: 18),
                      onPressed: () => setState(() => _obscureAuth = !_obscureAuth),
                    ),
                  ),
                  validator: (val) {
                    if (val != null && (val.contains('\r') || val.contains('\n'))) {
                      return 'Auth header must not contain newlines';
                    }
                    return null;
                  },
                ),
                if (existing?.hasAuthHeader == true) ...[
                  const SizedBox(height: 4),
                  CheckboxListTile(
                    key: const ValueKey('agent_form_clear_auth'),
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    controlAffinity: ListTileControlAffinity.leading,
                    value: _clearAuthHeader,
                    onChanged: _saving
                        ? null
                        : (val) => setState(() {
                              _clearAuthHeader = val ?? false;
                              if (_clearAuthHeader) _authController.clear();
                            }),
                    title: Text('Clear saved auth header', style: OmiType.footnote),
                  ),
                ],
                const SizedBox(height: OmiSpacing.md),
                TextFormField(
                  key: const ValueKey('agent_form_model'),
                  controller: _modelController,
                  enabled: !_saving,
                  textInputAction: TextInputAction.next,
                  style: OmiType.body,
                  decoration: _fieldDecoration(
                    'Model (optional)',
                    hint: _adapter == ExternalAgentAdapter.openai ? 'e.g. gpt-4.1 or local-agent' : 'Optional override',
                  ),
                ),
                const SizedBox(height: OmiSpacing.md),
                Text(
                  'Thread Mode',
                  style: OmiType.footnote.copyWith(color: OmiColors.textSecondary, fontWeight: FontWeight.w600),
                ),
                const SizedBox(height: OmiSpacing.xs),
                Wrap(
                  spacing: OmiSpacing.xs,
                  children: [
                    for (final mode in ExternalAgentThreadMode.values)
                      ChoiceChip(
                        key: ValueKey('agent_form_thread_${mode.wireValue}'),
                        label: Text(mode.label, style: OmiType.caption),
                        selected: _threadMode == mode,
                        onSelected: _saving ? null : (_) => setState(() => _threadMode = mode),
                      ),
                  ],
                ),
                const SizedBox(height: 4),
                Text(
                  _threadMode.description,
                  style: OmiType.caption.copyWith(color: OmiColors.textTertiary),
                ),
                const SizedBox(height: OmiSpacing.sm),
                SwitchListTile(
                  key: const ValueKey('agent_form_default'),
                  contentPadding: EdgeInsets.zero,
                  value: _isDefault,
                  onChanged: _saving ? null : (val) => setState(() => _isDefault = val),
                  title: Text('Set as default agent', style: OmiType.body),
                  subtitle: Text(
                    'Routes Ask button and new chats to this agent unless switched.',
                    style: OmiType.caption.copyWith(color: OmiColors.textSecondary),
                  ),
                ),
                InkWell(
                  key: const ValueKey('agent_form_overrides_toggle'),
                  borderRadius: OmiRadius.smAll,
                  onTap: _saving ? null : () => setState(() => _showOverrides = !_showOverrides),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(vertical: OmiSpacing.xs),
                    child: Row(
                      children: [
                        Icon(
                          _showOverrides ? Icons.expand_less : Icons.expand_more,
                          size: 18,
                          color: OmiColors.textSecondary,
                        ),
                        const SizedBox(width: OmiSpacing.xs),
                        Text(
                          'Avatar & voice overrides (optional)',
                          style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
                        ),
                      ],
                    ),
                  ),
                ),
                if (_showOverrides) ...[
                  const SizedBox(height: OmiSpacing.xs),
                  TextFormField(
                    key: const ValueKey('agent_form_avatar_override'),
                    controller: _avatarOverrideController,
                    enabled: !_saving,
                    keyboardType: TextInputType.url,
                    textInputAction: TextInputAction.next,
                    style: OmiType.mono.copyWith(fontSize: 13),
                    decoration: _fieldDecoration(
                      'Avatar Override URL',
                      hint: 'https://example.com/avatar.png',
                    ),
                    validator: (val) =>
                        validateExternalAgentUrl(val, fieldLabel: 'Avatar Override URL', requiredField: false),
                  ),
                  const SizedBox(height: OmiSpacing.sm),
                  TextFormField(
                    key: const ValueKey('agent_form_voice_override'),
                    controller: _voiceOverrideController,
                    enabled: !_saving,
                    textInputAction: TextInputAction.done,
                    style: OmiType.body,
                    decoration: _fieldDecoration(
                      'Voice Override ID',
                      hint: 'e.g. af_heart (fallback for reMIND TTS)',
                    ),
                  ),
                ],
                if (_submitError != null) ...[
                  const SizedBox(height: OmiSpacing.sm),
                  Text(
                    _submitError!,
                    style: OmiType.footnote.copyWith(color: OmiColors.danger),
                  ),
                ],
                const SizedBox(height: OmiSpacing.lg),
                OmiButton(
                  key: const ValueKey('agent_form_submit'),
                  label: _saving ? 'Saving...' : (_isEditing ? 'Save Changes' : 'Add Agent'),
                  expand: true,
                  isLoading: _saving,
                  onPressed: _saving
                      ? null
                      : () {
                          unawaited(_submit());
                        },
                ),
              ],
            ),
          ),
        );
  }

  InputDecoration _fieldDecoration(String label, {String? hint, Widget? suffixIcon}) {
    return InputDecoration(
      labelText: label,
      hintText: hint,
      hintStyle: OmiType.footnote.copyWith(color: OmiColors.textTertiary),
      filled: true,
      fillColor: OmiColors.surface2,
      isDense: true,
      suffixIcon: suffixIcon,
      border: const OutlineInputBorder(borderRadius: OmiRadius.smAll, borderSide: BorderSide.none),
    );
  }
}
