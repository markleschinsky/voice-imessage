"""
Mac link — connects your Mac to the cloud relay so the phone can reach it from
anywhere over the internet (no local network, no router config). The Mac dials
OUT to the cloud relay and runs the full iMessage loop; audio and control flow
through the relay to/from the phone.

Reuses the shared brain (imessage_core): read iMessage, contact names, silent
send, Whisper transcription, voice-activity detection, headless typing signal.

Config: cloud/link.conf  (JSON: {"url": "wss://<host>", "token": "<secret>"})
Run via:  Start Cloud Link.command
"""

import asyncio
import json
from pathlib import Path

import aiohttp

import imessage_core as core
from imessage_core import (
    IN_RATE, contact_name, fetch_messages_since, latest_incoming_rowid,
    is_typing_now, start_typing_monitor,
)

HERE = Path(__file__).parent
CONF = json.loads((HERE / "cloud" / "link.conf").read_text())
URL = CONF["url"].rstrip("/") + "/ws?token=" + CONF["token"] + "&role=mac"

POLL_SECONDS = 0.5
GRACE_S = 0.6          # flush this long after typing stops (SMS fallback too)
TEST_MODE = True       # also react to texts you send yourself, for solo testing

STATE = {"ws": None, "speaking": False, "pending": None, "pending_chat": None,
         "last_seen": 0, "last_sent": None, "named": None, "armed_at": None,
         "awaiting_reply": False}


def log(msg):
    import time
    print(f"{time.strftime('%H:%M:%S')}  {msg}", flush=True)


async def send_json(obj):
    ws = STATE["ws"]
    if ws is not None and not ws.closed:
        await ws.send_str(json.dumps(obj))


async def say_aloud(text):
    """Announce `text` with the shared Kokoro voice: send the text (for the
    phone to display) and stream the synthesized audio for it to play."""
    await send_json({"type": "say", "text": text})
    ws = STATE["ws"]
    if ws is not None and not ws.closed:
        try:
            data = await asyncio.to_thread(core.synthesize_wav_bytes, text)
            await ws.send_bytes(data)
        except Exception as e:
            log(f"TTS synth failed: {e}")


async def poll_messages():
    """Read new texts aloud immediately (no chime); prompt a reply only once the
    sender has stopped typing for a short grace."""
    import time
    STATE["last_seen"] = latest_incoming_rowid(TEST_MODE)
    while True:
        await asyncio.sleep(POLL_SECONDS)
        if STATE["ws"] is None or STATE["ws"].closed:
            STATE["last_seen"] = latest_incoming_rowid(TEST_MODE)
            continue
        now = time.time()
        try:
            new = fetch_messages_since(STATE["last_seen"], TEST_MODE)
        except Exception:
            continue
        for rowid, sender, text, chat_guid in new:
            STATE["last_seen"] = max(STATE["last_seen"], rowid)
            if not (sender and text) or text == STATE["last_sent"]:
                continue
            name = contact_name(sender)
            label = None
            if sender != STATE["named"]:
                label = name if name != sender else "New message"
                STATE["named"] = sender
            STATE["pending"], STATE["pending_chat"] = sender, chat_guid
            STATE["armed_at"] = None
            await say_aloud(f"{label}. {text}" if label else text)
            log(f"incoming from {name!r}")

        # Arm the reply only when they've stopped typing.
        if STATE["pending"]:
            if is_typing_now():
                STATE["armed_at"] = None
            elif STATE["armed_at"] is None:
                STATE["armed_at"] = now + GRACE_S
            elif now >= STATE["armed_at"]:
                await send_json({"type": "ready"})   # phone plays the chime
                STATE["armed_at"] = None
                STATE["awaiting_reply"] = True        # now capture your spoken reply


async def detect_and_reply(queue):
    det = core.SpeechDetector()
    while True:
        chunk = await queue.get()
        if chunk is None:
            break
        if STATE["speaking"] or not STATE["awaiting_reply"]:
            det = core.SpeechDetector()
            continue
        if det.feed(chunk):
            wav = core.frames_to_wav(det.frames)
            sender, chat = STATE["pending"], STATE["pending_chat"]
            hints = []
            if sender:
                n = contact_name(sender)
                if n != sender:
                    hints.append(n)
                hints += [x for x in core.chat_participant_names(chat) if x not in hints]
            text = await asyncio.to_thread(core.transcribe, wav, hints)
            Path(wav).unlink(missing_ok=True)
            det = core.SpeechDetector()
            if text and sender and sender != "you":
                STATE["last_sent"] = text
                core.send_to_chat(chat, text, fallback_handle=sender)
                STATE["pending"] = None
                STATE["named"] = None
                STATE["awaiting_reply"] = False
                log(f"reply sent: {text!r}")
                await send_json({"type": "sent", "text": text})


async def run_once():
    queue = asyncio.Queue()
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(URL, heartbeat=30, max_msg_size=0) as ws:
            STATE["ws"] = ws
            log("connected to cloud relay")
            detector = asyncio.ensure_future(detect_and_reply(queue))
            try:
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.BINARY:
                        await queue.put(msg.data)
                    elif msg.type == aiohttp.WSMsgType.TEXT:
                        data = json.loads(msg.data)
                        if data.get("type") == "speaking":
                            STATE["speaking"] = bool(data.get("value"))
            finally:
                await queue.put(None)
                detector.cancel()
                STATE["ws"] = None
                log("disconnected from cloud relay")


async def main():
    start_typing_monitor()
    asyncio.ensure_future(asyncio.to_thread(core.warm_tts))   # preload Kokoro
    asyncio.ensure_future(poll_messages())
    while True:
        try:
            await run_once()
        except Exception as e:
            log(f"connection error: {e}")
        await asyncio.sleep(3)   # reconnect


if __name__ == "__main__":
    asyncio.run(main())
