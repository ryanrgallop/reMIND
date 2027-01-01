from pathlib import Path

home_dir = Path("app", "lib", "pages", "home")

deep_links = home_dir / "home_deep_links.dart"
text = deep_links.read_text(encoding="utf-8")
assert "import 'package:omi/services/auth_service.dart';" not in text
text = text.replace("import 'package:firebase_auth/firebase_auth.dart';\n", "", 1)
text = text.replace(
    "import 'package:omi/env/env.dart';",
    "import 'package:omi/env/env.dart';\nimport 'package:omi/services/auth_service.dart';",
    1,
)
assert text.count("FirebaseAuth.instance.currentUser?.uid") == 6
text = text.replace("FirebaseAuth.instance.currentUser?.uid", "AuthService.instance.currentUid")
deep_links.write_text(text, encoding="utf-8")

item_list = home_dir / "item_list_sheet.dart"
item_text = item_list.read_text(encoding="utf-8")
assert "import 'package:omi/services/auth_service.dart';" not in item_text
item_text = item_text.replace("import 'package:firebase_auth/firebase_auth.dart';\n", "", 1)
item_text = item_text.replace(
    "import 'package:omi/env/env.dart';",
    "import 'package:omi/env/env.dart';\nimport 'package:omi/services/auth_service.dart';",
    1,
)
assert item_text.count("FirebaseAuth.instance.currentUser?.uid") == 2
item_text = item_text.replace("FirebaseAuth.instance.currentUser?.uid", "AuthService.instance.currentUid")
item_list.write_text(item_text, encoding="utf-8")

edit_receipt = Path("app", "lib", "pages", "chat", "widgets", "content_blocks", "edit_receipt_block.dart")
receipt_text = edit_receipt.read_text(encoding="utf-8")
assert "import 'package:omi/services/auth_service.dart';" not in receipt_text
receipt_text = receipt_text.replace(
    "import 'package:omi/env/env.dart';",
    "import 'package:omi/env/env.dart';\nimport 'package:omi/services/auth_service.dart';",
    1,
)
assert receipt_text.count("FirebaseAuth.instance.currentUser?.uid") == 2
receipt_text = receipt_text.replace("FirebaseAuth.instance.currentUser?.uid", "AuthService.instance.currentUid")
edit_receipt.write_text(receipt_text, encoding="utf-8")

home_page = home_dir / "page.dart"
home_text = home_page.read_text(encoding="utf-8")
assert "import 'package:omi/ui/selfhost/remind_brand.dart';" not in home_text
home_text = home_text.replace("import 'package:upgrader/upgrader.dart';\n", "", 1)
home_text = home_text.replace(
    "      dialogStyle: Platform.isIOS ? UpgradeDialogStyle.cupertino : UpgradeDialogStyle.material,\n",
    "",
    1,
)
home_text = home_text.replace(
    "import 'package:omi/backend/preferences.dart';",
    "import 'package:omi/backend/preferences.dart';\nimport 'package:omi/env/env.dart';\nimport 'package:omi/ui/selfhost/remind_brand.dart';",
    1,
)
old_stack = """              child: Scaffold(
                backgroundColor: OmiColors.surface0,
                resizeToAvoidBottomInset: false,
                appBar: _buildAppBar(context, onHome),
                body: GestureDetector(
                  onTap: () => primaryFocus?.unfocus(),
                  child: Stack(
                    children: [
                      Column(
                        children: [
                          HomeTabSwitcher(
                            trailing: onHome ? null : _buildTasksActions(context),"""
