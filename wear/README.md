# reMIND Wear OS (`wear/`)

Wear OS 3–6 companion recorder for `reMIND` (`omi-selfhost`).

See [../docs/WEAR_OS.md](../docs/WEAR_OS.md) for the full architecture, battery optimizations, Wear OS `DataLayer` signing requirement, and ADB sideload steps.

## Quick Build & Test

```bash
cd wear
./gradlew testDebugUnitTest assembleDebug
```

For a release build signed with the same keystore as your phone APK:

```bash
./scripts/build-wear.sh --key-props /path/to/key.properties
```
