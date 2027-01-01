# reMIND Wear OS Companion

`wear/` is a standalone Wear OS 3-6 (Android 11-16) companion app for **reMIND** that turns a Wear OS watch (Samsung Galaxy Watch 4/5/6/7/Ultra, Pixel Watch, OnePlus Watch) into a voice-activated, flash-buffered recording device alongside or in place of an Omi BLE pendant.

<p align="center">
  <img src="assets/watch-demo.webp" alt="reMIND Wear OS 5 live demo: capture dial, Codec call, callback ring, and wrist approval" width="240" /><br />
  <sub><b>Wear OS 5 Live Demo:</b> Capture dial, Codec voice call, callback ring &amp; wrist approval</sub>
</p>

<table>
  <tr>
    <td align="center" width="25%">
      <img src="assets/watch-home.png" alt="Wear OS home screen with capture dial and agent card" width="170" /><br />
      <sub><b>Home &amp; Capture Dial</b></sub>
    </td>
    <td align="center" width="25%">
      <img src="assets/watch-codec.png" alt="Wear OS Codec hands-free voice call screen" width="170" /><br />
      <sub><b>Wrist Codec (AUTO)</b></sub>
    </td>
    <td align="center" width="25%">
      <img src="assets/watch-ring.png" alt="Wear OS full-screen incoming callback ring" width="170" /><br />
      <sub><b>Callback Ring</b></sub>
    </td>
    <td align="center" width="25%">
      <img src="assets/watch-approval.png" alt="Wear OS wrist approval card" width="170" /><br />
      <sub><b>Wrist Approvals</b></sub>
    </td>
  </tr>
</table>

## Architecture

```text
Watch Mic (16 kHz mono)
  -> Silero VAD v5 (200 ms reads, 1 s lead-in, 30 s quiet tail, 5 min max piece)
  -> Android MediaCodec Opus encoder (24 kbps, 20 ms frames -> audio_wear_opus_fs320_<epoch>.bin)
  -> Local watch flash queue (bounded 512 MB ring, atomic .part -> .bin rename)
  -> Wear OS DataLayer ChannelClient (Bluetooth, zero Wi-Fi locks)
  -> Phone WearAudioSyncService (process-lifetime I/O executor, wakes in background)
  -> POST /v2/sync-local-files (uses phone server URL, TLS/VPN, and single-owner Flutter JWT)
  -> ACK -> watch deletes local chunk
```

### Battery-First Recording Design
- **Silero VAD v5 gate (enabled by default):** Silence is held only in a 1-second rolling RAM lead-in buffer so the first syllable is not clipped, while quiet periods encode zero bytes and keep radios asleep. Toggleable to continuous capture from either Watch or Phone.
- **Rolling partial WakeLock & `START_STICKY`:** `WearRecorderService` renews its partial WakeLock on a 15-minute rolling window every 30 seconds so multi-hour sessions stay alive cleanly while recording.
- **Upload only when charging (optional toggle):** Synced two-way between Watch and Phone via Wear OS `DataClient` (`/remind/config`) so toggles made out of Bluetooth range still reconcile automatically on reconnect. When enabled, chunks accumulate safely on watch flash and drain automatically via Android `WorkManager` (`requiresCharging = true`) with a drain-time partial WakeLock when placed on the charging puck.
- **Resilient capture & `.part` recovery:** `WearRecorderService` recovers from transient `AudioRecord` interruptions (such as calls or assistant triggers), isolates per-piece encoder errors, persists intended recording state across `START_STICKY` restarts, and recovers non-empty `.part` buffers on startup if the watch reboots unexpectedly.
- **Low-battery guard:** Capture pauses cleanly at 10% watch battery when off-charger.
- **Zero persistent BLE audio socket and zero Wi-Fi locks:** Transfers use short Play Services Bluetooth bursts (`ChannelClient`), letting Wear OS keep Wi-Fi off.

### Coexisting Omi Pendant + Wear OS Watch
- Both an Omi BLE pendant and a Wear OS watch stay connected to **reMIND** on your phone at the same time.
- Only one device is the active recording source at a time. The Home capture card labels the active source explicitly (`Watch · Listening`, `Pendant · Listening`, `Pendant · Paused`, `Phone · Recording`), and Omi's suppressed paused card is hidden while Watch owns capture.
- Open **Recording Devices** from the top-left device pill, the Home Watch card, or **Settings -> Recording Devices** to inspect live statuses for Watch, Omi Pendant (`Standby (paused for Watch)` when suppressed), and Phone Microphone together, switch the active source, toggle Watch recording remotely, flip **Upload only when charging** or **Silero VAD**, and drain queued watch chunks.
- Starting recording directly on the watch automatically activates the watch and pauses Omi pendant capture; stopping watch recording resumes Omi automatically when connected.

