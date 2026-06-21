"""
Voice iMessage — bare-bones v1.

Menu bar app. When a new incoming iMessage arrives, Gemini 3.1 Flash Live
reads it to you; you speak a reply; it auto-sends. Fast & silent.

Run:  python main.py
Deps: pip install -r requirements.txt
Env:  export GEMINI_API_KEY=...
Perms: Full Disk Access (read chat.db) + Automation>Messages (send).
"""

import os
import sqlite3
import subprocess
import tempfile
import threading
import traceback
import wave
from datetime import datetime
from pathlib import Path

import numpy as np
import pyaudio
import rumps
from faster_whisper import WhisperModel

LOG_FILE = Path(__file__).parent / "debug.log"


def log(msg: str):
    line = f"{datetime.now():%H:%M:%S}  {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")

# --- config -----------------------------------------------------------------
CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
POLL_SECONDS = 2
IN_RATE, CHUNK = 16000, 1024  # mic: 16k mono, 16-bit PCM

# Local speech-to-text. "base.en" is fast and accurate for English; the model
# downloads once on first run. Fully offline after that — no API key needed.
whisper = WhisperModel("base.en", device="cpu", compute_type="int8")


# Whisper tends to "hallucinate" these on silence — drop them.
_HALLUCINATIONS = {"you", "thank you", "thanks for watching", "bye", ".", ""}


def transcribe(wav_path: str) -> str:
    # Transcribe freely (no aggressive VAD that eats short words like "no");
    # the silence gate in handle_message already decided you actually spoke.
    segments, _ = whisper.transcribe(wav_path, beam_size=1, language="en")
    parts = []
    for s in segments:
        t = s.text.strip()
        if t.lower().strip(" .!?,") in _HALLUCINATIONS:
            continue
        parts.append(t)
    return " ".join(parts).strip()


# --- iMessage glue ----------------------------------------------------------
def latest_incoming_rowid(include_self: bool = False) -> int:
    # In test mode (include_self) we also count your own sent texts, so you can
    # trigger the whole flow by texting yourself.
    where = "" if include_self else "WHERE is_from_me = 0"
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        row = db.execute(f"SELECT MAX(ROWID) FROM message {where}").fetchone()
        return row[0] or 0
    finally:
        db.close()


def fetch_message(rowid: int):
    """Return (sender_handle, text) for a given message ROWID."""
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        row = db.execute(
            "SELECT h.id, m.text FROM message m "
            "LEFT JOIN handle h ON m.handle_id = h.ROWID "
            "WHERE m.ROWID = ?",
            (rowid,),
        ).fetchone()
        if not row:
            return (None, None)
        sender, text = row
        return (sender or "you", text)
    finally:
        db.close()


def fetch_messages_since(rowid: int, include_self: bool = False):
    """Return every new incoming message after `rowid`, oldest first, as
    (ROWID, sender, text) — so a burst of texts is queued in order, none skipped."""
    extra = "" if include_self else " AND m.is_from_me = 0"
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT m.ROWID, h.id, m.text FROM message m "
            "LEFT JOIN handle h ON m.handle_id = h.ROWID "
            f"WHERE m.ROWID > ?{extra} ORDER BY m.ROWID ASC",
            (rowid,),
        ).fetchall()
        return [(r[0], r[1] or "you", r[2]) for r in rows]
    finally:
        db.close()


_name_cache: dict = {}


def _addressbook_dbs():
    base = Path.home() / "Library" / "Application Support" / "AddressBook"
    return list(base.glob("AddressBook-v22.abcddb")) + \
        list(base.glob("Sources/*/AddressBook-v22.abcddb"))


def _full_name(first, last, org) -> str:
    name = " ".join(p for p in (first, last) if p).strip()
    return name or (org or "")


def contact_name(handle: str) -> str:
    """Turn a phone/email handle into the saved contact name by reading the
    Contacts database directly. Matches phones on digits only (ignores +1,
    spaces, dashes). Falls back to the handle itself if no match."""
    if not handle or handle == "you":
        return handle
    if handle in _name_cache:
        return _name_cache[handle]

    want_digits = "".join(c for c in handle if c.isdigit())[-10:]
    want_email = handle.lower().strip()
    found = ""
    for db_path in _addressbook_dbs():
        try:
            db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        except Exception:
            continue
        try:
            if want_digits:  # phone match: normalize each stored number in Python
                for full, f, l, o in db.execute(
                    "SELECT p.ZFULLNUMBER, r.ZFIRSTNAME, r.ZLASTNAME, r.ZORGANIZATION "
                    "FROM ZABCDPHONENUMBER p JOIN ZABCDRECORD r ON p.ZOWNER = r.Z_PK "
                    "WHERE p.ZFULLNUMBER IS NOT NULL"):
                    d = "".join(c for c in full if c.isdigit())[-10:]
                    if d and d == want_digits:
                        found = _full_name(f, l, o)
                        break
            if not found and "@" in want_email:  # email match
                row = db.execute(
                    "SELECT r.ZFIRSTNAME, r.ZLASTNAME, r.ZORGANIZATION "
                    "FROM ZABCDEMAILADDRESS e JOIN ZABCDRECORD r ON e.ZOWNER = r.Z_PK "
                    "WHERE lower(e.ZADDRESS) = ? LIMIT 1", (want_email,)).fetchone()
                if row:
                    found = _full_name(*row)
        except Exception as e:
            log(f"contact lookup error: {e}")
        finally:
            db.close()
        if found:
            break

    name = found or handle
    _name_cache[handle] = name
    return name


