#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $(uname -s) == Darwin ]] || { echo 'ERROR: macOS runner required (Xcode and AU SDK).'; exit 1; }
for cmd in xcodebuild cmake python3 git; do command -v "$cmd" >/dev/null || { echo "Missing $cmd"; exit 1; }; done
mkdir -p dist
exec > >(tee dist/build.log) 2>&1
sw_vers; uname -m; xcodebuild -version; xcrun --show-sdk-version; cmake --version; python3 --version
python3 -m unittest discover -s tests -v
cmake -S . -B build -G Xcode -DCMAKE_OSX_DEPLOYMENT_TARGET=12.0 '-DCMAKE_OSX_ARCHITECTURES=arm64;x86_64' -DCMAKE_XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED=NO
cmake --build build --config Release --target SunoLogic_AU --parallel 3
component=$(find build -type d -name 'Suno Logic.component' -print -quit)
[[ -n "$component" ]] || { echo 'AU not found'; exit 1; }
stage="$PWD/dist/SunoLogic-0.1"
mkdir -p "$stage"
/usr/bin/ditto "$component" "$stage/Suno Logic.component"
cp bridge/suno_bridge.py "$stage/"
cp scripts/Install.command "$stage/Install.command"
cp README-CLOUD.md "$stage/README-CLOUD.md"
chmod +x "$stage/Install.command"
component="$stage/Suno Logic.component"
exe=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$component/Contents/Info.plist")
binary="$component/Contents/MacOS/$exe"
[[ -f "$binary" && -x "$binary" ]] || { echo "Missing AU executable: $binary"; exit 1; }
# Query the architecture list first; avoid ambiguous -verify_arch argument parsing.
archs=$(/usr/bin/lipo -archs "$binary")
printf 'AU architectures: %s\n' "$archs"
for required in x86_64 arm64; do
  case " $archs " in
    *" $required "*) ;;
    *) echo "Missing required architecture: $required"; exit 1 ;;
  esac
done
/usr/bin/lipo -info "$binary"
for arch in arm64 x86_64; do
  info=$(xcrun vtool -arch "$arch" -show-build "$binary")
  echo "$info"
  min=$(echo "$info" | awk '$1=="minos" {print $2; exit}')
  [[ -n "$min" ]] || { echo 'No deployment version'; exit 1; }
  python3 - "$min" <<'PY'
import sys
v=tuple(map(int,sys.argv[1].split('.')))
v=(v+(0,0,0))[:3]
assert v <= (12,0,0), f'Deployment target too recent: {v}'
PY
done
/usr/bin/codesign --force --sign - "$component"
/usr/bin/codesign --verify --strict --verbose=2 "$component"
# Validate on the native architecture of this disposable macOS runner.
validation_dir="$HOME/Library/Audio/Plug-Ins/Components"
mkdir -p "$validation_dir"
/usr/bin/ditto "$component" "$validation_dir/Suno Logic.component"
# A new registrar on a fresh runner can discover the installed component.
/usr/bin/killall -9 AudioComponentRegistrar 2>/dev/null || true
/usr/bin/auval -v aufx Snlg Slgc 2>&1 | tee dist/auval.log
# auval output must explicitly confirm success, even if exit status was zero.
grep -q 'AU VALIDATION SUCCEEDED' dist/auval.log
cp dist/auval.log "$stage/"
(cd dist && /usr/bin/ditto -c -k --sequesterRsrc --keepParent SunoLogic-0.1 SunoLogic-0.1-macOS-universal.zip && shasum -a 256 SunoLogic-0.1-macOS-universal.zip > SHA256SUMS.txt)
echo 'BUILD AND NATIVE AU VALIDATION PASSED'
