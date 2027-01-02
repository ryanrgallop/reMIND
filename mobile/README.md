# Android & Wear OS APK Builder (`reMIND`)

Builds sideloadable Android phone APKs (`mobile/`) inside Docker with no local Flutter or Android SDK required, plus the companion Wear OS watch APK (`wear/`).

## What `reMIND` (`app/`) ships

- **Native self-hosted auth (always enabled):** Replaces Firebase Auth sign-in/refresh/sign-out with email/password login, registration, in-app password change (`/v1/auth/change-password`), and single-owner rotating refresh tokens against `/v1/auth/*`, persisting tokens in `FlutterSecureStorage`. `Env.selfhosted` and `Env.selfhostedAuth` are hardcoded `true` in `app/lib/env/env.dart`.
- **Runtime server URL & universal APK (`--api-url` optional):** Allows entering or switching the self-hosted server URL directly on the sign-in screen (with live `/v1/health` and `/v1/auth/mode` probe). Omit `--api-url` to build a universal APK, or pass `--api-url` to pre-fill a default server URL (embedded in `AndroidManifest.xml` as `com.friend.ios.omi_api_base_url`).
- **Self-hosted Settings & `reMIND` identity:** Replaces Omi Cloud subscription/upgrade/referral rows with `Server`, `Agents`, `Approvals`, `MCP` scoped keys, and `Recording Devices` pages; adds native Android Device Calendar sync; removes Omi Cloud links/changelogs/creator-payouts/agent-relay clutter; ships the nocturnal outrun + Hermès palette (`Instrument Serif` + `JetBrains Mono`), labels the default `dev` flavor `reMIND` (customizable via `--app-name`), and includes the custom dual-hemisphere brain adaptive icon and Android 12+ splash screen.
- **External Agents, Phone Voice Mode & In-App Approvals:** Adds the Ask-Agent home bar, chat agent switcher with isolated per-agent history, Phone Voice Mode (`AUTO` hands-free VAD / `HOLD` push-to-talk with inline MP3 playback), and the in-app `Approvals` sheet (Chat header pending pill + **Settings -> Approvals**) for `Allow once` / `Deny` decisions with expandable arguments, MCP dry-run previews, and optional notes.
- **Wear OS companion bridge & multi-device switcher:** Connects to `wear/` over Wear OS DataLayer Bluetooth channels (`CHANNEL_EVENT`), relays Codec voice turns, portrait thumbnails, approvals, and proactive callback rings, switches cleanly between **Wear OS Watch**, **Omi BLE pendant**, and **Phone Microphone** in **Recording Devices** with active-device exclusivity, labels active capture sources explicitly on Home, and hides Omi's suppressed paused card while Watch owns capture.
- **Zero telemetry / cloud SDKs:** Firebase, Crashlytics, FCM, PostHog, Intercom, Upgrader, Google Sign-In, and Apple Sign-In SDKs are removed from `app/` (no runtime clone or patch replay).

## Build locally

```bash
# Universal Phone APK (configure server URL in-app on first launch)
./scripts/build-android.sh

# Pre-configure a default server URL and sign with your own keystore
./scripts/build-android.sh --api-url https://omi.example.com --keystore-dir /path/to/keystore

# Companion Wear OS APK signed with the same keystore
./scripts/build-wear.sh --key-props /path/to/keystore/key.properties
```

Outputs `dist/omi-selfhost-dev-release.apk` (and `dist/remind-wear-release.apk` when building Wear OS) with `.sha256` checksums, and verifies the APK with `aapt2 dump badging` and manifest inspection.

## Custom release signing

Place `key.properties` and your `.jks`/`.keystore` file in one directory and pass `--keystore-dir /path/to/keystore` to `scripts/build-android.sh` (with `storeFile` pointing to `/keystore/<filename>.jks` inside the container). For `scripts/build-wear.sh`, pass `--key-props /path/to/wear-key.properties` with `storeFile` pointing to the host path (or a filename relative to `key.properties`).

If you install both the phone APK and Wear OS APK, both **must** be signed with the exact same keystore and use the same `applicationId` (`com.friend.ios.dev` for `dev`, `com.friend.ios` for `prod`).

## GitHub Actions CI & Signed Releases

`.github/workflows/build-android.yml` builds both the phone APK and matching Wear OS companion APK, checks `applicationId` and `apksigner` certificate parity, and uploads both APKs plus `SHA256SUMS.txt`.

- **Manual builds (`workflow_dispatch`):** Works out of the box with zero secrets by generating one shared ephemeral keystore per run so phone and watch APKs still pair over Wear OS DataLayer.
- **Persistent release signing & tagged releases (`v*` tags):** Configure these repository secrets in GitHub so builds are signed with your persistent release keystore and users can upgrade in place:
  - `ANDROID_KEYSTORE_BASE64`: `base64 -w 0 release.jks` (or `base64 -i release.jks | tr -d '\n'` on macOS)
  - `ANDROID_STORE_PASSWORD`: keystore password
  - `ANDROID_KEY_ALIAS`: key alias
  - `ANDROID_KEY_PASSWORD`: key password

Pushing a version tag (for example `git tag v0.2.0 && git push origin v0.2.0`) fails closed if `ANDROID_KEYSTORE_BASE64` is missing, builds and verifies both APKs with your release keystore, and creates a **draft** GitHub Release with the APKs and `SHA256SUMS.txt` attached for review before publishing.

## Apple Silicon / Low-Memory Build Notes

The containerized Android SDK image targets `linux/amd64`. On Apple Silicon Macs, running R8 minification under x86_64 emulation inside a `6 GiB` Docker VM is slow (~40+ min) and can hit the Linux OOM killer. Recommended options on macOS:

1. **GitHub Actions (easiest):** Run `.github/workflows/build-android.yml` on `ubuntu-latest` (native `x86_64`, no local RAM pressure, builds both Phone and Wear OS APKs).
2. **Docker VM with `>=8 GiB` RAM:** Allocate at least `8 GiB` RAM (and Rosetta enabled) to Docker Desktop, OrbStack, or a dedicated Colima profile.
3. **Native Flutter build (~1-3 min):** With Flutter `3.44.5`, Java 21, and Android SDK `36` / NDK `28.2.13676358` installed locally, run `flutter build apk --release --flavor dev --target-platform android-arm64 --dart-define=OMI_APP_PROFILE=local_dev --dart-define=OMI_API_BASE_URL=https://your-server.example/` directly inside `app/` (no upstream clone or patch step needed).