new_stack = """              child: Scaffold(
                backgroundColor: OmiColors.surface0,
                extendBodyBehindAppBar: Env.selfhosted,
                resizeToAvoidBottomInset: false,
                appBar: _buildAppBar(context, onHome),
                body: GestureDetector(
                  onTap: () => primaryFocus?.unfocus(),
                  child: Stack(
                    children: [
                      if (Env.selfhosted)
                        Positioned(
                          top: 0,
                          left: 0,
                          right: 0,
                          height: MediaQuery.paddingOf(context).top + kToolbarHeight + 132,
                          child: const RemindTopSheen(),
                        ),
                      Padding(
                        padding: Env.selfhosted
                            ? EdgeInsets.only(top: MediaQuery.paddingOf(context).top + kToolbarHeight)
                            : EdgeInsets.zero,
                        child: Column(
                          children: [
                          HomeTabSwitcher(
                            trailing: onHome
                                ? (Env.selfhosted ? const RemindServerStatusPill() : null)
                                : _buildTasksActions(context),"""
assert old_stack in home_text
home_text = home_text.replace(old_stack, new_stack, 1)

old_close = """                          Expanded(
                            child: IndexedStack(index: selectedIndex, children: _buildPages(selectedIndex)),
                          ),
                        ],
                      ),"""
new_close = """                          Expanded(
                            child: IndexedStack(index: selectedIndex, children: _buildPages(selectedIndex)),
                          ),
                        ],
                      ),
                      ),"""
assert old_close in home_text
home_text = home_text.replace(old_close, new_close, 1)

old_appbar = """    return AppBar(
      automaticallyImplyLeading: false,
      backgroundColor: Theme.of(context).colorScheme.surface,"""
new_appbar = """    return AppBar(
      automaticallyImplyLeading: false,
      backgroundColor: Env.selfhosted ? Colors.transparent : Theme.of(context).colorScheme.surface,"""
assert old_appbar in home_text
home_text = home_text.replace(old_appbar, new_appbar, 1)

assert "import 'package:omi/services/integrations/device_calendar_service.dart';" not in home_text
home_text = home_text.replace(
    "import 'package:omi/services/integrations/apple_reminders_sync_service.dart';",
    "import 'package:omi/providers/wear_device_provider.dart';\nimport 'package:omi/services/integrations/apple_reminders_sync_service.dart';\nimport 'package:omi/services/integrations/device_calendar_service.dart';",
    1,
)
old_init_sync = """      if (mounted) {
        context.read<DeviceProvider>().initiateConnection('HomePageWrapper', boundDeviceOnly: true);
      }"""
new_init_sync = """      if (mounted) {
        context.read<DeviceProvider>().initiateConnection('HomePageWrapper', boundDeviceOnly: true);
        unawaited(context.read<WearDeviceProvider>().syncAuthContext());
        unawaited(context.read<WearDeviceProvider>().refreshStatus());
      }
      unawaited(DeviceCalendarService().syncIfDue());"""
assert old_init_sync in home_text
home_text = home_text.replace(old_init_sync, new_init_sync, 1)

old_resume_sync = """        if (taskProvider.selectedApp == TaskIntegrationApp.appleReminders) {
          AppleRemindersSyncService().syncOnForegroundResume().then((_) {
            if (mounted) {
              Provider.of<ActionItemsProvider>(context, listen: false).forceRefreshActionItems();
            }
          });
        }
      }"""
new_resume_sync = """        if (taskProvider.selectedApp == TaskIntegrationApp.appleReminders) {
          AppleRemindersSyncService().syncOnForegroundResume().then((_) {
            if (mounted) {
              Provider.of<ActionItemsProvider>(context, listen: false).forceRefreshActionItems();
            }
          });
        }
      }
      if (mounted) {
        unawaited(context.read<WearDeviceProvider>().syncAuthContext());
        unawaited(context.read<WearDeviceProvider>().refreshStatus());
      }
      unawaited(DeviceCalendarService().syncIfDue());"""
assert old_resume_sync in home_text
home_text = home_text.replace(old_resume_sync, new_resume_sync, 1)
home_page.write_text(home_text, encoding="utf-8")

