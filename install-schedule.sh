#!/bin/bash
# Schedule run.sh every 6 hours on macOS (launchd). Re-run any time to update.
#   ./install-schedule.sh            runs while you're logged in (a LaunchAgent)
#   ./install-schedule.sh --system   runs from startup, logged in or not, as you (a LaunchDaemon; asks for
#                                    your password once). Use this on an always-on Mac, so a restart for an
#                                    update can't stop the board until someone logs in.
#   ./install-schedule.sh --remove   removes both
set -e
LABEL="com.x402trust.cycle"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SYSPLIST="/Library/LaunchDaemons/$LABEL.plist"
DIR="$(cd "$(dirname "$0")" && pwd)"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
if [ "$1" = "--remove" ]; then
  rm -f "$PLIST"
  if [ -f "$SYSPLIST" ]; then sudo launchctl bootout "system/$LABEL" 2>/dev/null || true; sudo rm -f "$SYSPLIST"; fi
  echo "Schedule removed."
  exit 0
fi

if [ "$1" = "--system" ]; then
  chmod +x "$DIR/run.sh"
  rm -f "$PLIST"   # one schedule, not two
  TMP="$(mktemp)"
  cat > "$TMP" <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>UserName</key><string>$(id -un)</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DIR/run.sh</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key><string>$HOME</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StartInterval</key><integer>21600</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key><string>/tmp/x402trust.err</string>
</dict>
</plist>
PLIST_END
  sudo launchctl bootout "system/$LABEL" 2>/dev/null || true
  sudo install -m 644 -o root -g wheel "$TMP" "$SYSPLIST"
  rm -f "$TMP"
  sudo launchctl bootstrap system "$SYSPLIST"
  echo "Scheduled from startup (runs as $(id -un), logged in or not): a full cycle now, then every 6 hours."
  echo "Logs: ~/x402-trust-data/logs/"
  exit 0
fi

chmod +x "$DIR/run.sh"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DIR/run.sh</string></array>
  <key>StartInterval</key><integer>21600</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key><string>/tmp/x402trust.err</string>
</dict>
</plist>
EOF
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Scheduled: a full cycle now, then every 6 hours."
echo "Logs: ~/x402-trust-data/logs/   Report: ~/x402-trust-data/reports/leaderboard.html"
