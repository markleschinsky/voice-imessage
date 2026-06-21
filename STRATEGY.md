# Strategy — hands-free voice messaging (phased)

## The vision
Hands-free, AirPod-only messaging: hear incoming messages read in your ear, speak your reply, it sends — no screen, no typing. A genuine step toward replacing the phone. The current Mac prototype proves the experience is magical and fast.

## The hard constraint (why this is tricky)
Apple fully blocks third-party apps from reading a user's personal iMessage **or** SMS on iPhone. The only way to touch a personal iMessage inbox is a real Mac signed into that Apple ID (BlueBubbles/AirMessage-style). "Scaling iMessage" therefore means a farm of cloud Mac minis — operationally heavy, against Apple ToS, and periodically broken by Apple (Beeper Mini was killed in days despite $16M+ funding).

## Chosen path: BOTH, phased

### Phase 1 — prove the magic on a kill-proof channel (no Mac, scalable)
- Build on channels with open APIs so it scales with just a cloud backend + thin phone app:
  - **SMS** via Twilio (carrier-forward or a provisioned number) — green-bubble texts, no app needed to receive.
  - **WhatsApp / Telegram** next — huge reach, official APIs, voice-note friendly.
- Goal: get real users, validate the hands-free voice loop at scale, no per-user hardware.

### Phase 2 — iMessage bridge pilot (in parallel, for the Apple crowd)
- Cloud Mac-mini-per-user bridge (BlueBubbles-style) behind the same voice experience.
- Treat as a premium/pilot tier; accept the Apple cat-and-mouse as a known cost.
- Reuse everything from the working Mac prototype (`main.py`): Whisper STT, `say` TTS, contact lookup, stage UI.

## What carries over from the current prototype
Local Whisper transcription, deterministic `say` announcements + ding, peak-loudness speech gate, end-of-speech detection, contact-name resolution, menu-bar stage icons. The voice loop is channel-agnostic — only the "read incoming" and "send reply" adapters change per channel.

## Open questions
- Phase 1 first channel: SMS (Twilio) vs. WhatsApp vs. Telegram?
- Thin phone app vs. no-app (push/voice-note) for the hands-free announce step.

## Long-term vision — standalone hardware device
Eventually, build a **standalone hardware device** — essentially an AirPod-style
earpiece with its **own cellular service (a SIM inside it)** — so the whole
experience runs without a phone or computer in the loop at all. You'd just wear
it: messages read in your ear, you speak replies, all over the device's own
connection. This is the natural continuation **after** the phone version works
reliably outside the computer (i.e., remote access + always-on are solved). It's
the truest form of the phone-replacement north star: not a smaller phone, but an
ambient, voice-only device you barely touch.
