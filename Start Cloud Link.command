#!/bin/bash
# Double-click to connect this Mac to the cloud relay (for remote phone access).
cd "$(dirname "$0")"
./.venv/bin/python mac_link.py
