#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $(uname -s) == Darwin ]] || { echo 'macOS required'; exit 1; }
version=$(sw_vers -productVersion); [[ ${version%%.*} -ge 12 ]] || { echo 'macOS 12 or later required'; exit 1; }
component="$PWD/Suno Logic.component"
[[ -d "$component" && -f suno_bridge.py ]] || { echo 'Extract the entire release archive first'; exit 1; }
/usr/bin/codesign --verify --strict "$component"
python=$(command -v python3 || true)
if [[ -z "$python" ]] || ! "$python" -c 'import sys; assert sys.version_info >= (3,9)'; then
  echo 'Python 3.9+ is required by the Suno bridge. Install a Monterey-compatible Python from python.org and rerun.'; exit 1
fi
root="$HOME/Library/Application Support/Suno Logic"
dest="$HOME/Library/Audio/Plug-Ins/Components"
mkdir -p "$root" "$dest"
if [[ -e "$dest/Suno Logic.component" ]]; then mv "$dest/Suno Logic.component" "$root/Suno Logic.backup.$(date +%s).component"; fi
cp suno_bridge.py "$root/suno_bridge.py"
printf '%s\n' "$python" > "$root/python-path.txt"
/usr/bin/ditto "$component" "$dest/Suno Logic.component"
/usr/bin/codesign --verify --strict "$dest/Suno Logic.component"
/usr/bin/auval -v aufx Snlg Slgc
printf '\nInstalled. Restart Logic and verify in Plug-in Manager.\n'
