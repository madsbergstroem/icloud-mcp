#!/bin/bash
# Installs icloud-mac-helper for the current user: a config file (mode 600), the helper, and a LaunchAgent that keeps it running.
# Run it in Terminal on the Mac. It asks for the server address, the bridge token (hidden) and the certificate fingerprint.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/Library/Application Support/icloud-mac-helper"
CFG_DIR="$HOME/.config/icloud-mac-helper"
CFG="$CFG_DIR/config.json"
LABEL="local.icloud-mac-helper"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs/icloud-mac-helper"

[ "$(uname)" = "Darwin" ] || { echo "This helper only runs on macOS." >&2; exit 1; }
# Prefer Apple's own python3. macOS lets Apple-signed programs reach the local network, but blocks a Homebrew or python.org python
# ("No route to host") until it is granted Local Network access, which a background service cannot easily be given.
# Best of all is the Command Line Tools Python started as its app program: macOS applies a Full Disk Access grant for "Python" (needed
# for iCloud Drive) only to that executable, never to /usr/bin/python3, which is a launcher outside the app and is judged by its path.
# It also does not depend on Xcode, which can move its own Python on an update.
PY=""
for c in /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/*/Resources/Python.app/Contents/MacOS/Python; do
  [ -x "$c" ] && PY="$c"
done
if [ -z "$PY" ]; then
  if [ -x /usr/bin/python3 ] && xcode-select -p >/dev/null 2>&1; then PY=/usr/bin/python3; else PY="$(command -v python3 || true)"; fi
fi
[ -n "$PY" ] || { echo "python3 is required. Install the command line tools with: xcode-select --install" >&2; exit 1; }
echo "Using $PY ($("$PY" --version 2>&1))"
case "$PY" in /usr/bin/python3|/Library/Developer/CommandLineTools/*) ;; *) echo "Note: this is not Apple's python3. If the connection fails with 'No route to host', run: xcode-select --install, then re-run this installer." ;; esac
command -v osascript >/dev/null || { echo "osascript was not found." >&2; exit 1; }
# Always through xcrun: the bare toolchain swiftc (what `xcrun --find` prints) does not know the SDK and cannot find the standard library.
xcrun --sdk macosx --find swiftc >/dev/null 2>&1 || { echo "swiftc was not found (Reminders needs it to build the helper's EventKit program). Install the command line tools with: xcode-select --install" >&2; exit 1; }

if [ -f "$CFG" ]; then
  echo "Keeping the existing config: $CFG"
else
  read -rp "Server bridge address (for example https://server.local:8001): " SERVER
  read -rsp "Bridge token (input is hidden): " TOKEN; echo
  read -rp "Server certificate fingerprint (64 hex characters, printed by the server): " FP
  mkdir -p "$CFG_DIR"; chmod 700 "$CFG_DIR"
  (umask 077; SERVER="$SERVER" TOKEN="$TOKEN" FP="$FP" CFG="$CFG" "$PY" - <<'PYEOF'
import json, os
with open(os.environ["CFG"], "w") as f:
    json.dump({"server": os.environ["SERVER"].strip(), "token": os.environ["TOKEN"].strip(), "fingerprint": os.environ["FP"].strip()}, f)
PYEOF
  )
  chmod 600 "$CFG"
  unset TOKEN
fi

mkdir -p "$DEST/ops" "$DEST/bin" "$LOGDIR" "$(dirname "$PLIST")"   # ~/Library/LaunchAgents does not exist on a fresh account
cp "$HERE/icloud_mac_helper.py" "$DEST/"
cp "$HERE/ops/"*.js "$HERE/ops/"*.py "$DEST/ops/"
chmod 700 "$DEST/icloud_mac_helper.py"

# Reminders goes through EventKit. The program is built HERE, on this Mac, from eventkit/: the package ships source only, so SHA256SUMS
# covers exactly what gets compiled. Info.plist is embedded into the binary and the ad-hoc signature carries the same bundle id; without
# that embedded usage string macOS 27 never shows the Reminders prompt at all. An ad-hoc grant is tied to the exact build, so the program is
# rebuilt only when its source, its Info.plist or the compiler changes, and a reinstall keeps the permission already given.
EK_ID="local.icloud-mac-helper.reminders-eventkit"
EK_SRC="$HERE/eventkit/reminders-eventkit.swift"
EK_PLIST="$HERE/eventkit/Info.plist"
EK_BIN="$DEST/bin/reminders-eventkit"
[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$EK_PLIST")" = "$EK_ID" ] || { echo "eventkit/Info.plist must carry the bundle id $EK_ID" >&2; exit 1; }
STAMP="$( { shasum -a 256 "$EK_SRC" "$EK_PLIST" | cut -d' ' -f1; xcrun --sdk macosx swiftc --version 2>&1 | head -1; } | shasum -a 256 | cut -d' ' -f1)"
if [ -x "$EK_BIN" ] && [ "$(cat "$DEST/bin/.build-stamp" 2>/dev/null)" = "$STAMP" ] && codesign --verify "$EK_BIN" 2>/dev/null; then
  echo "Keeping the Reminders program already built from this exact source (so it keeps its Reminders permission)."
else
  echo "Building the Reminders program (EventKit)..."
  # Built under its final file name (in a scratch directory): the linker derives the binary's signature from the output name, so the same
  # source then always gives the same binary, and even a rebuild keeps the permission.
  TMP_DIR="$(mktemp -d "$DEST/bin/.build.XXXXXX")"
  if ! xcrun --sdk macosx swiftc -O "$EK_SRC" -o "$TMP_DIR/reminders-eventkit" -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$EK_PLIST" \
       || ! codesign --force --sign - --identifier "$EK_ID" "$TMP_DIR/reminders-eventkit"; then
    rm -rf "$TMP_DIR"; echo "Building the Reminders program failed (see above)." >&2; exit 1
  fi
  chmod 755 "$TMP_DIR/reminders-eventkit"
  mv -f "$TMP_DIR/reminders-eventkit" "$EK_BIN"
  rm -rf "$TMP_DIR"
  echo "$STAMP" > "$DEST/bin/.build-stamp"
fi

# Notes checklists go through the private NotesShared framework: their state is not in the note body, so the scripting
# interface can neither read nor write it. The program is built HERE from notes/, like the Reminders one, with two
# differences: it is signed WITH notes-bridge.entitlements (the application-groups entitlement for
# group.com.apple.notes, without which the Notes store does not resolve for it), and it needs no permission prompt —
# the entitlement is its access. A failed build fails the install: without this program, checklist notes would fail
# with a "bridge not found" error at run time instead of a clear message here.
NB_ID="local.icloud-mac-helper.notes-bridge"
NB_SRC="$HERE/notes/notes-bridge.swift"
NB_PLIST="$HERE/notes/Info.plist"
NB_ENT="$HERE/notes/notes-bridge.entitlements"
NB_BIN="$DEST/bin/notes-bridge"
[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$NB_PLIST")" = "$NB_ID" ] || { echo "notes/Info.plist must carry the bundle id $NB_ID" >&2; exit 1; }
NB_STAMP="$( { shasum -a 256 "$NB_SRC" "$NB_PLIST" "$NB_ENT" | cut -d' ' -f1; xcrun --sdk macosx swiftc --version 2>&1 | head -1; } | shasum -a 256 | cut -d' ' -f1)"
if [ -x "$NB_BIN" ] && [ "$(cat "$DEST/bin/.notes-build-stamp" 2>/dev/null)" = "$NB_STAMP" ] && codesign --verify "$NB_BIN" 2>/dev/null; then
  echo "Keeping the Notes program already built from this exact source."
else
  echo "Building the Notes program (checklists)..."
  TMP_DIR="$(mktemp -d "$DEST/bin/.build.XXXXXX")"
  if ! xcrun --sdk macosx swiftc -O "$NB_SRC" -o "$TMP_DIR/notes-bridge" -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$NB_PLIST" \
       || ! codesign --force --sign - --identifier "$NB_ID" --entitlements "$NB_ENT" "$TMP_DIR/notes-bridge"; then
    rm -rf "$TMP_DIR"; echo "Building the Notes program failed (see above)." >&2; exit 1
  fi
  chmod 755 "$TMP_DIR/notes-bridge"
  mv -f "$TMP_DIR/notes-bridge" "$NB_BIN"
  rm -rf "$TMP_DIR"
  echo "$NB_STAMP" > "$DEST/bin/.notes-build-stamp"
fi

# iCloud Drive reads PDFs through a tiny PDFKit program, built here from pdftext/ the same way. It needs no permission of its own.
PDF_SRC="$HERE/pdftext/pdf-text.swift"
PDF_BIN="$DEST/bin/pdf-text"
PDF_STAMP="$( { shasum -a 256 "$PDF_SRC" | cut -d' ' -f1; xcrun --sdk macosx swiftc --version 2>&1 | head -1; } | shasum -a 256 | cut -d' ' -f1)"
if [ -x "$PDF_BIN" ] && [ "$(cat "$DEST/bin/.pdf-build-stamp" 2>/dev/null)" = "$PDF_STAMP" ]; then
  echo "Keeping the PDF reader already built from this exact source."
else
  echo "Building the PDF reader (PDFKit)..."
  TMP_DIR="$(mktemp -d "$DEST/bin/.build.XXXXXX")"
  if ! xcrun --sdk macosx swiftc -O "$PDF_SRC" -o "$TMP_DIR/pdf-text" || ! codesign --force --sign - "$TMP_DIR/pdf-text"; then
    rm -rf "$TMP_DIR"; echo "Building the PDF reader failed (see above)." >&2; exit 1
  fi
  chmod 755 "$TMP_DIR/pdf-text"
  mv -f "$TMP_DIR/pdf-text" "$PDF_BIN"
  rm -rf "$TMP_DIR"
  echo "$PDF_STAMP" > "$DEST/bin/.pdf-build-stamp"
fi

# Apple Maps (travel times, place search) through a tiny MapKit program, built the same way. It needs no permission of its own:
# places are what the agent passes, never this Mac's location.
MAPS_SRC="$HERE/maps/maps-cli.swift"
MAPS_BIN="$DEST/bin/maps-cli"
MAPS_STAMP="$( { shasum -a 256 "$MAPS_SRC" | cut -d' ' -f1; xcrun --sdk macosx swiftc --version 2>&1 | head -1; } | shasum -a 256 | cut -d' ' -f1)"
if [ -x "$MAPS_BIN" ] && [ "$(cat "$DEST/bin/.maps-build-stamp" 2>/dev/null)" = "$MAPS_STAMP" ]; then
  echo "Keeping the Maps program already built from this exact source."
else
  echo "Building the Maps program (MapKit)..."
  TMP_DIR="$(mktemp -d "$DEST/bin/.build.XXXXXX")"
  if ! xcrun --sdk macosx swiftc -O "$MAPS_SRC" -o "$TMP_DIR/maps-cli" || ! codesign --force --sign - "$TMP_DIR/maps-cli"; then
    # Maps is optional (ENABLE_MAPS) and nothing else depends on it: warn and carry on so Reminders, Notes and Drive still install.
    rm -rf "$TMP_DIR"; echo "Warning: building the Maps program failed (see above); Maps tools will not work. Continuing without it." >&2
  else
    chmod 755 "$TMP_DIR/maps-cli"
    mv -f "$TMP_DIR/maps-cli" "$MAPS_BIN"
    rm -rf "$TMP_DIR"
    echo "$MAPS_STAMP" > "$DEST/bin/.maps-build-stamp"
  fi
fi


# Photos (read-only) goes through PhotoKit. The program is built HERE from photos/, like the Reminders one: its Info.plist is
# embedded into the binary and the ad-hoc signature carries the same bundle id; without that embedded usage string macOS never
# shows the Photos prompt at all. An ad-hoc grant is tied to the exact build, so the program is rebuilt only when its source,
# its Info.plist or the compiler changes, and a reinstall keeps the permission already given.
PH_ID="local.icloud-mac-helper.photos"
PH_SRC="$HERE/photos/photos-cli.swift"
PH_PLIST="$HERE/photos/Info.plist"
PH_BIN="$DEST/bin/photos-cli"
[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$PH_PLIST")" = "$PH_ID" ] || { echo "photos/Info.plist must carry the bundle id $PH_ID" >&2; exit 1; }
PH_STAMP="$( { shasum -a 256 "$PH_SRC" "$PH_PLIST" | cut -d' ' -f1; xcrun --sdk macosx swiftc --version 2>&1 | head -1; } | shasum -a 256 | cut -d' ' -f1)"
if [ -x "$PH_BIN" ] && [ "$(cat "$DEST/bin/.photos-build-stamp" 2>/dev/null)" = "$PH_STAMP" ] && codesign --verify "$PH_BIN" 2>/dev/null; then
  echo "Keeping the Photos program already built from this exact source (so it keeps its Photos permission)."
else
  echo "Building the Photos program (PhotoKit)..."
  TMP_DIR="$(mktemp -d "$DEST/bin/.build.XXXXXX")"
  if ! xcrun --sdk macosx swiftc -O "$PH_SRC" -o "$TMP_DIR/photos-cli" -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$PH_PLIST" \
       || ! codesign --force --sign - --identifier "$PH_ID" "$TMP_DIR/photos-cli"; then
    # Photos is optional (ENABLE_PHOTOS) and nothing else depends on it: warn and carry on so the rest still installs.
    rm -rf "$TMP_DIR"; echo "Warning: building the Photos program failed (see above); Photos tools will not work. Continuing without it." >&2
  else
    chmod 755 "$TMP_DIR/photos-cli"
    mv -f "$TMP_DIR/photos-cli" "$PH_BIN"
    rm -rf "$TMP_DIR"
    echo "$PH_STAMP" > "$DEST/bin/.photos-build-stamp"
  fi
fi

echo
echo "Running the self-test. It runs through launchd exactly like the background service, so the permissions you grant now land on the"
echo "service and not on Terminal. macOS may ask:"
echo "  - \"iCloud Mac Helper (Reminders)\" would like full access to your Reminders: click Allow (the self-test waits 30 seconds for it)."
echo "  - the first time Notes is used, whether python3 may control Notes: click Allow if you use Notes."
echo "  - \"iCloud Mac Helper (Photos)\" would like to access your Photos library: click Allow if you use Photos (read-only)."
if ! ICLOUD_MAC_HELPER_PYTHON="$PY" "$PY" "$DEST/icloud_mac_helper.py" --selftest; then
  echo
  echo "The self-test reported a problem (see the JSON above)."
  read -rp "Install the background service anyway? [y/N] " GO
  [[ "$GO" =~ ^[Yy]$ ]] || { echo "Stopped. Fix the problem and run install.sh again."; exit 1; }
fi

cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>$DEST/icloud_mac_helper.py</string>
    <string>--run</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$LOGDIR/helper.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/helper.log</string>
</dict>
</plist>
PLISTEOF
chmod 644 "$PLIST"

UIDN="$(id -u)"
launchctl bootout "gui/$UIDN/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$UIDN" "$PLIST"
launchctl kickstart -k "gui/$UIDN/$LABEL"

echo
echo "Installed. The helper now runs in the background and starts at login."
echo "  Log:        $LOGDIR/helper.log"
echo "  Status:     launchctl print gui/$UIDN/$LABEL | head -20"
echo "  Uninstall:  $HERE/uninstall.sh"
echo "If Reminders requests are refused: System Settings > Privacy & Security > Reminders, enable \"iCloud Mac Helper (Reminders)\","
echo "then check again with: $PY \"$DEST/icloud_mac_helper.py\" --selftest"
echo "If Notes requests are refused: System Settings > Privacy & Security > Automation, enable Notes for python3."
echo "If Photos requests are refused: System Settings > Privacy & Security > Photos, enable \"iCloud Mac Helper (Photos)\"."
