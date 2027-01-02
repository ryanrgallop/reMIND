import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import 'package:omi/pages/capture/connect.dart';
import 'package:omi/providers/capture_provider.dart';
import 'package:omi/providers/device_provider.dart';
import 'package:omi/providers/wear_device_provider.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/enums.dart';
import 'package:omi/utils/other/temp.dart';

void Function(BuildContext context)? _defaultOpenOmiDevice;

void registerDefaultOpenOmiDevice(void Function(BuildContext context) opener) {
  _defaultOpenOmiDevice = opener;
}

Future<void> showRecordingDevicesSheet(
  BuildContext context, {
  VoidCallback? onOpenOmiDevice,
}) async {
  unawaited(context.read<WearDeviceProvider>().refreshStatus());
  final openOmi = onOpenOmiDevice ?? () => _defaultOpenOmiDevice?.call(context);
  await showOmiSheet<void>(
    context: context,
    title: 'Recording Devices',
    builder: (sheetContext) => _RecordingDevicesSheetBody(onOpenOmiDevice: openOmi),
  );
}

class _RecordingDevicesSheetBody extends StatelessWidget {
  const _RecordingDevicesSheetBody({required this.onOpenOmiDevice});

  final VoidCallback onOpenOmiDevice;

  @override
  Widget build(BuildContext context) {
    final deviceProvider = context.watch<DeviceProvider>();
    final captureProvider = context.watch<CaptureProvider>();
    final wear = context.watch<WearDeviceProvider>();

    final omiConnected = deviceProvider.connectedDevice != null;
    final omiName = deviceProvider.connectedDevice?.name ??
        deviceProvider.pairedDevice?.name ??
        'Omi Pendant';
    final omiBattery = deviceProvider.batteryLevel;

    final phoneRecording = captureProvider.recordingState == RecordingState.record ||
        captureProvider.recordingState == RecordingState.initialising ||
        captureProvider.isPhoneMicPaused;
    final phoneSelected = phoneRecording || wear.activeDevice == ActiveRecordingDevice.phone;
    final watchActive = !phoneSelected &&
        wear.isConnected &&
        (wear.activeDevice == ActiveRecordingDevice.wear || !omiConnected);
    final omiActive = !phoneSelected && omiConnected && !watchActive;
    final connectedCount = (wear.isConnected ? 1 : 0) + (omiConnected ? 1 : 0);

    final String omiSubtitle;
    if (omiConnected) {
      final bat = omiBattery > 0 ? ' · $omiBattery%' : '';
      if (wear.isSuppressingOmi) {
        omiSubtitle = 'Standby (paused for Watch)$bat';
      } else if (captureProvider.isPaused && captureProvider.recordingState == RecordingState.pause) {
        omiSubtitle = 'Paused$bat';
      } else if (omiActive) {
        omiSubtitle = 'Listening$bat';
      } else {
        omiSubtitle = 'Connected$bat';
      }
    } else if (deviceProvider.pairedDevice != null) {
      omiSubtitle = deviceProvider.isConnecting ? 'Connecting…' : 'Paired · Disconnected · tap to connect';
    } else {
      omiSubtitle = 'Not paired · tap to pair';
    }

    return SingleChildScrollView(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.only(left: 4, right: 4, bottom: OmiSpacing.sm),
            child: Text(
              connectedCount == 2
                  ? 'Both wearables connected · 1 active recorder'
                  : connectedCount == 1
                      ? '1 wearable connected · tap another device to connect or switch'
                      : 'All capture devices and live statuses',
              style: OmiType.caption.copyWith(color: OmiColors.textSecondary),
            ),
          ),
          OmiSettingsGroup(
            children: [
              _DeviceRow(
                icon: Icons.watch_rounded,
                title: wear.watchName,
                subtitle: wear.isConnected
                    ? _watchSubtitle(wear, active: watchActive)
                    : 'Not connected · open reMIND on watch, tap to refresh',
                isActive: watchActive,
                isRecording: wear.isRecording,
                onTap: () {
                  OmiHaptics.selection();
                  if (wear.isConnected) {
                    if (phoneRecording) {
                      unawaited(captureProvider.finishCapture());
                    }
                    unawaited(wear.selectActiveDevice(ActiveRecordingDevice.wear));
                  } else {
                    unawaited(wear.refreshStatus());
                  }
                },
              ),
              _DeviceRow(
                icon: Icons.bluetooth_audio_rounded,
                title: omiName,
                subtitle: omiSubtitle,
                isActive: omiActive,
                isRecording: omiActive && !captureProvider.isPaused,
                onTap: () {
                  OmiHaptics.selection();
                  if (omiConnected) {
                    if (phoneRecording) {
                      unawaited(captureProvider.finishCapture());
                    }
                    unawaited(wear.selectActiveDevice(ActiveRecordingDevice.omi));
                  } else {
                    Navigator.pop(context);
                    if (deviceProvider.pairedDevice != null) {
                      onOpenOmiDevice();
                    } else {
                      routeToPage(context, const ConnectDevicePage());
                    }
                  }
                },
              ),
              _DeviceRow(
                icon: Icons.phone_android_rounded,
                title: 'Phone Microphone',
                subtitle: phoneRecording
                    ? (captureProvider.isPhoneMicPaused ? 'Paused' : 'Recording')
                    : (phoneSelected ? 'Selected · tap Start or Home record button' : 'Ready · tap to select'),
                isActive: phoneSelected,
                isRecording: phoneRecording && !captureProvider.isPhoneMicPaused,
                onTap: () {
                  OmiHaptics.selection();
                  unawaited(wear.selectActiveDevice(ActiveRecordingDevice.phone));
                },
              ),
            ],
          ),
          if (wear.lastError != null) ...[
            const SizedBox(height: OmiSpacing.sm),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
              decoration: BoxDecoration(
                color: OmiColors.hermes.withValues(alpha: 0.14),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: OmiColors.hermes.withValues(alpha: 0.55)),
              ),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Icon(Icons.info_outline_rounded, size: 18, color: OmiColors.hermes),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      wear.lastError!,
                      style: OmiType.caption.copyWith(color: OmiColors.textPrimary),
                    ),
                  ),
                ],
              ),
            ),
          ],
          if (phoneSelected) ...[
            const SizedBox(height: OmiSpacing.md),
            OmiButton(
              label: phoneRecording ? 'Stop Phone Recording' : 'Start Phone Recording',
              icon: phoneRecording ? Icons.stop_rounded : Icons.fiber_manual_record_rounded,
              expand: true,
              onPressed: captureProvider.recordingState == RecordingState.initialising
                  ? null
                  : () {
                      OmiHaptics.medium();
                      if (phoneRecording) {
                        unawaited(captureProvider.finishCapture());
                      } else {
                        unawaited(captureProvider.streamRecording());
                      }
                    },
            ),
          ],
          if (wear.isConnected) ...[
            if (!phoneSelected) ...[
              const SizedBox(height: OmiSpacing.md),
              OmiButton(
                label: wear.isRecording
                    ? 'Stop Watch Recording'
                    : (wear.isStartingWatch ? 'Waiting for Watch…' : 'Start Watch Recording'),
                icon: wear.isRecording ? Icons.stop_rounded : Icons.fiber_manual_record_rounded,
                expand: true,
                onPressed: wear.isStartingWatch
                    ? null
                    : () {
                        OmiHaptics.medium();
                        unawaited(wear.toggleWatchRecording());
                      },
              ),
            ],
            const SizedBox(height: OmiSpacing.md),
            OmiSettingsGroup(
              children: [
                OmiSettingsRow.toggle(
                  leading: const Icon(Icons.battery_charging_full_rounded),
                  title: 'Upload only when charging',
                  subtitle: wear.configPendingSync
                      ? 'Saved — will sync to watch when in Bluetooth range'
                      : 'Hold watch recordings on flash until placed on the charging puck',
                  value: wear.uploadOnlyOnCharger,
                  onChanged: (v) => unawaited(wear.setUploadOnlyOnCharger(v)),
                ),
                OmiSettingsRow.toggle(
                  leading: const Icon(Icons.graphic_eq_rounded),
                  title: 'Silero VAD battery saver',
                  subtitle: 'Encode and sync only when speech is detected on the watch',
                  value: wear.vadEnabled,
                  onChanged: (v) => unawaited(wear.setVadEnabled(v)),
                ),
                OmiSettingsRow(
                  leading: const Icon(Icons.sync_rounded),
                  title: wear.queuedChunks > 0 ? 'Sync watch buffer (${wear.queuedChunks})' : 'Watch buffer synced',
                  subtitle: wear.isSyncing
                      ? 'Transferring over Bluetooth...'
                      : (wear.pendingInboxCount > 0 && wear.watchQueuedChunks == 0
                          ? '${wear.pendingInboxCount} on phone · waiting to upload'
                          : 'Tap to drain queued chunks now'),
                  onTap: wear.isSyncing ? null : () => unawaited(wear.syncWatchNow()),
                ),
              ],
            ),
          ],
          if (omiConnected || deviceProvider.pairedDevice != null) ...[
            const SizedBox(height: OmiSpacing.sm),
            OmiButton.tertiary(
              label: 'Omi Pendant Settings',
              onPressed: () {
                Navigator.pop(context);
                onOpenOmiDevice();
              },
            ),
          ],
          const SizedBox(height: OmiSpacing.sm),
        ],
      ),
    );
  }

  static String _watchSubtitle(WearDeviceProvider wear, {required bool active}) {
    final parts = <String>[];
    if (wear.isRecording) {
      parts.add(wear.voiceDetected ? 'Recording · Voice' : (wear.vadEnabled ? 'Listening (VAD)' : 'Recording'));
    } else if (active) {
      parts.add('Connected · Ready');
    } else {
      parts.add('Connected · Standby');
    }
    if (wear.batteryPercent >= 0) {
      parts.add(wear.isCharging ? '${wear.batteryPercent}% charging' : '${wear.batteryPercent}%');
    }
    if (wear.queuedChunks > 0) {
      parts.add('${wear.queuedChunks} queued');
    }
    return parts.join(' · ');
  }
}