### Wrist Voice Codec, Approvals & Incoming Callbacks
- Tap the agent card on the watch home screen to open the round-safe **Codec** voice screen (with synced agent portrait thumbnails, rotary/swipe agent switcher, and `FLAG_KEEP_SCREEN_ON` while a turn or ring is active). The built-in **reMIND** assistant is always included in the roster (backed by your server's LLM and local Kokoro TTS), so Codec works out of the box even with zero external agents configured.
- **Hands-Free `AUTO` & Walkie-Talkie `HOLD` modes:** `AUTO` uses on-device Silero VAD v5 for continuous multi-turn voice calls (automatically pausing passive ambient capture via `PassiveRecordingGate` and re-arming the mic after each reply); `HOLD` provides push-to-talk.
- **Background detach & full-screen callback ringing (Phone + Watch):** Tap **RING ME** (or let a slow lookup auto-detach, or let an agent proactively call via `POST /v1/external-agents/{id}/ring` with `speak: true`). The Android phone maintains a lightweight self-hosted SSE stream (`GET /v1/approvals/watch-inbox/stream`) with zero Firebase dependency and immediately wakes both the phone (incoming-call alert with **Answer / Later**) and the watch (full-screen **ANSWER / LATER** screen with ~22 s Codec chime + vibration loop). Answering on either device silences the other, plays the agent's synthesized voice aloud, and arms hands-free `AUTO` voice reply. On Android 14+ (Wear OS 5/6), full-screen wake requires the **Full-screen notifications** permission to remain granted for reMIND (otherwise the OS falls back to a high-priority call notification).
- **Wrist approval cards:** Pending server-side approval requests buzz the watch with **ALLOW** (`allow_once`) and **DENY** actions — never "Always".

## Build & Install Requirements

Google Play Services Wear OS `DataLayer` requires the phone APK and watch APK to share **both**:
1. The exact same `applicationId` (`com.friend.ios.dev` for the default `dev` flavor, or `com.friend.ios` for `prod`).
2. The exact same Android signing certificate (`key.properties`).

### Option 1: Unified GitHub Actions Build (Recommended)

Run `.github/workflows/build-android.yml` with `build_wear: true` (default). The workflow builds both `remind-android-release-arm64.apk` and `remind-wear-release.apk` using the same signing keystore (either your configured GitHub Secrets or a shared per-run keystore) and enforces `applicationId` + `apksigner` SHA-256 certificate parity before uploading artifacts.

### Option 2: Local Build

```bash
# Build and sign the watch APK with the same keystore as your phone APK
./scripts/build-wear.sh --key-props /path/to/key.properties

# Verify both APKs share the exact same package ID and SHA-256 signing certificate
apksigner verify --print-certs dist/omi-selfhost-dev-release.apk | grep "SHA-256 digest"
apksigner verify --print-certs dist/remind-wear-release.apk | grep "SHA-256 digest"

# Install over Wireless ADB (enable Developer options -> Wireless debugging on the watch)
adb pair <watch-ip>:<pair-port> <6-digit-code>
adb connect <watch-ip>:<debug-port>
adb install -r dist/remind-wear-release.apk
```

*Phone-only sideload (no PC):* You can also push `remind-wear-release.apk` directly from your Android phone over Wireless Debugging using **Wear Installer 2** or **Bugjaeger**.

### Galaxy Watch Ultra Quick Button Setup
`reMIND` registers as a launcher app, Wear OS Tile, and `ASSIST`/`VOICE_ASSIST` target. On Samsung Galaxy Watch Ultra, map the orange Quick Button under **Settings -> Buttons and gestures -> Quick button -> Open app -> reMIND** (or add the `reMIND` Tile next to your watch face).

## Troubleshooting

- **Phone shows "Not connected" even though the watch is paired:** Verify both APKs have identical `applicationId` and signing certificate SHA-256 digests (`apksigner verify --print-certs`), and confirm the watch and phone are connected in the Galaxy Wearable / Wear OS companion app.
- **Starting from the phone on Wear OS 5/6 (Android 14–16):** Android blocks background apps from opening a microphone foreground service directly. When you tap **Start Watch Recording** on your phone while the watch screen is off, the watch pops a high-priority **Tap to start reMIND** notification (and keeps your Omi pendant running until the watch confirms recording started). Tapping the notification, opening the watch app, using the `reMIND` Tile, or pressing a mapped Quick Button opens the mic immediately.
- **Wireless ADB disconnects:** Wear OS disables Wireless Debugging automatically when the watch leaves Wi-Fi. Re-enable **Developer options -> Wireless debugging** on the watch when sideloading updates.

## Attribution
- Silero VAD (`wear/app/src/main/assets/vad/silero_vad.onnx`): MIT License (`silero-LICENSE.txt`).
- VAD-gated piece recording state machine (`PiecesStateMachine`) and oldest-first bounded upload queue (`WearChunkQueue`) design inspired by [Bitty](https://github.com/avilabss/bitty.cool) (MIT License).