def send_imessage(handle: str, text: str):
    safe = text.replace('\\', '\\\\').replace('"', '\\"')
    # Remember the app you're currently in, send, then hand focus straight back
    # so Messages never steals your screen.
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
    r = subprocess.run(["osascript", "-e", script],
                       capture_output=True, text=True)
    if r.returncode != 0:
        log(f"send FAILED rc={r.returncode} err={r.stderr.strip()!r}")
    else:
        log("send osascript OK")


DING = "/System/Library/Sounds/Glass.aiff"     # "ready to listen" cue
SPEECH_PEAK = 1200      # per-chunk peak above this = you're talking
SILENCE_HANG_S = 1.2    # stop after this much trailing silence
START_WAIT_S = 6        # how long to wait for you to begin
MAX_RECORD_S = 30       # hard cap


def announce(text: str):
    # Mac's built-in voice — instant, deterministic, no network round-trip.
    subprocess.run(["say", "-r", "210", text])


def ding():
    # Non-blocking so recording can start right at the chime. Volume boosted a
    # bit since opening the mic puts AirPods in quieter headset mode.
    subprocess.Popen(["afplay", "-v", "2", DING])


# --- the voice loop ---------------------------------------------------------
def write_wav(frames) -> str:
    path = tempfile.mktemp(suffix=".wav")
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)        # 16-bit
        wf.setframerate(IN_RATE)
        wf.writeframes(b"".join(frames))
    return path


def handle_message(sender: str, text: str, test: bool = False):
    """Speak the message, ding, record your reply, transcribe locally, send."""
    name = contact_name(sender)
    log(f"handle_message START (test={test}) from={sender!r} name={name!r} text={text!r}")

    # Don't read a raw phone number aloud if there's no saved contact.
    label = name if name != sender else "New message"
    announce(f"{label}. {text}")  # blocks until spoken

    # Open the mic first (so recording is ready), let the AirPods headset-mode
    # switch settle (~0.4s, discarded), then chime and record together.
    pa = pyaudio.PyAudio()
    dev = mic_index_for(APP.mic if APP else None)  # chosen mic, or default
    mic = pa.open(format=pyaudio.paInt16, channels=1, rate=IN_RATE,
                  input=True, input_device_index=dev, frames_per_buffer=CHUNK)
    for _ in range(int(IN_RATE / CHUNK * 0.4)):
        mic.read(CHUNK, exception_on_overflow=False)
    set_stage(ICON_RECORD)  # icon: now recording your reply
    ding()  # your cue to start talking

    # Listen until you actually stop talking: wait for speech to start, then end
    # after ~1.2s of trailing silence (capped at MAX_RECORD_S).
    cps = IN_RATE / CHUNK
    hang_chunks = int(SILENCE_HANG_S * cps)
    start_chunks = int(START_WAIT_S * cps)
    frames, started, silent_run = [], False, 0
    for i in range(int(MAX_RECORD_S * cps)):
        data = mic.read(CHUNK, exception_on_overflow=False)
        frames.append(data)
        peak = float(np.abs(np.frombuffer(data, np.int16)).max())
        if peak > SPEECH_PEAK:
            started, silent_run = True, 0
        else:
            silent_run += 1
        if not started and i >= start_chunks:
            break                       # you never spoke
        if started and silent_run >= hang_chunks:
            break                       # you finished talking
    mic.close(); pa.terminate()

    if not started:
        log("listening done; no speech — treating as no reply")
        return
    log(f"listening done; {len(frames) * CHUNK / IN_RATE:.1f}s captured")

    wav = write_wav(frames)
    reply = transcribe(wav)
    try:
        os.remove(wav)
    except OSError:
        pass

    log(f"drafted reply={reply!r}")
    if reply and sender and sender != "you":
        if APP:
            APP.last_sent = reply       # so the queue skips our own reply (test mode)
        set_stage(ICON_SEND)  # icon: now sending
        send_imessage(sender, reply)
        log(f"sent to {sender}")
    else:
        log("NOT sent (empty reply or sender is 'you')")


def handle_message_safe(sender, text, test):
    try:
        handle_message(sender, text, test)
    except Exception:
        log("ERROR in handle_message:\n" + traceback.format_exc())
    finally:
        # Always return the icon to its resting state (idle if on, else off).
        set_stage(ICON_ON if (APP and APP.on) else ICON_OFF)


# Queue so a burst of texts is handled one at a time, in order, never overlapping.
import queue
MSG_QUEUE: "queue.Queue" = queue.Queue()


def queue_worker():
    while True:
        sender, text, test = MSG_QUEUE.get()
        n = MSG_QUEUE.qsize()
        log(f"handling queued message from {sender!r} ({n} more waiting)")
        handle_message_safe(sender, text, test)
        MSG_QUEUE.task_done()