class _DeviceRow extends StatelessWidget {
  const _DeviceRow({
    required this.icon,
    required this.title,
    required this.subtitle,
    required this.isActive,
    required this.isRecording,
    required this.onTap,
  });

  final IconData icon;
  final String title;
  final String subtitle;
  final bool isActive;
  final bool isRecording;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    return OmiSettingsRow(
      leading: Icon(
        icon,
        color: isRecording
            ? OmiColors.hermes
            : (isActive ? OmiColors.cyber : OmiColors.textSecondary),
      ),
      title: title,
      subtitle: subtitle,
      trailing: isActive
          ? Container(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
              decoration: BoxDecoration(
                color: (isRecording ? OmiColors.hermes : OmiColors.cyber).withValues(alpha: 0.18),
                borderRadius: OmiRadius.pillAll,
                border: Border.all(
                  color: isRecording ? OmiColors.hermes : OmiColors.cyber,
                  width: 1,
                ),
              ),
              child: Text(
                isRecording ? 'REC' : 'ACTIVE',
                style: OmiType.caption.copyWith(
                  fontSize: 10,
                  fontWeight: FontWeight.bold,
                  color: isRecording ? OmiColors.hermes : OmiColors.cyber,
                ),
              ),
            )
          : null,
      onTap: onTap,
    );
  }
}
