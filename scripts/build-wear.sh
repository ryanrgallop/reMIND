#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
WEAR_DIR="${REPO_ROOT}/wear"

APP_ID="com.friend.ios.dev"
MODE="release"
KEY_PROPS=""
VERSION_CODE=""
VERSION_NAME=""
OUT_PATH="${REPO_ROOT}/dist/remind-wear-release.apk"
INSTALL_SERIAL=""

usage() {
  cat <<'EOF'
Usage: ./scripts/build-wear.sh [options]

Build the reMIND Wear OS companion APK (wear/).

Options:
  --app-id <id>          Android applicationId matching the phone APK (default: com.friend.ios.dev)
  --mode <release|debug> Build variant (default: release)
  --key-props <path>     Path to Android key.properties (must match the phone APK signing keystore)
  --version-code <int>   Optional Android versionCode override (default: 1)
  --version-name <str>   Optional Android versionName override (default: 0.2.0)
  --out <path>           Output APK path (default: dist/remind-wear-release.apk)
  --install [serial]     Install onto a connected Wear OS watch via adb after building
  -h, --help             Show this help message
EOF
}

while (($#)); do
  case "$1" in
    --app-id)
      APP_ID="${2:-}"
      shift 2
      ;;
    --mode)
      MODE="${2:-}"
      shift 2
      ;;
    --key-props)
      KEY_PROPS="${2:-}"
      shift 2
      ;;
    --version-code)
      VERSION_CODE="${2:-}"
      shift 2
      ;;
    --version-name)
      VERSION_NAME="${2:-}"
      shift 2
      ;;
    --out)
      OUT_PATH="${2:-}"
      shift 2
      ;;
    --install)
      if [[ $# -ge 2 && "${2}" != -* ]]; then
        INSTALL_SERIAL="${2}"
        shift 2
      else
        INSTALL_SERIAL="__default__"
        shift
      fi
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "$MODE" in
  release) TASK="assembleRelease"; BUILT_REL="app/build/outputs/apk/release/app-release.apk" ;;
  debug) TASK="assembleDebug"; BUILT_REL="app/build/outputs/apk/debug/app-debug.apk" ;;
  *) echo "ERROR: --mode must be release or debug (got '$MODE')" >&2; exit 2 ;;
esac

GRADLE_ARGS=("testDebugUnitTest" "$TASK" "-PomiAppId=${APP_ID}")
if [[ -n "$KEY_PROPS" ]]; then
  GRADLE_ARGS+=("-PomiKeyProperties=$(cd "$(dirname "$KEY_PROPS")" && pwd)/$(basename "$KEY_PROPS")")
fi
if [[ -n "$VERSION_CODE" ]]; then
  GRADLE_ARGS+=("-PomiVersionCode=${VERSION_CODE}")
fi
if [[ -n "$VERSION_NAME" ]]; then
  GRADLE_ARGS+=("-PomiVersionName=${VERSION_NAME}")
fi

echo "==> Building reMIND Wear OS (${MODE}, appId=${APP_ID})"
(cd "$WEAR_DIR" && ./gradlew "${GRADLE_ARGS[@]}")

BUILT_APK="${WEAR_DIR}/${BUILT_REL}"
mkdir -p "$(dirname "$OUT_PATH")"
cp -f "$BUILT_APK" "$OUT_PATH"
if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "$OUT_PATH" > "${OUT_PATH}.sha256"
else
  shasum -a 256 "$OUT_PATH" > "${OUT_PATH}.sha256"
fi

ls -lh "$OUT_PATH"
cat "${OUT_PATH}.sha256"

if [[ -n "$INSTALL_SERIAL" ]]; then
  if [[ "$INSTALL_SERIAL" == "__default__" ]]; then
    adb install -r "$OUT_PATH"
  else
    adb -s "$INSTALL_SERIAL" install -r "$OUT_PATH"
  fi
fi
