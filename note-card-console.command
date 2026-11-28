#!/bin/bash
# Start the AI Note Card Console on macOS.
cd "$(dirname "$0")" || exit 1
if [ -x ".venv/bin/python" ]; then
  exec ".venv/bin/python" note_card_ui.py
fi
exec python3 note_card_ui.py
