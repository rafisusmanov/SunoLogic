#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
trap 'echo; echo "Build stopped. See output above."; read -r -p "Press Return to close..." _ || true' ERR
if [[ "$(uname -s)" != Darwin ]]; then echo 'This installer must run on macOS.'; exit 1; fi
if ! xcodebuild -version >/dev/null 2>&1; then echo 'Install Xcode compatible with your Monterey version, open it once, then select it with xcode-select.'; exit 1; fi
if ! command -v cmake >/dev/null 2>&1; then echo 'Install CMake 3.22 or newer compatible with macOS 12: https://cmake.org/download/'; exit 1; fi
PYTHON="$(command -v python3 || true)"
if [[ -z "$PYTHON" ]] || ! "$PYTHON" -c 'import sys; assert sys.version_info >= (3,9)' ; then echo 'Install Python 3.9+ compatible with Monterey from python.org.'; exit 1; fi
ARCH="$(uname -m)"
# Build native by default. Set SUNO_UNIVERSAL=1 to build both slices.
if [[ "${SUNO_UNIVERSAL:-0}" == 1 ]]; then ARCH='arm64;x86_64'; fi
cmake -S . -B build -G Xcode -DCMAKE_OSX_DEPLOYMENT_TARGET=12.0 -DCMAKE_OSX_ARCHITECTURES="$ARCH"
cmake --build build --config Release --target SunoLogic_AU --parallel 2
COMPONENT="$(find build -type d -name 'Suno Logic.component' -print -quit)"
if [[ -z "$COMPONENT" ]]; then echo 'Audio Unit not found after build.'; exit 1; fi
ROOT="$HOME/Library/Application Support/Suno Logic"
DEST="$HOME/Library/Audio/Plug-Ins/Components"
mkdir -p "$ROOT" "$DEST"
cp bridge/suno_bridge.py "$ROOT/suno_bridge.py"
printf '%s\n' "$PYTHON" > "$ROOT/python-path.txt"
if [[ -e "$DEST/Suno Logic.component" ]]; then mv "$DEST/Suno Logic.component" "$ROOT/Suno Logic.backup.$(date +%s).component"; fi
/usr/bin/ditto "$COMPONENT" "$DEST/Suno Logic.component"
/usr/bin/codesign --force --sign - "$DEST/Suno Logic.component"
echo 'Installed. Validating AU...'
/usr/bin/auval -v aufx Snlg Slgc || { echo 'AU validation failed. Do not use in a production project until fixed.'; exit 1; }
echo 'AU validation passed. Restart Logic; insert Audio FX > Personal Audio Tools > Suno Logic.'
read -r -p 'Press Return to close...' _ || true