battery_widget = home_dir / "widgets" / "battery_info_widget.dart"
battery_text = battery_widget.read_text(encoding="utf-8")
assert "import 'package:omi/ui/selfhost/remind_brand.dart';" not in battery_text
battery_text = battery_text.replace(
    "import 'package:omi/backend/preferences.dart';",
    "import 'package:omi/backend/preferences.dart';\nimport 'package:omi/env/env.dart';\nimport 'package:omi/providers/wear_device_provider.dart';\nimport 'package:omi/ui/selfhost/remind_brand.dart';\nimport 'package:omi/ui/selfhost/wear_device_sheet.dart';",
    1,
)

old_pill_build = """          builder: (context, data, child) {
            final (batteryLevel, connectedDevice, pairedDevice, isConnecting, isCharging) = data;
            final l10n = context.l10n;
            if (connectedDevice != null) {"""
new_pill_build = """          builder: (context, data, child) {
            final (batteryLevel, connectedDevice, pairedDevice, isConnecting, isCharging) = data;
            final wear = context.watch<WearDeviceProvider>();
            final l10n = context.l10n;
            final showWatchActivePill = Env.selfhosted &&
                wear.isConnected &&
                (wear.isRecording ||
                    wear.activeDevice == ActiveRecordingDevice.wear ||
                    connectedDevice == null);
            if (showWatchActivePill) {
              final hasBat = wear.batteryPercent >= 0;
              final watchLabel = wear.isRecording
                  ? (hasBat ? 'REC · ${wear.batteryPercent}%' : 'Watch REC')
                  : (hasBat ? 'Watch · ${wear.batteryPercent}%' : 'Watch');
              return _DevicePill(
                semanticsLabel: '${wear.watchName}, $watchLabel',
                onTap: () {
                  OmiHaptics.selection();
                  showRecordingDevicesSheet(context, onOpenOmiDevice: () => routeToPage(context, const ConnectedDevice()));
                },
                children: [
                  Icon(
                    Icons.watch_rounded,
                    size: 16,
                    color: wear.isRecording ? OmiColors.hermes : OmiColors.cyber,
                  ),
                  const SizedBox(width: 6.0),
                  if (wear.isRecording) ...[
                    Container(
                      width: 7,
                      height: 7,
                      decoration: BoxDecoration(color: OmiColors.hermes, shape: BoxShape.circle),
                    ),
                    const SizedBox(width: 4.0),
                  ],
                  Text(
                    watchLabel,
                    style: OmiType.caption.copyWith(
                      fontSize: 12,
                      fontWeight: FontWeight.bold,
                      color: wear.isRecording ? OmiColors.hermes : OmiColors.textPrimary,
                    ),
                  ),
                  if (connectedDevice != null) ...[
                    const SizedBox(width: 6.0),
                    Icon(Icons.bluetooth_audio_rounded, size: 13, color: OmiColors.textSecondary),
                  ],
                ],
              );
            }
            if (connectedDevice != null) {"""
assert old_pill_build in battery_text
battery_text = battery_text.replace(old_pill_build, new_pill_build, 1)

old_battery_state = """class _BatteryInfoWidgetState extends State<BatteryInfoWidget> {
  @override
  Widget build(BuildContext context) {"""
new_battery_state = """class _BatteryInfoWidgetState extends State<BatteryInfoWidget> {
  @override
  void initState() {
    super.initState();
    registerDefaultOpenOmiDevice((ctx) => routeToPage(ctx, const ConnectedDevice()));
  }

  @override
  Widget build(BuildContext context) {"""
assert old_battery_state in battery_text
battery_text = battery_text.replace(old_battery_state, new_battery_state, 1)

old_omi_tap = """              final batteryPill = _DevicePill(
                semanticsLabel: semantics,
                onTap: () {
                  OmiHaptics.selection();
                  routeToPage(context, const ConnectedDevice());
                  PlatformManager.instance.analytics.batteryIndicatorClicked();
                },"""
new_omi_tap = """              final batteryPill = _DevicePill(
                semanticsLabel: semantics,
                onTap: () {
                  OmiHaptics.selection();
                  if (Env.selfhosted) {
                    showRecordingDevicesSheet(context, onOpenOmiDevice: () => routeToPage(context, const ConnectedDevice()));
                  } else {
                    routeToPage(context, const ConnectedDevice());
                  }
                  PlatformManager.instance.analytics.batteryIndicatorClicked();
                },"""
