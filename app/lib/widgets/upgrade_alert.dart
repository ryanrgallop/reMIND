import 'package:flutter/material.dart';

import 'package:omi/gen/assets.gen.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/l10n_extensions.dart';

class MyUpgrader {
  const MyUpgrader({this.debugLogging = false, this.debugDisplayOnce = false});

  final bool debugLogging;
  final bool debugDisplayOnce;
}

class MyUpgradeAlert extends StatelessWidget {
  const MyUpgradeAlert({
    super.key,
    this.upgrader,
    this.child,
  });

  final MyUpgrader? upgrader;
  final Widget? child;

  @override
  Widget build(BuildContext context) => child ?? const SizedBox.shrink();
}

Future<void> showUpdatePrompt(
  BuildContext context, {
  Key? key,
  required bool required,
  String? releaseNotes,
  required VoidCallback onUpdate,
  required VoidCallback onLater,
}) async {
  final updated = await showOmiSurfaceSheet<bool>(
    context: context,
    isDismissible: !required,
    enableDrag: !required,
    showDragHandle: !required,
    builder: (sheetContext) => PopScope(
      canPop: !required,
      child: OmiSheetScaffold(
        showCloseButton: false,
        padding: EdgeInsets.fromLTRB(OmiSpacing.xl, required ? OmiSpacing.xl : 0, OmiSpacing.xl, OmiSpacing.xs),
        child: UpdatePrompt(
          key: key,
          required: required,
          releaseNotes: releaseNotes,
          onUpdate: required ? onUpdate : () => Navigator.of(sheetContext).pop(true),
          onLater: () => Navigator.of(sheetContext).pop(false),
        ),
      ),
    ),
  );
  if (required) return;
  updated == true ? onUpdate() : onLater();
}

class UpdatePrompt extends StatelessWidget {
  const UpdatePrompt({
    super.key,
    required this.required,
    required this.onUpdate,
    required this.onLater,
    this.releaseNotes,
  });

  final bool required;
  final String? releaseNotes;
  final VoidCallback onUpdate;
  final VoidCallback onLater;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final notes = UpdateWhatsNew.fromReleaseNotes(releaseNotes);
    return SingleChildScrollView(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Center(child: _OmiAppIcon()),
          const SizedBox(height: OmiSpacing.md),
          Semantics(
            header: true,
            child: Text(
              required ? l10n.updateRequiredTitle : l10n.updateAvailableTitle,
              style: OmiType.title3,
              textAlign: TextAlign.center,
            ),
          ),
          const SizedBox(height: OmiSpacing.xs),
          Text(
            required ? l10n.updateRequiredMessage : l10n.updateAvailableMessage,
            style: OmiType.subhead.copyWith(color: OmiColors.textTertiary, height: 1.4),
            textAlign: TextAlign.center,
          ),
          if (notes != null) ...[const SizedBox(height: OmiSpacing.lg), UpdateWhatsNew(notes: notes)],
          const SizedBox(height: OmiSpacing.xl),
          OmiButton(key: const ValueKey('update_now'), label: l10n.update, onPressed: onUpdate, expand: true),
          if (!required) ...[
            const SizedBox(height: OmiSpacing.xxs),
            OmiButton.tertiary(
              key: const ValueKey('update_not_now'),
              label: l10n.notNow,
              onPressed: onLater,
              expand: true,
            ),
          ],
        ],
      ),
    );
  }
}

class _OmiAppIcon extends StatelessWidget {
  const _OmiAppIcon();

  static const double _size = 64;

  @override
  Widget build(BuildContext context) {
    final light = OmiColors.active == OmiPalette.light;
    return ExcludeSemantics(
      child: Container(
        width: _size,
        height: _size,
        padding: const EdgeInsets.all(OmiSpacing.xs),
        decoration: BoxDecoration(
          color: light ? Colors.white : OmiColors.surface2,
          borderRadius: OmiRadius.lgAll,
          border: Border.all(color: OmiColors.textPrimary.withValues(alpha: light ? 0.1 : 0.08), width: 0.5),
        ),
        child: Assets.images.splashIcon.image(color: OmiColors.textPrimary, colorBlendMode: BlendMode.srcIn),
      ),
    );
  }
}

class UpdateWhatsNew extends StatelessWidget {
  const UpdateWhatsNew({super.key, required this.notes});

  final String notes;

  static String? fromReleaseNotes(String? releaseNotes) {
    final lines = (releaseNotes ?? '')
        .split('\n')
        .map((line) => line.trim().replaceFirst(RegExp(r'^[•\-*–]\s*'), '').trim())
        .where((line) => line.isNotEmpty)
        .take(2)
        .toList();
    return lines.isEmpty ? null : lines.join('\n');
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      key: const ValueKey('update_whats_new'),
      padding: const EdgeInsets.symmetric(horizontal: OmiSpacing.md, vertical: OmiSpacing.sm),
      decoration: BoxDecoration(
        color: OmiColors.active == OmiPalette.light ? OmiColors.surface0 : OmiColors.surface2,
        borderRadius: OmiRadius.mdAll,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            context.l10n.whatsNew,
            style: OmiType.footnote.copyWith(fontWeight: FontWeight.w600, color: OmiColors.textTertiary),
          ),
          for (final line in notes.split('\n'))
            Padding(
              padding: const EdgeInsets.only(top: OmiSpacing.xxs),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  ExcludeSemantics(child: Text('•', style: OmiType.subhead)),
                  const SizedBox(width: OmiSpacing.xs),
                  Expanded(child: Text(line, style: OmiType.subhead)),
                ],
              ),
            ),
        ],
      ),
    );
  }
}
