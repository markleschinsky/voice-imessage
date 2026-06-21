# Product spec — v1 (bare bones)

## What it is
A tiny macOS **menu bar app**. Toggle it on; when a new iMessage arrives it reads the sender + message in your ear, you speak a reply, and it **auto-sends**. Fast & silent — no UI to look at.

## The loop
1. Poll the Messages database (`~/Library/Messages/chat.db`) for new **incoming** messages.
2. On a new message: open a **Gemini 3.1 Flash Live** session, feed it the message text, and have it speak it to you.
3. Capture your spoken reply through the same Live session; get the reply text.
4. **Auto-send** via AppleScript (`osascript` → Messages).

## Menu bar UI (minimal)
- Single icon. States: ● Listening / ○ Off.
- Click to toggle on/off. That's it.

## Riskiest assumption
That the hear→speak→send loop feels fast and accurate enough to beat just grabbing your phone. Cheapest test: this prototype, used on your own texts for a day.

## Explicitly NOT in v1
Group chats, attachments, contacts disambiguation, read-back confirmation, multi-message threads, any settings screen.

## Setup notes
- Grant the terminal/app **Full Disk Access** (to read `chat.db`) and **Automation → Messages** (to send).
- Requires `GEMINI_API_KEY`. Model id in `main.py` — confirm the exact Flash Live id from the Gemini docs.
