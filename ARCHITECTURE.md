# Voice iMessage — Architecture & Orientation

Read this first when picking the project back up. It explains every file, how the
desktop and mobile versions share one "brain," how to run/restart each, and the
gotchas that cost time to discover.

## What this is
A hands-free voice assistant for iMessage: a new text is **read aloud**, you
**speak a reply**, and it's **sent** — no screen, no typing. It runs on a Mac
(the only device Apple lets read/send iMessage). Long-term goal: a step toward
replacing the phone. Two front-ends exist; both reuse one shared core.

## Size at a glance
Deliberately tiny (~1,400 lines total): **~1,060 lines of Python** — a ~380-line
shared core (`imessage_core.py`) plus the desktop menu-bar app (`main.py`) and the
mobile relay (`relay_server.py`) — **~200 lines of Swift** (iPhone app) and
**~100 lines of HTML** (browser test client). The sophistication is in the
integrations (Whisper, WebRTC, system-log typing signal, AppleScript,
Accessibility), not in code volume.

## The big idea: one shared core, two front-ends
```
                 ┌─────────────────────┐
                 │   imessage_core.py  │  ← shared "brain" (platform-independent)
                 │  read iMessage,     │
                 │  contact names,     │
                 │  silent send,       │
                 │  Whisper transcribe,│
                 │  SpeechDetector(VAD)│
                 └─────────┬───────────┘
            imports        │        imports
        ┌──────────────────┴──────────────────┐
        ▼                                      ▼
   main.py (DESKTOP)                   relay_server.py (MOBILE)
   menu-bar app, local                WebRTC/WebSocket server;
   mic + Kokoro TTS + afplay          Mac synthesizes Kokoro audio
   AirPods talk to the Mac            + streams it; phone just plays
```
Fix a bug in `imessage_core.py` → both apps get it. Each front-end only contains
its own platform code (local audio + menu bar vs. network + phone audio).

## Files