# State persists across restarts so code edits don't reset your toggles.
import json
STATE_FILE = Path(__file__).parent / "state.json"


def load_state() -> dict:
    try:
        d = json.loads(STATE_FILE.read_text())
    except Exception:
        d = {}
    return {"on": d.get("on", False), "test": d.get("test", False),
            "mic": d.get("mic")}  # mic = device name, or None for system default


def list_input_devices():
    """Names of available microphones (input devices)."""
    pa = pyaudio.PyAudio()
    out, seen = [], set()
    try:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            name = info.get("name", "")
            if info.get("maxInputChannels", 0) > 0 and name not in seen:
                seen.add(name)
                out.append(name)
    finally:
        pa.terminate()
    return out


def mic_index_for(name):
    """Resolve a saved device name to a current index (None = system default)."""
    if not name:
        return None
    pa = pyaudio.PyAudio()
    try:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if info.get("maxInputChannels", 0) > 0 and info.get("name") == name:
                return i
    finally:
        pa.terminate()
    return None


# --- menu bar app -----------------------------------------------------------
_d = Path(__file__).parent
ICON_ON = str(_d / "icon_on.png")          # filled circle: armed / idle / reading
ICON_OFF = str(_d / "icon_off.png")        # outline circle: off
ICON_RECORD = str(_d / "icon_record.png")  # ring: recording your reply
ICON_SEND = str(_d / "icon_send.png")      # arrow: sending

APP = None  # set in App.__init__, used to update the menu bar icon by stage


def set_stage(icon_path: str):
    """Update the menu bar icon to reflect the current execution stage."""
    if APP is not None:
        APP.icon = icon_path
        APP.template = True


class App(rumps.App):
    def __init__(self):
        # Monochrome template icon (white in the menu bar).
        super().__init__("", quit_button="Quit", icon=ICON_OFF, template=True)
        global APP
        APP = self
        # Pure menu-bar app: no Dock icon, no Cmd-Tab entry.
        try:
            from AppKit import (NSApplication,
                                NSApplicationActivationPolicyAccessory)
            NSApplication.sharedApplication().setActivationPolicy_(
                NSApplicationActivationPolicyAccessory)
        except Exception as e:
            log(f"could not hide dock icon: {e}")
        st = load_state()
        self.on, self.test, self.mic = st["on"], st["test"], st["mic"]
        self.last_sent = None          # text of our last reply (skip self-echo)
        self.last_seen = latest_incoming_rowid(self.test)
        self.timer = rumps.Timer(self.poll, POLL_SECONDS)
        try:
            self.menu["Test mode (use my own texts)"].state = self.test
        except KeyError:
            pass  # menu not built yet; checkmark is cosmetic only
        self._build_mic_menu()
        self._refresh_icon()
        if self.on:
            self.timer.start()
        log(f"app started; on={self.on} test={self.test} mic={self.mic!r}")

    def _build_mic_menu(self):
        # "Microphone" submenu listing System Default + each input device.
        mic_menu = rumps.MenuItem("Microphone")
        default = rumps.MenuItem("System Default", callback=self.pick_mic)
        default.state = self.mic is None
        mic_menu.add(default)
        for name in list_input_devices():
            item = rumps.MenuItem(name, callback=self.pick_mic)
            item.state = (name == self.mic)
            mic_menu.add(item)
        self.menu.add(mic_menu)

    def pick_mic(self, sender):
        self.mic = None if sender.title == "System Default" else sender.title
        for item in self.menu["Microphone"].values():
            item.state = (item.title == sender.title)
        self._save()
        log(f"mic set to {self.mic!r}")

    def _save(self):
        STATE_FILE.write_text(json.dumps(
            {"on": self.on, "test": self.test, "mic": self.mic}))

    def _refresh_icon(self):
        # Filled circle when listening, outline circle when off.
        self.icon = ICON_ON if self.on else ICON_OFF
        self.template = True

    @rumps.clicked("Toggle listening")
    def toggle(self, sender):
        self.on = not self.on
        self.last_seen = latest_incoming_rowid(self.test)
        self.timer.start() if self.on else self.timer.stop()
        self._refresh_icon()
        self._save()

    @rumps.clicked("Test mode (use my own texts)")
    def toggle_test(self, sender):
        self.test = not self.test
        sender.state = self.test          # checkmark in the menu
        self.last_seen = latest_incoming_rowid(self.test)
        self._save()

    def poll(self, _):
        if not self.on:
            return
        try:
            new = fetch_messages_since(self.last_seen, self.test)
        except Exception:
            log("ERROR reading DB:\n" + traceback.format_exc())
            return
        for rowid, sender, text in new:
            self.last_seen = max(self.last_seen, rowid)
            if not (sender and text):
                continue
            if text == self.last_sent:       # skip our own reply (test mode)
                continue
            log(f"queued message {rowid} from {sender!r}")
            MSG_QUEUE.put((sender, text, self.test))


if __name__ == "__main__":
    threading.Thread(target=queue_worker, daemon=True).start()
    App().run()