assert old_omi_tap in battery_text
battery_text = battery_text.replace(old_omi_tap, new_omi_tap, 1)

old_paired_tap = """              return _DevicePill(
                semanticsLabel: '${pairedDevice.name}, $status',
                onTap: () async {
                  OmiHaptics.selection();
                  await routeToPage(context, const ConnectedDevice());
                },"""
new_paired_tap = """              return _DevicePill(
                semanticsLabel: '${pairedDevice.name}, $status',
                onTap: () async {
                  OmiHaptics.selection();
                  if (Env.selfhosted) {
                    await showRecordingDevicesSheet(
                      context,
                      onOpenOmiDevice: () => routeToPage(context, const ConnectedDevice()),
                    );
                  } else {
                    await routeToPage(context, const ConnectedDevice());
                  }
                },"""
assert old_paired_tap in battery_text
battery_text = battery_text.replace(old_paired_tap, new_paired_tap, 1)

old_connect_tap = """              return _DevicePill(
                semanticsLabel: label,
                onTap: () async {
                  OmiHaptics.selection();
                  if (SharedPreferencesUtil().btDevice.id.isEmpty) {
                    routeToPage(context, const ConnectDevicePage());
                    PlatformManager.instance.analytics.connectFriendClicked();
                  } else {
                    await routeToPage(context, const ConnectedDevice());
                  }
                },"""
new_connect_tap = """              return _DevicePill(
                semanticsLabel: label,
                onTap: () async {
                  OmiHaptics.selection();
                  if (Env.selfhosted) {
                    await showRecordingDevicesSheet(
                      context,
                      onOpenOmiDevice: () => routeToPage(context, const ConnectedDevice()),
                    );
                  } else if (SharedPreferencesUtil().btDevice.id.isEmpty) {
                    routeToPage(context, const ConnectDevicePage());
                    PlatformManager.instance.analytics.connectFriendClicked();
                  } else {
                    await routeToPage(context, const ConnectedDevice());
                  }
                },"""
assert old_connect_tap in battery_text
battery_text = battery_text.replace(old_connect_tap, new_connect_tap, 1)

old_omi_bat_end = """                      '$batteryLevel%',
                      style: OmiType.caption.copyWith(
                        fontSize: 12,
                        fontWeight: FontWeight.bold,
                        color: low ? OmiColors.danger : OmiColors.textPrimary,
                      ),
                    ),
                  ],
                ],"""
new_omi_bat_end = """                      '$batteryLevel%',
                      style: OmiType.caption.copyWith(
                        fontSize: 12,
                        fontWeight: FontWeight.bold,
                        color: low ? OmiColors.danger : OmiColors.textPrimary,
                      ),
                    ),
                  ],
                  if (Env.selfhosted && wear.isConnected) ...[
                    const SizedBox(width: 6.0),
                    Icon(Icons.watch_rounded, size: 13, color: OmiColors.cyber),
                  ],
                ],"""
assert old_omi_bat_end in battery_text
battery_text = battery_text.replace(old_omi_bat_end, new_omi_bat_end, 1)

old_btn_state = """        final isRecording = captureProvider.recordingState == RecordingState.record || captureProvider.isPhoneMicPaused;
        final isInitialising = captureProvider.recordingState == RecordingState.initialising;
        // The options sheet only adds a phone call; with calls hidden there is nothing else to offer.
        final canShowOptions = PhoneCallsFeature.visible && !isRecording && !isInitialising;"""
new_btn_state = """        final wear = context.watch<WearDeviceProvider>();
        final watchOwnsButton = Env.selfhosted &&
            wear.isConnected &&
            (wear.isRecording || wear.activeDevice == ActiveRecordingDevice.wear);
        final isRecording = watchOwnsButton
            ? wear.isRecording
            : (captureProvider.recordingState == RecordingState.record || captureProvider.isPhoneMicPaused);
        final isInitialising = !watchOwnsButton && captureProvider.recordingState == RecordingState.initialising;
        // The options sheet only adds a phone call; with calls hidden there is nothing else to offer.
        final canShowOptions = !watchOwnsButton && PhoneCallsFeature.visible && !isRecording && !isInitialising;"""
