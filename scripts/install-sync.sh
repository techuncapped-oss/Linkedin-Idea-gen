#!/bin/sh
# Check Notion every 10 minutes even when the app is closed (macOS launchd): repurpose ideas moved to In Progress,
# schedule cards moved to Approved. Remove with: launchctl unload ~/Library/LaunchAgents/com.linkedin-idea-generator.sync.plist
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.linkedin-idea-generator.sync.plist"
mkdir -p "$DIR/data/logs" "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.linkedin-idea-generator.sync</string>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>ProgramArguments</key><array><string>$DIR/.venv/bin/python</string><string>-m</string><string>linkedin_idea_generator</string><string>sync-all</string></array>
  <key>StartInterval</key><integer>600</integer>
  <key>StandardOutPath</key><string>$DIR/data/logs/sync.log</string>
  <key>StandardErrorPath</key><string>$DIR/data/logs/sync.log</string>
</dict></plist>
PL
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
echo "Installed: Notion is checked every 10 minutes. Log: $DIR/data/logs/sync.log"
