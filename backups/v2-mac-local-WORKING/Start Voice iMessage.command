#!/bin/bash
# Double-click to start Voice iMessage. Auto-restarts when main.py changes or
# if it crashes. Only stops when you pick Quit from the menu.
cd "$(dirname "$0")"

while true; do
  LAST=$(stat -f %m main.py)
  ./.venv/bin/python main.py &
  APP_PID=$!

  CHANGED=0
  while kill -0 "$APP_PID" 2>/dev/null; do
    sleep 2
    if [ "$(stat -f %m main.py)" != "$LAST" ]; then
      echo "main.py changed — restarting..."
      CHANGED=1
      kill "$APP_PID" 2>/dev/null
      break
    fi
  done

  wait "$APP_PID" 2>/dev/null
  CODE=$?

  # Restart on a code change or a crash; stop only on a clean Quit (exit 0).
  if [ "$CHANGED" = "0" ] && [ "$CODE" = "0" ]; then
    echo "Voice iMessage quit."
    break
  fi
  echo "Restarting in 1s..."
  sleep 1
done
