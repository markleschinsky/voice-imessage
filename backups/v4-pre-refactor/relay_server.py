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
import socket
import sqlite3
import subprocess
import tempfile
import time
import wave
from pathlib import Path

import av
import numpy as np
from aiohttp import web
from aiortc import RTCPeerConnection, RTCSessionDescription
from faster_whisper import WhisperModel

HERE = Path(__file__).parent
WHISPER = WhisperModel("base.en", device="cpu", compute_type="int8")

CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
POLL_SECONDS = 0.5      # snappy detection for the remote experience
TEST_MODE = True        # also react to texts you send yourself (solo testing)
IN_RATE = 16000
SPEECH_PEAK = 1200
SILENCE_HANG_S = 2.3

pcs = set()
# Single active session. "channel" = browser WebRTC data channel (test client);
# "ws" = native iPhone app WebSocket. Announcements go to whichever is connected.
SESSION = {"channel": None, "ws": None, "speaking": False, "pending": None,
           "last_seen": 0, "last_sent": None}


def log(msg):
    print(f"{time.strftime('%H:%M:%S')}  {msg}", flush=True)


# --- iMessage glue (mirrors main.py; kept separate so main.py stays untouched)
def latest_incoming_rowid(include_self=False):
    where = "" if include_self else "WHERE is_from_me = 0"
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        return db.execute(f"SELECT MAX(ROWID) FROM message {where}").fetchone()[0] or 0
    finally:
        db.close()


def fetch_message(rowid):
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        row = db.execute(
            "SELECT h.id, m.text FROM message m "
            "LEFT JOIN handle h ON m.handle_id = h.ROWID WHERE m.ROWID = ?",
            (rowid,)).fetchone()
        if not row:
            return (None, None)
        return (row[0] or "you", row[1])
    finally:
        db.close()


_name_cache = {}


def _addressbook_dbs():
    base = Path.home() / "Library" / "Application Support" / "AddressBook"
    return list(base.glob("AddressBook-v22.abcddb")) + \
        list(base.glob("Sources/*/AddressBook-v22.abcddb"))


def contact_name(handle):
    if not handle or handle == "you":
        return handle
    if handle in _name_cache:
        return _name_cache[handle]
    digits = "".join(c for c in handle if c.isdigit())[-10:]
    email = handle.lower().strip()
    found = ""
    for db_path in _addressbook_dbs():
        try:
            db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        except Exception:
            continue
        try:
            if digits:
                for full, f, l, o in db.execute(
                    "SELECT p.ZFULLNUMBER, r.ZFIRSTNAME, r.ZLASTNAME, r.ZORGANIZATION "
                    "FROM ZABCDPHONENUMBER p JOIN ZABCDRECORD r ON p.ZOWNER=r.Z_PK "
                    "WHERE p.ZFULLNUMBER IS NOT NULL"):
                    if "".join(c for c in full if c.isdigit())[-10:] == digits:
                        found = " ".join(x for x in (f, l) if x).strip() or (o or "")
                        break
            if not found and "@" in email:
                row = db.execute(
                    "SELECT r.ZFIRSTNAME, r.ZLASTNAME, r.ZORGANIZATION "
                    "FROM ZABCDEMAILADDRESS e JOIN ZABCDRECORD r ON e.ZOWNER=r.Z_PK "
                    "WHERE lower(e.ZADDRESS)=? LIMIT 1", (email,)).fetchone()
                if row:
                    found = " ".join(x for x in row[:2] if x).strip() or (row[2] or "")
        except Exception as e:
            log(f"contact lookup error: {e}")
        finally:
            db.close()
        if found:
            break
    name = found or handle
    _name_cache[handle] = name
    return name


def send_imessage(handle, text):
    safe = text.replace('\\', '\\\\').replace('"', '\\"')
    # Exact same script as the menu-bar app (main.py), which sends silently
    # without bringing Messages to the foreground.
    script = f'''
    set frontApp to ""
    try
        tell application "System Events" to set frontApp to ¬
            name of first process whose frontmost is true
    end try
    tell application "Messages"
        set svc to 1st account whose service type = iMessage
        send "{safe}" to participant "{handle}" of svc
    end tell
    if frontApp is not "" and frontApp is not "Messages" then
        try
            tell application "System Events" to ¬
                set frontmost of process frontApp to true
        end try
    end if'''
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        log(f"send FAILED: {r.stderr.strip()!r}")


async def transcribe_async(wav_path):
    def run():
        segs, _ = WHISPER.transcribe(wav_path, beam_size=1, language="en")
        return " ".join(s.text.strip() for s in segs).strip()
    return await asyncio.to_thread(run)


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


async def finalize_reply(text):
    """Given a finished spoken phrase, send it as the iMessage reply (or echo)."""
    if not text:
        return
    pending = SESSION["pending"]
    if pending and pending != "you":
        SESSION["last_sent"] = text
        send_imessage(pending, text)
        SESSION["pending"] = None
        log(f"reply sent to {pending}: {text!r}")
        notify({"type": "sent", "text": text})
    else:
        notify({"type": "transcript", "text": text})


async def detect_and_reply(pcm_bytes_iter):
    """Shared end-of-speech detector. `pcm_bytes_iter` is an async iterator
    yielding 16k mono int16 PCM byte chunks. Used by both WebRTC and WebSocket."""
    frames, started, silent_s = [], False, 0.0
    async for chunk in pcm_bytes_iter:
        if SESSION["speaking"]:            # ignore mic during the announcement
            frames, started, silent_s = [], False, 0.0
            continue
        arr = np.frombuffer(chunk, dtype=np.int16)
        if arr.size == 0:
            continue
        frames.append(chunk)
        dur = arr.size / IN_RATE
        if float(np.abs(arr).max()) > SPEECH_PEAK:
            started, silent_s = True, 0.0
        elif started:
            silent_s += dur
        if started and silent_s >= SILENCE_HANG_S:
            wav = tempfile.mktemp(suffix=".wav")
            with wave.open(wav, "wb") as wf:
                wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(IN_RATE)
                wf.writeframes(b"".join(frames))
            text = await transcribe_async(wav)
            Path(wav).unlink(missing_ok=True)
            frames, started, silent_s = [], False, 0.0
            await finalize_reply(text)


# --- the message loop -------------------------------------------------------
async def poll_messages():
    SESSION["last_seen"] = latest_incoming_rowid(TEST_MODE)
    while True:
        await asyncio.sleep(POLL_SECONDS)
        # Proceed if EITHER a browser (channel) or the iPhone app (ws) is connected.
        connected = SESSION["channel"] is not None or SESSION["ws"] is not None
        if not connected:
            SESSION["last_seen"] = latest_incoming_rowid(TEST_MODE)
            continue
        try:
            newest = latest_incoming_rowid(TEST_MODE)
        except Exception:
            continue
        if newest > SESSION["last_seen"]:
            SESSION["last_seen"] = newest
            sender, text = fetch_message(newest)
            if not (sender and text):
                continue
            if text == SESSION["last_sent"]:   # don't echo our own reply (test mode)
                continue
            name = contact_name(sender)
            label = name if name != sender else "New message"
            log(f"incoming from {name!r}: {text!r}")
            SESSION["pending"] = sender
            to_browser({"type": "say", "text": f"{label}. {text}"})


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
    await ws.send_json({"type": "say", "text": "Relay connected."})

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
        to_browser({"type": "say", "text": "Relay connected."})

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
