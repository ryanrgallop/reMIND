# Containerized Android APK Builder

Builds a sideloadable Android APK for `omi-selfhost` inside Docker with no local Flutter or Android SDK required.

## What the patch changes on upstream Omi (`app/`)

- **Native self-hosted auth (`OMI_SELFHOST_AUTH=true`)**: Replaces Firebase Auth sign-in/refresh/sign-out with email/password login, registration, in-app password change (`/v1/auth/change-password`), and refresh token rotation against `/v1/auth/*`, persisting tokens in `FlutterSecureStorage` with self-hosted account and privacy copy.
- **Runtime server URL & universal APK (`--api-url` optional)**: Allows entering or switching the self-hosted server URL directly on the sign-in screen (with live `/v1/health` and `/v1/auth/mode` probe). Omit `--api-url` to build a universal APK, or pass `--api-url` to pre-fill a default server URL (embedded in `AndroidManifest.xml` as `com.friend.ios.omi_api_base_url`).
- **Self-hosted Settings & `reMIND` identity**: Replaces Omi Cloud subscription/upgrade/referral rows with a `Server` status & connection-test page, adds in-app password change under Account, removes Omi Cloud links/changelogs/creator-payouts/agent-relay clutter, ships a custom nocturnal outrun + Hermès palette (`Instrument Serif` + `JetBrains Mono`), adds a live Home server telemetry pill, labels the default `dev` flavor `reMIND` (customizable via `--app-name`), and includes a custom hex-constellation adaptive Android launcher icon and Android 12+ splash screen.
- **External SDK isolation (`OMI_SELFHOSTED=true`)**: Disables Firebase Analytics, Crashlytics, FCM push registration, PostHog, Intercom, Play Store review prompts, and store upgrade checks.

## Build locally

```bash
# Universal APK (configure server URL in-app on first launch)
./scripts/build-android.sh

# Or pre-configure a default server URL
./scripts/build-android.sh --api-url https://omi.example.com
```

Outputs `dist/omi-selfhost-dev-release.apk` and `dist/omi-selfhost-dev-release.apk.sha256`, and verifies the APK with `aapt2 dump badging` and manifest inspection.

## Custom release signing

To sign with your own keystore, place `key.properties` and your `.jks`/`.keystore` file in a directory and pass `--keystore-dir /path/to/keystore` (with `storeFile` pointing to `/keystore/<filename>.jks` inside the container).

## Apple Silicon / Low-Memory Build Notes

The containerized Android SDK image targets `linux/amd64`. On Apple Silicon Macs, running R8 minification under x86_64 emulation inside a `6 GiB` Docker VM is slow (~40+ min) and can hit the Linux OOM killer. Recommended options on macOS:

1. **GitHub Actions (easiest):** Fork the repo and run `.github/workflows/build-android.yml` manually (`workflow_dispatch`) on `ubuntu-latest` (native `x86_64`, no local RAM pressure).
2. **Docker VM with `>=8 GiB` RAM:** Allocate at least `8 GiB` RAM (and Rosetta enabled) to Docker Desktop, OrbStack, or a dedicated Colima profile.
3. **Native Flutter build (~8 min):** If you already have Flutter `3.44.5`, Java 21, and Android SDK `36` / NDK `28.2.13676358` installed locally, apply `mobile/patches/*.patch` and `mobile/patches/apply_home_auth.py` to pinned upstream commit `ffa1426a` and run `flutter build apk --release --flavor dev --target-platform android-arm64` directly on arm64.
