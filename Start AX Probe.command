#!/bin/bash
# Double-click to run the Accessibility typing-indicator probe.
# Terminal needs Accessibility permission (it'll prompt the first time).
cd "$(dirname "$0")"
./.venv/bin/python ax_probe.py