assert old_btn_state in battery_text
battery_text = battery_text.replace(old_btn_state, new_btn_state, 1)

old_btn_tap = """          onTap: isInitialising ? null : () => _startRecording(context),
          onLongPress: canShowOptions ? () => _showRecordOptions(context) : null,
          onLongPressHint: canShowOptions ? l10n.moreOptions : null,
          excludeSemantics: true,
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: () => _startRecording(context),"""
new_btn_tap = """          onTap: isInitialising
              ? null
              : () => watchOwnsButton ? wear.toggleWatchRecording() : _startRecording(context),
          onLongPress: canShowOptions ? () => _showRecordOptions(context) : null,
          onLongPressHint: canShowOptions ? l10n.moreOptions : null,
          excludeSemantics: true,
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: () => watchOwnsButton ? wear.toggleWatchRecording() : _startRecording(context),"""
assert old_btn_tap in battery_text
battery_text = battery_text.replace(old_btn_tap, new_btn_tap, 1)
old_logo = """                  // The asset is white; tint it so it shows on the light pill too.
                  Image.asset(Assets.images.logoTransparent.path, width: 16, height: 16, color: OmiColors.textPrimary),"""
new_logo = """                  if (Env.selfhosted)
                    const RemindBrandMark(size: 18)
                  else
                    // The asset is white; tint it so it shows on the light pill too.
                    Image.asset(Assets.images.logoTransparent.path, width: 16, height: 16, color: OmiColors.textPrimary),"""
assert old_logo in battery_text
battery_text = battery_text.replace(old_logo, new_logo, 1)

old_record = """            child: Container(
              width: 62,
              height: 62,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                color: OmiColors.surface1,
                shape: BoxShape.circle,
                border: Border.all(color: OmiColors.border, width: 1),
              ),
              child: isRecording
                  ? Container(
                      width: 18,
                      height: 18,
                      decoration: BoxDecoration(
                        color: OmiColors.textPrimary,
                        borderRadius: _stopGlyphRadius,
                      ),
                    )
                  : isInitialising
                      ? const OmiSpinner(size: OmiSpinnerSize.small)
                      : Container(
                          width: 20,
                          height: 20,
                          decoration: BoxDecoration(color: OmiColors.textPrimary, shape: BoxShape.circle),
                        ),
            ),"""
new_record = """            child: Container(
              width: 62,
              height: 62,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                color: OmiColors.surface1,
                shape: BoxShape.circle,
                border: Border.all(
                  color: Env.selfhosted ? OmiColors.hermes : OmiColors.border,
                  width: Env.selfhosted ? 1.6 : 1,
                ),
                boxShadow: Env.selfhosted
                    ? [BoxShadow(color: OmiColors.hermes.withValues(alpha: 0.35), blurRadius: 14, spreadRadius: 0)]
                    : null,
              ),
              child: isRecording
                  ? Container(
                      width: 18,
                      height: 18,
                      decoration: BoxDecoration(
                        color: Env.selfhosted ? OmiColors.hermes : OmiColors.textPrimary,
                        borderRadius: _stopGlyphRadius,
                      ),
                    )
                  : isInitialising
                      ? const OmiSpinner(size: OmiSpinnerSize.small)
                      : Container(
                          width: 20,
                          height: 20,
                          decoration: BoxDecoration(
                            color: Env.selfhosted ? OmiColors.hermes : OmiColors.textPrimary,
                            shape: BoxShape.circle,
                          ),
                        ),
            ),"""
assert old_record in battery_text
battery_text = battery_text.replace(old_record, new_record, 1)
battery_widget.write_text(battery_text, encoding="utf-8")
