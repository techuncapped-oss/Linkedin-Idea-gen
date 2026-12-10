#!/bin/bash
# Double-click to open LinkedIn Idea Generator in your browser. Close this window to stop it.
cd "$(dirname "$0")"
URL="http://localhost:8765"
if curl -s -o /dev/null "$URL/api/status"; then
  open "$URL"; exit 0
fi
if [ ! -x .venv/bin/python ]; then
  echo "First-time setup (1-2 minutes)…"
  python3 -m venv .venv || { echo "Setup failed. Is Python 3 installed?"; read -r; exit 1; }
fi
./.venv/bin/pip install -q -r requirements-local.txt || { echo "Installing the app's parts failed. Check the internet connection."; read -r; exit 1; }
# pictures are drawn with Google Chrome; without it, download a private copy of Chromium once
if [ ! -d "/Applications/Google Chrome.app" ] && [ ! -d "$HOME/Library/Caches/ms-playwright" ]; then ./.venv/bin/python -m playwright install chromium; fi
echo "LinkedIn Idea Generator is running at $URL"
echo "Keep this window open while you use it. Close it to stop."
( sleep 2; open "$URL" ) &
./.venv/bin/python -m linkedin_idea_generator.web
