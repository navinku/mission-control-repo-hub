#!/usr/bin/env bash
# Installs the helper as a per-user launchd agent (starts at login, restarts if it stops).
# launchd starting it is what makes macOS apply the helper's OWN Full Disk Access.
#   ./helper/install-agent.sh            install / restart
#   ./helper/install-agent.sh remove     stop and remove
set -euo pipefail
LABEL="com.navin.mission-outlook-helper"
BIN="$HOME/.config/repo-hub/bin/mission-outlook-helper"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/.config/repo-hub/run/helper.log"
DOMAIN="gui/$(id -u)"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
if [ "${1:-}" = remove ]; then rm -f "$PLIST"; echo "Removed $LABEL"; exit 0; fi
[ -x "$BIN" ] || { echo "Build first: ./helper/build.sh" >&2; exit 1; }
mkdir -p "$HOME/Library/LaunchAgents" "$(dirname "$LOG")"; chmod 700 "$(dirname "$LOG")"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$BIN</string><string>serve</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardErrorPath</key><string>$LOG</string>
  <key>StandardOutPath</key><string>$LOG</string>
</dict></plist>
PL
launchctl bootstrap "$DOMAIN" "$PLIST"
sleep 1
curl -s --max-time 3 http://127.0.0.1:47615/health && echo || echo "Helper not answering yet; see $LOG"
