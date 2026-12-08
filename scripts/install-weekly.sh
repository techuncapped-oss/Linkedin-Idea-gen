#!/bin/sh
# Check every hour, even when the app is closed, for profiles whose weekly Auto is due and run them (macOS launchd). Remove with: launchctl unload ~/Library/LaunchAgents/com.linkedin-idea-generator.weekly.plist
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.linkedin-idea-generator.weekly.plist"
mkdir -p "$DIR/data/logs" "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.linkedin-idea-generator.weekly</string>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>ProgramArguments</key><array><string>$DIR/.venv/bin/python</string><string>-m</string><string>linkedin_idea_generator</string><string>auto</string></array>
  <key>StartInterval</key><integer>3600</integer>
  <key>StandardOutPath</key><string>$DIR/data/logs/weekly.log</string>
  <key>StandardErrorPath</key><string>$DIR/data/logs/weekly.log</string>
</dict></plist>
PL
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
echo "Installed: profiles with Auto on get their weekly drafts even when the app is closed. Log: $DIR/data/logs/weekly.log"
