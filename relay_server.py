"""
Mac-side WebRTC relay — Phase 1, wired into the iMessage loop.

A browser (your laptop/phone, standing in for the future iPhone app) connects
over low-latency WebRTC. Then:
  - the Mac watches iMessage; when a text arrives it sends the text over the
    data channel and the browser SPEAKS it locally (instant, no audio streaming);
  - you speak your reply; the browser streams mic audio to the Mac, which
    transcribes it with Whisper and sends it as a real iMessage.

Announcements are gated so the browser's own speech isn't mistaken for a reply.
The menu-bar app (main.py) is untouched — this is a separate process.

Run:  ./.venv/bin/python relay_server.py
Open: http://localhost:8080
"""

import asyncio
import json
import os
import socket
import time
from pathlib import Path

import av
import numpy as np
from aiohttp import web
from aiortc import RTCPeerConnection, RTCSessionDescription

# Shared "brain" used by both this mobile relay and the desktop app (main.py).
import imessage_core as core
from imessage_core import (
    IN_RATE, contact_name, fetch_message, fetch_messages_since,
    latest_incoming_rowid, is_typing_now, start_typing_monitor,
)

HERE = Path(__file__).parent

POLL_SECONDS = 0.5      # snappy detection for the remote experience
GRACE_S = 0.6           # wait this long after typing stops before your turn
TEST_MODE = True        # also react to texts you send yourself (solo testing)

pcs = set()
# Single active session. "channel" = browser WebRTC data channel (test client);
# "ws" = native iPhone app WebSocket. Announcements go to whichever is connected.
SESSION = {"channel": None, "ws": None, "speaking": False, "pending": None,
           "last_seen": 0, "last_sent": None, "self_text": TEST_MODE,
           "named": None, "armed_at": None}


def log(msg):
    line = f"{time.strftime('%H:%M:%S')}  {msg}"
    print(line, flush=True)
    try:
        with open(os.path.join(os.path.dirname(__file__), "relay.log"), "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


# iMessage reading, contacts, and sending all come from the shared core
# (imported above). Thin wrappers below adapt them to this async server.
def send_imessage(handle, text):
    rc, err = core.send_imessage(handle, text)
    if rc != 0:
        log(f"send FAILED: {err!r}")


async def transcribe_async(wav_path):
    return await asyncio.to_thread(core.transcribe, wav_path)


def notify(obj):
    """Send a control message to whichever client is connected (browser or app)."""
    ch = SESSION["channel"]
    if ch and ch.readyState == "open":
        try:
            ch.send(json.dumps(obj))
        except Exception:
            pass
    ws = SESSION["ws"]
    if ws is not None and not ws.closed:
        asyncio.ensure_future(ws.send_json(obj))


# Backwards-compatible alias used throughout.
to_browser = notify


def send_audio(data: bytes):
    """Send synthesized WAV bytes to whichever client is connected. The client
    plays them directly — no device-side TTS, so the voice matches the desktop."""
    ch = SESSION["channel"]
    if ch and ch.readyState == "open":
        try:
            ch.send(data)
        except Exception:
            pass
    ws = SESSION["ws"]
    if ws is not None and not ws.closed:
        asyncio.ensure_future(ws.send_bytes(data))


async def say_aloud(text):
    """Announce `text` with the shared Kokoro voice: tell the client the text
    (for display) and stream it the audio to play."""
    to_browser({"type": "say", "text": text})
    try:
        data = await asyncio.to_thread(core.synthesize_wav_bytes, text)
        send_audio(data)
    except Exception as e:
        log(f"TTS synth failed: {e!r}")


async def finalize_reply(text):
    """Given a finished spoken phrase, send it as the iMessage reply (or echo)."""
    if not text:
        return
    pending = SESSION["pending"]
    if pending and pending != "you":
        SESSION["last_sent"] = text
        send_imessage(pending, text)
        SESSION["pending"] = None
        SESSION["named"] = None        # re-announce the name on the next message
        SESSION["armed_at"] = None
        log(f"reply sent to {pending}: {text!r}")
        notify({"type": "sent", "text": text})
    else:
        notify({"type": "transcript", "text": text})


async def detect_and_reply(pcm_bytes_iter):
    """Voice-activity end-of-speech detector (same as desktop, via the shared
    core). `pcm_bytes_iter` yields 16k mono int16 PCM byte chunks."""
    det = core.SpeechDetector()
    async for chunk in pcm_bytes_iter:
        if SESSION["speaking"]:            # ignore mic during the announcement
            det = core.SpeechDetector()
            continue
        if not chunk:
            continue
        if det.feed(chunk):                # you finished talking
            wav = core.frames_to_wav(det.frames)
            text = await transcribe_async(wav)
            Path(wav).unlink(missing_ok=True)
            det = core.SpeechDetector()    # reset for the next reply
            await finalize_reply(text)


# --- the message loop -------------------------------------------------------
async def poll_messages():
    start_typing_monitor()      # headless "is the sender typing?" from the system log
    SESSION["last_seen"] = latest_incoming_rowid(SESSION["self_text"])
    while True:
        await asyncio.sleep(POLL_SECONDS)
        # Proceed if EITHER a browser (channel) or the iPhone app (ws) is connected.
        connected = SESSION["channel"] is not None or SESSION["ws"] is not None
        if not connected:
            SESSION["last_seen"] = latest_incoming_rowid(SESSION["self_text"])
            continue
        now = time.time()
        try:
            new = fetch_messages_since(SESSION["last_seen"], SESSION["self_text"])
        except Exception as e:
            log(f"DB read error: {e!r}")
            continue
        # Read each new text aloud immediately (no chime), like the desktop does.
        for rowid, sender, text, chat_guid in new:
            SESSION["last_seen"] = max(SESSION["last_seen"], rowid)
            if not (sender and text) or text == SESSION["last_sent"]:
                continue
            name = contact_name(sender)
            label = None
            if sender != SESSION["named"]:          # name only on a new sender
                label = name if name != sender else "New message"
                SESSION["named"] = sender
            SESSION["pending"] = sender
            SESSION["armed_at"] = None
            say = f"{label}. {text}" if label else text
            await say_aloud(say)
            log(f"incoming from {name!r}: {text!r}")

        # Only prompt your reply once the sender has STOPPED typing for a beat.
        if SESSION["pending"]:
            if is_typing_now():
                SESSION["armed_at"] = None           # still typing → keep waiting
            elif SESSION["armed_at"] is None:
                SESSION["armed_at"] = now + GRACE_S
            elif now >= SESSION["armed_at"]:
                to_browser({"type": "ready"})         # chime + your turn on the phone
                SESSION["armed_at"] = None
                log("your turn (sender stopped typing)")


async def consume_audio(track):
    """WebRTC (browser test client): resample frames to 16k mono and detect."""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=IN_RATE)

    async def pcm_chunks():
        while True:
            try:
                frame = await track.recv()
            except Exception:
                break
            for rf in resampler.resample(frame):
                yield rf.to_ndarray().flatten().astype(np.int16).tobytes()

    await detect_and_reply(pcm_chunks())


