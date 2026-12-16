#!/usr/bin/env bash
# Opdaterer dashboardet automatisk hver hverdag kl. 18.30 (macOS launchd).
# Kør igen med "fjern" for at slå det fra.
set -euo pipefail
cd "$(dirname "$0")/.."
LABEL=dk.aktieportefolje.opdater
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
if [ "${1:-}" = "fjern" ]; then
  launchctl unload "$PLIST" 2>/dev/null || true; rm -f "$PLIST"; echo "Automatisk opdatering er slået fra."; exit 0
fi
mkdir -p "$HOME/Library/LaunchAgents" output
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$(pwd)/scripts/opdater.sh</string></array>
  <key>WorkingDirectory</key><string>$(pwd)</string>
  <key>StartCalendarInterval</key><array>
$(for d in 1 2 3 4 5; do echo "    <dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>18</integer><key>Minute</key><integer>30</integer></dict>"; done)
  </array>
  <key>StandardOutPath</key><string>$(pwd)/output/opdater.log</string>
  <key>StandardErrorPath</key><string>$(pwd)/output/opdater.log</string>
</dict></plist>
PL
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
echo "Dashboardet opdateres nu automatisk hver hverdag kl. 18.30: $(pwd)/output/dashboard.html"
