#!/bin/bash
# Double-click to start the WebRTC relay test server (localhost only).
# Close this Terminal window to stop it.
cd "$(dirname "$0")"
./.venv/bin/python relay_server.py