### Shared
- **imessage_core.py** — the shared brain. Contains:
  - `latest_incoming_rowid`, `fetch_message`, `fetch_messages_since` — read the
    Messages SQLite DB (`~/Library/Messages/chat.db`).
  - `contact_name` — resolve a phone/email handle to a saved name by reading the
    Contacts AddressBook DB (matches phones on last-10 digits, ignoring +1/dashes).
  - `send_imessage` (1:1) and `send_to_chat(chat_guid, …)` — AppleScript sends
    that restore focus so Messages doesn't pop up. `send_to_chat` replies into the
    originating conversation, so **group-chat replies go to the group**, not just
    the sender (falls back to the person for 1:1). `fetch_messages_since` returns
    each message's `chat_guid`; `chat_participant_names(guid)` lists a chat's
    members.
  - `transcribe(wav, hint_names=…)` — local Whisper `base.en` with hallucination
    filter; `hint_names` (the people you're talking to) bias Whisper via
    `initial_prompt` so it spells contact names like "Arvind"/"Hassan" correctly.
    `frames_to_wav` writes the captured PCM.
  - `synthesize_wav(text)` / `synthesize_wav_bytes(text)` — **text-to-speech via
    Kokoro** (`kokoro-onnx`, runs on the ONNX runtime, no PyTorch). One neural
    voice (`TTS_VOICE`/`TTS_SPEED`) for **every** front-end: synthesis always
    happens here on the Mac, and clients just play the returned 24kHz mono WAV —
    so desktop, browser, and phone all sound identical. Model weights live in
    `models/` (`kokoro-v1.0.onnx` + `voices-v1.0.bin`, ~340MB, not in git).
    `warm_tts()` preloads the model at startup so the first announcement is fast.
  - `SpeechDetector` — **voice-activity detection** (webrtcvad). Feed it 16k mono
    int16 PCM; `.feed(chunk)` returns True at end-of-speech; `.started` tells if
    speech began; `.frames` holds the audio. Recognizes *speech*, not just volume,
    so background noise doesn't keep recording open.
  - **Typing detection** — `start_typing_monitor()` + `is_typing_now()`. Reads
    the live "is someone typing?" signal **headlessly from the macOS unified log**:
    it streams `imagent` (the iMessage daemon) for `isTypingIndicator: YES/NO`,
    which fire whether or not Messages is open — no SIP, no Accessibility, no
    window. This is how the desktop waits until a person is *done* sending a burst
    (deterministic, no timer) before responding. (Legacy `who_is_typing()` reads
    the same from the Accessibility tree but needs a Messages window — superseded.)
  - Tunables: `IN_RATE`, `CHUNK`, `SILENCE_HANG_S`, `START_WAIT_S`,
    `MAX_RECORD_S`, `VAD_AGGRESSIVENESS` (0–3).

### Desktop (the version that runs entirely on the Mac)
- **main.py** — rumps menu-bar app. Ticks ~0.4s and works like a conversation:
  each new text is **read aloud immediately** (`do_announce`, no chime); while the
  sender is still typing (headless `is_typing_now()` from the system log) it keeps
  reading new messages as they land; only once typing has stopped for ~0.6s does it
  **prompt your spoken reply** (`do_reply`: chime → record with `SpeechDetector` →
  transcribe → send). A single worker queue plays these events in order
  (announce… announce… → reply) so nothing overlaps. The 0.6s grace is also the
  fallback wait when there's no typing indicator (green-bubble SMS). Announce
  synthesizes Kokoro audio (`core.synthesize_wav`) and plays it with `afplay`
  (falls back to macOS `say` if synthesis fails); chime is `afplay`. Menu: Toggle listening, Test mode
  (react to texts you send yourself), Microphone picker. State persists in
  `state.json`. Icon reflects stage: filled circle = idle/reading, ring =
  recording, arrow = sending, outline = off. Runs as a no-Dock accessory app.
- **Start Voice iMessage.command** — double-click launcher (auto-restarts on
  code change / crash). Also runs as a LaunchAgent (see below) for auto-start.

### Mobile (Mac is the brain; phone is the interface)
- **relay_server.py** — aiohttp + aiortc server. Watches chat.db; when a text
  arrives it synthesizes the announcement with Kokoro (`say_aloud`) and streams
  the WAV bytes to the connected client, which just plays them (the client does
  no TTS of its own, so the voice matches the desktop). It also sends the text
  as `{"type":"say"}` for on-screen display.
  Receives the client's mic audio (16k PCM), runs `SpeechDetector` + Whisper,
  sends the reply as a real iMessage. Two transports:
  - **WebRTC** (`/` + `/offer`) for the browser test client.
  - **WebSocket** (`/ws?token=...`) for the native iPhone app.
  Binds `0.0.0.0:8080` (LAN) with a shared token in `relay_token.txt`.
  `TEST_MODE=True` reacts to your own texts for solo testing.
- **relay_client.html** — browser test client (laptop/phone Safari). Connects via
  WebRTC, plays the Kokoro announcement audio the Mac streams (Web Audio decode),
  plays a chime,
  streams mic back.
- **Start Relay (test).command** — double-click launcher for the relay (runs in
  Terminal, which has Full Disk Access).
### Remote access over the internet (cloud relay — no local network)
- **cloud/cloud_relay.py** — a tiny public server you deploy (Fly.io/Railway).
  A secure, token-gated, byte-for-byte pipe: the Mac connects as `role=mac`, the
  phone as `role=phone`, and it forwards between them. Stores nothing. Deploy
  files alongside it: `requirements.txt`, `Procfile`, `fly.toml`, `DEPLOY.md`,
  and `link.conf` (the Mac's `{url, token}`).
- **mac_link.py** — runs on the Mac and **dials OUT** to the cloud relay (so no
  router/NAT config). Reuses the shared core for the full iMessage loop; audio +
  control flow through the relay to/from the phone. Auto-reconnects. Launched via
  **Start Cloud Link.command**. Protocol: Mac→phone `say`(text, for display) +
  binary WAV (Kokoro announcement audio) + `ready`/`sent`; phone→Mac binary 16k
  PCM + `speaking`. Pause the menu-bar app while using this
  so they don't both reply.
- The iPhone app connects to `wss://<relay-domain>/ws?token=…&role=phone` — works
  from anywhere over cellular; the Mac must be awake + online.

- **iphone-app/** — the native iOS app (SwiftUI). `VoiceRelayApp.swift` (entry),
  `ContentView.swift` (UI + pre-filled Mac IP/token), `RelayClient.swift`
  (WebSocket + AVAudioEngine mic streaming + plays the Mac's streamed Kokoro
  audio via AVAudioPlayer + chime). `SETUP.md`
  is the click-by-click Xcode install guide (free sideload, 7-day expiry).

### Docs & support
- **AX_INSIGHTS.md** — what the Messages **Accessibility tree** exposes
  (read/unread, reactions, receipts, attachments, link/image content, typing) and
  ranked product opportunities built on it. Plus a privacy constraint to respect.
- **IDEA.md** — the problem/wedge/why-now. **PRODUCT.md** — v1 spec.
  **STRATEGY.md** — phased plan (kill-proof channels first, iMessage bridge
  later; why iMessage can't scale without a cloud Mac per user).
  **README.md** — quick run notes.
- **requirements.txt** — desktop deps (rumps, pyaudio, faster-whisper,
  webrtcvad-wheels). The relay additionally needs aiortc, aiohttp, av, numpy
  (already installed in `.venv`).
- **key.txt** — leftover Gemini key from the original prototype; **no longer
  used** (transcription is local Whisper now). Safe to ignore/remove.
- **backups/** — full snapshots to revert to: `v1`/`v2`-mac-local-WORKING
  (desktop only), `v3-relay-iphone-WORKING`, `v4-pre-refactor`. To revert, copy a
  snapshot's files back over the folder and restart.

## How to run / restart

### Desktop app
- Runs as a LaunchAgent: `~/Library/LaunchAgents/com.markleschinsky.voiceimessage.plist`
  (RunAtLoad, restarts on crash, WatchPaths reloads on `main.py` change).
- Restart it: `launchctl kickstart -k gui/$(id -u)/com.markleschinsky.voiceimessage`
- Pause it (e.g., while testing the relay so they don't double-reply):
  `launchctl bootout gui/$(id -u)/com.markleschinsky.voiceimessage`
- Re-enable: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.markleschinsky.voiceimessage.plist`
- Logs: `voice-imessage/launchd.log` and `voice-imessage/debug.log`.

### Mobile relay
- Double-click **Start Relay (test).command** (must run via Terminal for Full
  Disk Access). Browser test: http://localhost:8080. iPhone app connects to
  `ws://<Mac-LAN-IP>:8080/ws?token=<relay_token.txt>`.
- Pause the desktop app while relay-testing to avoid double replies.

## Permissions (one-time, macOS)
- **Full Disk Access** for the Python that runs it (to read chat.db). Granted to
  Terminal (for the .command launchers) and to the homebrew python3.14 binary
  (for the LaunchAgent).
- **Automation → Messages** and **Accessibility** (for the silent-send focus
  restore). **Microphone**. The relay token gates the WebSocket.

## Gotchas already solved (don't re-discover these)
- Whisper hallucinates "you"/"thank you" on silence → filtered in core; VAD now
  prevents most of it.
- AirPods drop to low-quality headset mode when the mic opens → chime plays
  before/around mic open with volume boost.
- Sending used to pop Messages to the front → focus-restore AppleScript.
- iPhone: needs `import Combine`; mic permission before AVAudioEngine (else
  crash); Info.plist needs Microphone + Local Network + ATS Allow Arbitrary
  Loads; Developer Mode + trust the dev cert; ws:// over LAN needs the token.
- The relay poll must check BOTH the browser channel and the phone WebSocket.

## Hard constraints (the strategic wall)
Apple blocks all third-party access to personal iMessage/SMS on iPhone. Reading
your inbox requires a real Mac signed into your Apple ID. "iMessage at scale"
therefore means a cloud Mac-mini per user (BlueBubbles-style) — operationally
heavy, against ToS, periodically broken by Apple (cf. Beeper Mini). See
STRATEGY.md.

## Where things stand / next steps
Working: desktop (AirPods ↔ Mac) and mobile (iPhone ↔ Mac over home Wi-Fi),
both on the shared core with VAD noise handling and a message queue. Not yet:
remote access beyond home Wi-Fi, true background/always-on via VoIP push
(PushKit, needs the paid Apple account), dynamic Mac-IP discovery.