async def ws_handler(request):
    """WebSocket (native iPhone app): binary = 16k mono int16 PCM; text = JSON."""
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    SESSION["ws"] = ws
    log("iPhone app connected (websocket)")
    await say_aloud("Relay connected.")

    queue = asyncio.Queue()

    async def pcm_chunks():
        while True:
            chunk = await queue.get()
            if chunk is None:
                break
            yield chunk

    detector = asyncio.ensure_future(detect_and_reply(pcm_chunks()))
    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.BINARY:
                await queue.put(msg.data)
            elif msg.type == web.WSMsgType.TEXT:
                data = json.loads(msg.data)
                if data.get("type") == "speaking":
                    SESSION["speaking"] = bool(data.get("value"))
                elif data.get("type") == "selftext":
                    SESSION["self_text"] = bool(data.get("value"))
                    log(f"self-text mode set to {SESSION['self_text']}")
                    # re-baseline so we don't replay old messages on toggle
                    SESSION["last_seen"] = latest_incoming_rowid(SESSION["self_text"])
                elif data.get("type") == "reply":
                    # Phone already transcribed on-device (WhisperKit); just send.
                    reply = (data.get("text") or "").strip()
                    log(f"phone reply: {reply!r}")
                    await finalize_reply(reply)
                elif data.get("type") == "dbg":
                    log(f"phone dbg: {data.get('msg')!r}")
    finally:
        await queue.put(None)
        detector.cancel()
        SESSION["ws"] = None
        log("iPhone app disconnected")
    return ws


async def offer(request):
    params = await request.json()
    pc = RTCPeerConnection()
    pcs.add(pc)

    @pc.on("datachannel")
    def on_datachannel(channel):
        SESSION["channel"] = channel
        log("data channel open")
        asyncio.ensure_future(say_aloud("Relay connected."))

        @channel.on("message")
        def on_message(msg):
            data = json.loads(msg)
            if data.get("type") == "speaking":
                SESSION["speaking"] = data.get("value", False)

    @pc.on("connectionstatechange")
    async def on_state():
        log(f"connection: {pc.connectionState}")
        if pc.connectionState in ("failed", "closed"):
            SESSION["channel"] = None
            await pc.close(); pcs.discard(pc)

    @pc.on("track")
    def on_track(track):
        if track.kind == "audio":
            log("mic track received — listening")
            asyncio.ensure_future(consume_audio(track))

    await pc.setRemoteDescription(
        RTCSessionDescription(sdp=params["sdp"], type=params["type"]))
    answer = await pc.createAnswer()
    await pc.setLocalDescription(answer)
    return web.json_response(
        {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type})


async def index(request):
    return web.FileResponse(HERE / "relay_client.html")


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80)); return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


import secrets

# Shared secret so only your phone (which knows the token) can drive the relay
# on your home network. Generated once and saved next to this file.
TOKEN_FILE = HERE / "relay_token.txt"
if TOKEN_FILE.exists():
    TOKEN = TOKEN_FILE.read_text().strip()
else:
    TOKEN = secrets.token_urlsafe(12)
    TOKEN_FILE.write_text(TOKEN)


def check_token(request):
    return request.query.get("token") == TOKEN


async def ws_guarded(request):
    if not check_token(request):
        return web.Response(status=403, text="bad token")
    return await ws_handler(request)


async def on_startup(app):
    asyncio.ensure_future(asyncio.to_thread(core.warm_tts))   # preload Kokoro
    asyncio.ensure_future(poll_messages())


app = web.Application()
app.on_startup.append(on_startup)
app.router.add_get("/", index)
app.router.add_post("/offer", offer)
app.router.add_get("/ws", ws_guarded)        # native iPhone app connects here

if __name__ == "__main__":
    ip = lan_ip()
    # Bound to the LAN so your iPhone (on the same Wi-Fi) can reach it. A token
    # gates the WebSocket so other devices can't send messages through it.
    log(f"relay up — Mac IP {ip}:8080   token={TOKEN}")
    log(f"  browser test: http://localhost:8080")
    log(f"  iPhone app:   ws://{ip}:8080/ws?token={TOKEN}")
    web.run_app(app, host="0.0.0.0", port=8080, print=None)
