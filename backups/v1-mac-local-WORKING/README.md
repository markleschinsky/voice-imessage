# Voice iMessage — prototype

Bare-bones macOS menu bar app: hear incoming iMessages in your AirPod, speak a reply, it auto-sends. Powered by Gemini 3.1 Flash Live.

## Run
```bash
pip install -r requirements.txt        # pyaudio needs: brew install portaudio
export GEMINI_API_KEY=your_key
python main.py
```
Click the menu bar icon → **Toggle listening** (● = on, ○ = off).

## One-time macOS permissions
- **Full Disk Access** for your terminal/Python (reads `~/Library/Messages/chat.db`).
- **Automation → Messages** allowed (sends replies via AppleScript). macOS prompts on first send.

## Known rough edges (intentionally cut for v1)
- Fixed ~8s listening window after each message — no smart end-of-speech detection yet.
- 1:1 chats only; no group chats, attachments, or contact disambiguation.
- Auto-sends with no read-back — by design (fast & silent). Test on forgiving threads first.
- Confirm the exact Flash Live model id in `main.py` against current Gemini docs.
```
```
