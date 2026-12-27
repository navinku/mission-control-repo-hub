#!/usr/bin/env bash
# Builds the Outlook host helper into a fixed path, so the Full Disk Access grant stays valid.
# With the local signing identity (./helper/setup-signing.sh) the grant survives rebuilds.
set -euo pipefail
cd "$(dirname "$0")"
OUT="$HOME/.config/repo-hub/bin"
mkdir -p "$OUT"; chmod 700 "$HOME/.config/repo-hub" "$OUT"
swiftc -O -o "$OUT/mission-outlook-helper" OutlookHelper.swift -lsqlite3 \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker Info.plist
ID="Mission Control Local Code Signing"
if security find-identity -v -p codesigning 2>/dev/null | grep -q "$ID"; then
  codesign --force --sign "$ID" --identifier com.navin.mission-outlook-helper --options runtime \
    --entitlements helper.entitlements "$OUT/mission-outlook-helper"
  echo "Signed with '$ID' (Full Disk Access survives rebuilds)."
else
  codesign --force --sign - --identifier com.navin.mission-outlook-helper --entitlements helper.entitlements \
    "$OUT/mission-outlook-helper"
  echo "Ad-hoc signed: Full Disk Access resets on every rebuild. Run ./helper/setup-signing.sh once to fix." >&2
fi
chmod 700 "$OUT/mission-outlook-helper"
echo "Built $OUT/mission-outlook-helper"
