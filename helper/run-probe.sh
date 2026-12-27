#!/usr/bin/env bash
# Runs the probe through launchd, so macOS judges the helper's OWN Full Disk Access
# (a program started from Terminal is judged by Terminal's permissions instead).
# Output: ~/.config/repo-hub/run/outlook-schema.txt (structure only, mode 0600).
set -euo pipefail
BIN="$HOME/.config/repo-hub/bin/mission-outlook-helper"
RUN="$HOME/.config/repo-hub/run"
MODE="${1:-probe}"
case "$MODE" in probe|locate) ;; *) echo "usage: $0 [probe|locate]" >&2; exit 64;; esac
LABEL="com.navin.mission-outlook-helper.$MODE"
OUT="$RUN/outlook-$MODE.txt"
[ "$MODE" = probe ] && OUT="$RUN/outlook-schema.txt"
[ -x "$BIN" ] || { echo "Build first: ./helper/build.sh" >&2; exit 1; }
mkdir -p "$RUN"; chmod 700 "$RUN"; rm -f "$OUT"
PLIST="$RUN/$LABEL.plist"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$BIN</string><string>$MODE</string><string>--out</string><string>$OUT</string></array>
  <key>RunAtLoad</key><true/>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
for i in $(seq 1 90); do [ -s "$OUT" ] && ! launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null | grep -q "state = running" && break; sleep 1; done
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "Probe output: $OUT"
head -5 "$OUT"
