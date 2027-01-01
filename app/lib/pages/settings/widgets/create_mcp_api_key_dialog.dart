import 'package:flutter/material.dart';

import 'package:provider/provider.dart';

import 'package:omi/pages/settings/widgets/mcp_api_key_created_dialog.dart';
import 'package:omi/providers/mcp_provider.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/l10n_extensions.dart';
import 'package:omi/utils/mcp_scope_presets.dart';

/// Names, scopes, and creates an MCP key. Shown with `showDialog(builder: (_) => const CreateMcpApiKeyDialog())`.
class CreateMcpApiKeyDialog extends StatefulWidget {
  const CreateMcpApiKeyDialog({super.key});

  @override
  State<CreateMcpApiKeyDialog> createState() => _CreateMcpApiKeyDialogState();
}

class _CreateMcpApiKeyDialogState extends State<CreateMcpApiKeyDialog> {
  final _nameController = TextEditingController();
  bool _isCreating = false;
  McpScopePreset _preset = McpScopePreset.readOnly;
  late Set<String> _selectedScopes;
  bool _showCustomScopes = false;

  @override
  void initState() {
    super.initState();
    _selectedScopes = mcpScopesForPreset(_preset).toSet();
    _nameController.addListener(_onNameChanged);
  }

  @override
  void dispose() {
    _nameController.removeListener(_onNameChanged);
    _nameController.dispose();
    super.dispose();
  }

  void _onNameChanged() => setState(() {});

  bool get _canCreate => !_isCreating && _nameController.text.trim().isNotEmpty && _selectedScopes.isNotEmpty;

  void _selectPreset(McpScopePreset preset) {
    setState(() {
      _preset = preset;
      if (preset == McpScopePreset.custom) {
        _showCustomScopes = true;
      } else {
        _selectedScopes = mcpScopesForPreset(preset).toSet();
      }
    });
  }

  void _toggleScope(String scope, bool enabled) {
    setState(() {
      if (enabled) {
        _selectedScopes.add(scope);
      } else {
        _selectedScopes.remove(scope);
      }
      _preset = detectMcpScopePreset(_selectedScopes);
    });
  }

  Future<void> _createKey() async {
    if (!_canCreate) return;
    setState(() => _isCreating = true);
    final provider = Provider.of<McpProvider>(context, listen: false);
    final scopes = _selectedScopes.toList()..sort();
    final newKey = await provider.createKey(_nameController.text.trim(), scopes: scopes);

    if (!mounted) return;
    Navigator.of(context).pop();
    if (newKey != null) {
      showDialog(
        context: context,
        barrierDismissible: false,
        builder: (context) => McpApiKeyCreatedDialog(apiKey: newKey),
      );
    } else {
      final error = provider.error;
      OmiFeedback.error(
        context,
        error != null ? context.l10n.failedToCreateKeyWithError(error) : context.l10n.failedToCreateKeyTryAgain,
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final grouped = <String, List<McpScopeOption>>{};
    for (final option in kMcpScopeOptions) {
      grouped.putIfAbsent(option.group, () => []).add(option);
    }

    return OmiAlertDialog(
      title: context.l10n.createNewKey,
      content: Material(
        type: MaterialType.transparency,
        child: SizedBox(
          width: double.maxFinite,
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxHeight: 420),
            child: SingleChildScrollView(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  TextField(
                    controller: _nameController,
                    autofocus: true,
                    enabled: !_isCreating,
                    textInputAction: TextInputAction.done,
                    onSubmitted: (_) => _createKey(),
                    style: OmiType.body,
                    decoration: InputDecoration(
                      labelText: context.l10n.name,
                      hintText: context.l10n.keyNameHint,
                      hintStyle: OmiType.body.copyWith(color: OmiColors.textTertiary),
                      filled: true,
                      fillColor: OmiColors.surface2,
                      isDense: true,
                      border: const OutlineInputBorder(borderRadius: OmiRadius.smAll, borderSide: BorderSide.none),
                    ),
                  ),
                  const SizedBox(height: OmiSpacing.md),
                  Text(
                    'Permissions',
                    style: OmiType.footnote.copyWith(color: OmiColors.textSecondary, fontWeight: FontWeight.w600),
                  ),
                  const SizedBox(height: OmiSpacing.xs),
                  Wrap(
                    spacing: OmiSpacing.xs,
                    runSpacing: OmiSpacing.xs,
                    children: [
                      for (final preset in McpScopePreset.values)
                        ChoiceChip(
                          label: Text(mcpPresetLabel(preset), style: OmiType.caption),
                          selected: _preset == preset,
                          onSelected: _isCreating ? null : (_) => _selectPreset(preset),
                        ),
                    ],
                  ),
                  const SizedBox(height: OmiSpacing.xs),
                  Text(
                    mcpPresetDescription(_preset),
                    style: OmiType.caption.copyWith(color: OmiColors.textTertiary),
                  ),
                  const SizedBox(height: OmiSpacing.sm),
                  InkWell(
                    borderRadius: OmiRadius.smAll,
                    onTap: _isCreating ? null : () => setState(() => _showCustomScopes = !_showCustomScopes),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(vertical: OmiSpacing.xs),
                      child: Row(
                        children: [
                          Icon(
                            _showCustomScopes ? Icons.expand_less : Icons.expand_more,
                            size: 18,
                            color: OmiColors.textSecondary,
                          ),
                          const SizedBox(width: OmiSpacing.xs),
                          Text(
                            '${_showCustomScopes ? 'Hide' : 'Customize'} permissions (${_selectedScopes.length})',
                            style: OmiType.footnote.copyWith(color: OmiColors.textSecondary),
                          ),
                        ],
                      ),
                    ),
                  ),
                  if (_showCustomScopes) ...[
                    const SizedBox(height: OmiSpacing.xs),
                    for (final entry in grouped.entries) ...[
                      Padding(
                        padding: const EdgeInsets.only(top: OmiSpacing.xs, bottom: 2),
                        child: Text(
                          entry.key,
                          style: OmiType.caption.copyWith(
                            color: entry.key.contains('Destructive') ? OmiColors.warning : OmiColors.textSecondary,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                      for (final option in entry.value)
                        CheckboxListTile(
                          dense: true,
                          contentPadding: EdgeInsets.zero,
                          controlAffinity: ListTileControlAffinity.leading,
                          visualDensity: const VisualDensity(horizontal: -4, vertical: -4),
                          value: _selectedScopes.contains(option.scope),
                          onChanged: _isCreating ? null : (val) => _toggleScope(option.scope, val ?? false),
                          title: Text(
                            option.label,
                            style: OmiType.footnote.copyWith(
                              color: option.sensitive ? OmiColors.warning : OmiColors.textPrimary,
                            ),
                          ),
                        ),
                    ],
                  ],
                ],
              ),
            ),
          ),
        ),
      ),
      actions: [
        OmiDialogAction(
          label: context.l10n.cancel,
          onPressed: _isCreating ? null : () => Navigator.of(context).pop(),
        ),
        OmiDialogAction(
          label: _isCreating ? context.l10n.creating : context.l10n.create,
          isDefault: true,
          onPressed: _canCreate ? _createKey : null,
        ),
      ],
    );
  }
}
