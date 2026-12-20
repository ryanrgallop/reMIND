# reMIND Wear OS Companion

`wear/` is a standalone Wear OS 3–6 (Android 11–16) companion app for `reMIND` that turns any Wear OS watch (Samsung Galaxy Watch 4/5/6/7/Ultra, Pixel Watch, OnePlus Watch) into a voice-activated, flash-buffered recording device alongside or in place of an Omi BLE pendant.

## Architecture

```text
Watch Mic (16 kHz mono)
  -> Silero VAD v5 (200 ms reads, 1 s lead-in, 30 s quiet tail, 5 min max piece)
  -> Android MediaCodec Opus encoder (24 kbps, 20 ms frames -> audio_wear_opus_fs320_<epoch>.bin)
  -> Local watch flash queue (bounded 512 MB ring, atomic .part -> .bin rename)
  -> Wear OS DataLayer ChannelClient (Bluetooth, zero Wi-Fi locks)
  -> Phone WearAudioSyncService (wakes in background)
  -> POST /v2/sync-local-files (uses phone server URL, TLS/VPN, and native JWT)
  -> ACK -> watch deletes local chunk
```

### Battery-First Recording Design
- **Silero VAD v5 gate (enabled by default):** Inspired by [Bitty](https://github.com/avilabss/bitty.cool) (MIT), silence is held only in a 1-second rolling RAM lead-in buffer so the first syllable is never clipped, while quiet hours encode zero bytes and wake zero radios. Toggleable to continuous capture from either Watch or Phone.
- **Upload only when charging (optional toggle):** Synced two-way between Watch and Phone. When enabled, chunks accumulate safely on watch flash and drain automatically when the watch is placed on its charging puck (`ACTION_POWER_CONNECTED`).
- **Low-battery guard:** Capture pauses cleanly at 10% watch battery when off-charger.
- **Zero persistent BLE audio socket & zero Wi-Fi locks:** Transfers use short Play Services Bluetooth bursts (`ChannelClient`), letting Wear OS keep Wi-Fi asleep.

### Coexisting Omi Pendant + Wear OS Watch
- Both an Omi BLE pendant and a Wear OS watch stay connected to `reMIND` on your phone at the same time.
- Only one device is the **active** recording source at a time. The top-left device pill on `reMIND` Home shows which device is active (and glows orange with a `REC` badge when the watch is recording).
- Tapping the pill opens the **Recording Devices** switcher to change the active device, toggle Watch recording remotely, flip **Upload only when charging** or **Silero VAD**, and drain queued watch chunks.
- Starting recording directly on the watch automatically marks the watch active and pauses Omi pendant capture so conversations are not duplicated.

## Build & Install Requirements

Google Play Services Wear OS `DataLayer` requires the phone APK and watch APK to share **both**:
1. The exact same `applicationId` (`com.friend.ios.dev` for the default `dev` flavor, or `com.friend.ios` for `prod`).
2. The exact same Android signing keystore (`key.properties`).

```bash
# Build and sign the watch APK with the same keystore as your phone APK
./scripts/build-wear.sh --key-props /path/to/key.properties

# Install over Wireless ADB (enable Developer options -> Wireless debugging on the watch)
adb pair <watch-ip>:<pair-port> <6-digit-code>
adb connect <watch-ip>:<debug-port>
adb install -r dist/remind-wear-release.apk
```

### Galaxy Watch Ultra Quick Button Setup
`reMIND Wear` registers as a launcher app, Wear OS Tile, and `ASSIST`/`VOICE_ASSIST` target. On Samsung Galaxy Watch Ultra, you can map the orange Quick Button under **Settings → Buttons and gestures → Quick button → Open app → reMIND** (or add the `reMIND` Tile next to your watch face).

## Attribution
- Silero VAD (`wear/app/src/main/assets/vad/silero_vad.onnx`): MIT License (`silero-LICENSE.txt`).
- VAD-gated piece recording state machine (`PiecesStateMachine`) and oldest-first bounded upload queue (`WearChunkQueue`) design inspired by [Bitty](https://github.com/avilabss/bitty.cool) (MIT License).
