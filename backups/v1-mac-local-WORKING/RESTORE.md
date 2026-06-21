# How to restore the working local-Mac version

This folder is a full snapshot of the **frictionless local Mac experience** that
works today (AirPods ↔ Mac directly, Whisper transcription, menu-bar app).

To revert, just ask Claude: **"restore the v1-mac-local-WORKING backup."**
Claude will copy these files back over `voice-imessage/`, reload the LaunchAgent,
and you're back exactly as you are now.

What's saved here: `main.py`, the launcher, the LaunchAgent plist, all icons,
requirements, and the docs — everything needed to rebuild the current behavior.
(Your `.venv` and Whisper model are untouched by any future changes, so restore
is just these files.)
