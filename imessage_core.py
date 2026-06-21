"""
Shared "brain" for both the desktop (main.py) and mobile relay (relay_server.py).

Everything platform-independent lives here so a fix applies to BOTH apps at once:
  - reading incoming iMessages from the Messages database,
  - resolving phone/email handles to saved contact names,
  - sending an iMessage silently (without Messages popping to the foreground),
  - transcribing speech with local Whisper,
  - the shared speech-detection tuning values.

Platform-specific things stay in each app: the menu-bar UI + local mic/speaker
(desktop), and the WebRTC/WebSocket + phone audio (mobile).
"""

import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import webrtcvad
from faster_whisper import WhisperModel

# Accessibility bindings for reading the live "…is typing" indicator off the
# Messages app's UI tree (sanctioned API, no SIP, no private frameworks).
try:
    from AppKit import NSWorkspace
    from ApplicationServices import (
        AXUIElementCreateApplication, AXUIElementCopyAttributeValue,
        kAXChildrenAttribute, kAXRoleAttribute, kAXValueAttribute,
        kAXDescriptionAttribute,
    )
    _AX_OK = True
except Exception:
    _AX_OK = False

# --- paths ------------------------------------------------------------------
CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"

# --- speech tuning (shared so both apps feel the same) ----------------------
IN_RATE = 16000          # mic sample rate (16k mono int16)
CHUNK = 1024             # frames per read
SILENCE_HANG_S = 5.0     # stop after this much trailing silence (no speech)
START_WAIT_S = 6         # how long to wait for you to begin
MAX_RECORD_S = 60        # hard cap on a single reply
VAD_AGGRESSIVENESS = 2   # webrtcvad 0-3: higher = more aggressively filters noise

# --- text-to-speech (Kokoro) ------------------------------------------------
# One neural voice for EVERY front-end (desktop, browser, phone). Synthesis
# always happens here on the Mac; clients just play the audio bytes we return,
# so the voice is identical everywhere (no per-device system TTS).
MODELS_DIR = Path(__file__).parent / "models"
KOKORO_MODEL = MODELS_DIR / "kokoro-v1.0.onnx"
KOKORO_VOICES = MODELS_DIR / "voices-v1.0.bin"
TTS_VOICE = "af_heart"   # the chosen voice (Kokoro voice id)
TTS_SPEED = 1.1          # a touch faster than 1.0, ~matches the old `say -r 210`
TTS_LANG = "en-us"
TTS_RATE = 24000         # Kokoro output sample rate (mono float32 -> int16 WAV)

_kokoro = None
_kokoro_lock = threading.Lock()


def _get_kokoro():
    """Lazily build (and cache) the Kokoro engine. Thread-safe."""
    global _kokoro
    if _kokoro is None:
        with _kokoro_lock:
            if _kokoro is None:
                from kokoro_onnx import Kokoro
                _kokoro = Kokoro(str(KOKORO_MODEL), str(KOKORO_VOICES))
    return _kokoro


def warm_tts():
    """Load the model ahead of time so the first announcement isn't slow."""
    try:
        _get_kokoro()
    except Exception:
        pass


def synthesize_wav_bytes(text: str) -> bytes:
    """Render `text` to a complete 24kHz mono 16-bit WAV (in memory) with the
    shared Kokoro voice. Used to stream audio to the browser / phone clients."""
    import io
    import numpy as np
    import soundfile as sf
    samples, sr = _get_kokoro().create(
        text, voice=TTS_VOICE, speed=TTS_SPEED, lang=TTS_LANG)
    pcm = (np.clip(np.asarray(samples), -1.0, 1.0) * 32767).astype(np.int16)
    buf = io.BytesIO()
    sf.write(buf, pcm, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def synthesize_wav(text: str) -> str:
    """Render `text` to a temp WAV file and return its path (caller deletes).
    Used by the desktop app, which plays it locally with `afplay`."""
    fd = tempfile.NamedTemporaryFile(prefix="tts_", suffix=".wav", delete=False)
    fd.write(synthesize_wav_bytes(text))
    fd.close()
    return fd.name


class SpeechDetector:
    """Voice-activity-based end-of-speech detector. Feed it 16k mono int16 PCM
    bytes; it answers "are you still talking?" by recognizing *speech* (not just
    loudness), so steady background noise doesn't keep it listening forever.

    Usage:
        det = SpeechDetector()
        done = det.feed(pcm_chunk)   # True once you've finished speaking
        ... det.started ...          # has any speech happened yet?
        wav = frames_to_wav(det.frames)
    """

    FRAME_MS = 20
    _FRAME_BYTES = int(IN_RATE * (FRAME_MS / 1000.0)) * 2   # 20ms @16k int16 = 640

    def __init__(self, aggressiveness=VAD_AGGRESSIVENESS, hang_s=SILENCE_HANG_S):
        self._vad = webrtcvad.Vad(aggressiveness)
        self._hang_s = hang_s
        self._buf = b""
        self.frames = []            # all raw audio of this utterance (for the WAV)
        self.started = False        # has real speech begun?
        self._silence_s = 0.0

    def feed(self, pcm_bytes) -> bool:
        """Add audio. Returns True when end-of-speech is detected."""
        self.frames.append(pcm_bytes)
        self._buf += pcm_bytes
        while len(self._buf) >= self._FRAME_BYTES:
            frame = self._buf[:self._FRAME_BYTES]
            self._buf = self._buf[self._FRAME_BYTES:]
            try:
                speech = self._vad.is_speech(frame, IN_RATE)
            except Exception:
                speech = False
            if speech:
                self.started = True
                self._silence_s = 0.0
            elif self.started:
                self._silence_s += self.FRAME_MS / 1000.0
                if self._silence_s >= self._hang_s:
                    return True
        return False

# --- local speech-to-text ---------------------------------------------------
# Each process loads its own model instance; "base.en" is fast and accurate.
_whisper = WhisperModel("base.en", device="cpu", compute_type="int8")

# Whisper tends to "hallucinate" these on near-silence — drop them.
_HALLUCINATIONS = {"you", "thank you", "thanks for watching", "bye", ".", ""}


def transcribe(wav_path: str, hint_names=()) -> str:
    # `hint_names` biases Whisper toward the names of whoever you're talking to,
    # so it spells "Arvind"/"Hassan" right instead of guessing ("Ireland").
    prompt = None
    if hint_names:
        prompt = "The following names may be spoken: " + ", ".join(hint_names) + "."
    segments, _ = _whisper.transcribe(
        wav_path, beam_size=1, language="en", initial_prompt=prompt)
    parts = []
    for s in segments:
        t = s.text.strip()
        if t.lower().strip(" .!?,") in _HALLUCINATIONS:
            continue
        parts.append(t)
    return " ".join(parts).strip()


def frames_to_wav(frames) -> str:
    """Write 16k mono int16 PCM byte chunks to a temp WAV; return its path."""
    path = tempfile.mktemp(suffix=".wav")
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(IN_RATE)
        wf.writeframes(b"".join(frames))
    return path


# --- live typing indicator (via the system log — headless, no SIP/window) ---
# The iMessage daemon `imagent` logs "isTypingIndicator: YES/NO" whether or not
# the Messages app is open. We stream those lines and keep a live flag.
_typing = {"active": False, "ts": 0.0}
_monitor_started = False


def _typing_monitor():
    cmd = ["log", "stream", "--level", "info", "--style", "compact",
           "--predicate",
           'process == "imagent" AND eventMessage CONTAINS "isTypingIndicator"']
    while True:
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, bufsize=1)
            for line in proc.stdout:
                if "isTypingIndicator: YES" in line:
                    _typing["active"], _typing["ts"] = True, time.time()
                elif "isTypingIndicator: NO" in line:
                    _typing["active"], _typing["ts"] = False, time.time()
        except Exception:
            time.sleep(2)


def start_typing_monitor():
    """Begin watching the system log for typing events (idempotent)."""
    global _monitor_started
    if not _monitor_started:
        _monitor_started = True
        threading.Thread(target=_typing_monitor, daemon=True).start()


def is_typing_now() -> bool:
    """True if someone is currently typing an iMessage to you. Headless: works
    with Messages closed, no SIP, no Accessibility. Deterministic 'done' signal."""
    return _typing["active"]


# --- typing indicator via Accessibility (legacy fallback; needs a window) ----
MESSAGES_BUNDLE = "com.apple.MobileSMS"
_TYPING_RE = re.compile(r"^(.*?)\s+is typing\b", re.IGNORECASE)


def _messages_pid():
    if not _AX_OK:
        return None
    for app in NSWorkspace.sharedWorkspace().runningApplications():
        if app.bundleIdentifier() == MESSAGES_BUNDLE:
            return app.processIdentifier()
    return None


def _ax(el, name):
    err, val = AXUIElementCopyAttributeValue(el, name, None)
    return val if err == 0 else None


def _collect_typing(el, depth, found):
    if el is None or depth > 16:
        return
    if (_ax(el, kAXRoleAttribute) or "") == "AXStaticText":
        text = str(_ax(el, kAXValueAttribute) or
                   _ax(el, kAXDescriptionAttribute) or "")
        m = _TYPING_RE.match(text.strip())
        if m:
            found.add(m.group(1).strip().lower())
    for c in (_ax(el, kAXChildrenAttribute) or []):
        _collect_typing(c, depth + 1, found)


def who_is_typing() -> set:
    """Names currently shown as 'is typing' in Messages (lowercased). Empty if
    Messages isn't running, nobody's typing, or Accessibility isn't granted.
    Deterministic 'are they done?' signal — no timer, no guessing."""
    pid = _messages_pid()
    if not pid:
        return set()
    found = set()
    try:
        _collect_typing(AXUIElementCreateApplication(pid), 0, found)
    except Exception:
        pass
    return found


# --- reading incoming iMessages --------------------------------------------
def latest_incoming_rowid(include_self: bool = False) -> int:
    where = "" if include_self else "WHERE is_from_me = 0"
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        row = db.execute(f"SELECT MAX(ROWID) FROM message {where}").fetchone()
        return row[0] or 0
    finally:
        db.close()


def _decode_attributed_body(blob):
    """Extract the message text from the `attributedBody` typedstream blob, used
    when the plain `text` column is NULL (common on modern macOS)."""
    if not blob:
        return None
    try:
        data = bytes(blob)
        marker = b"NSString"
        i = data.find(marker)
        if i == -1:
            return None
        i += len(marker)
        # Skip the class/encoding bytes to the length-prefixed UTF-8 payload.
        i = data.find(b"+", i)
        if i == -1:
            return None
        i += 1
        length = data[i]
        i += 1
        if length == 0x81:                 # 2-byte little-endian length prefix
            length = data[i] | (data[i + 1] << 8)
            i += 2
        return data[i:i + length].decode("utf-8", "ignore") or None
    except Exception:
        return None


def fetch_message(rowid: int):
    """Return (sender_handle, text) for a given message ROWID."""
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        row = db.execute(
            "SELECT h.id, m.text, m.attributedBody FROM message m "
            "LEFT JOIN handle h ON m.handle_id = h.ROWID WHERE m.ROWID = ?",
            (rowid,),
        ).fetchone()
        if not row:
            return (None, None)
        text = row[1] or _decode_attributed_body(row[2])
        return (row[0] or "you", text)
    finally:
        db.close()


def fetch_messages_since(rowid: int, include_self: bool = False):
    """Every new incoming message after `rowid`, oldest first, as
    (ROWID, sender, text, chat_guid) — chat_guid lets us reply to the right
    conversation (the group, not just the person). None skipped."""
    extra = "" if include_self else " AND m.is_from_me = 0"
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT m.ROWID, h.id, m.text, c.guid FROM message m "
            "LEFT JOIN handle h ON m.handle_id = h.ROWID "
            "LEFT JOIN chat_message_join cmj ON cmj.message_id = m.ROWID "
            "LEFT JOIN chat c ON c.ROWID = cmj.chat_id "
            f"WHERE m.ROWID > ?{extra} ORDER BY m.ROWID ASC",
            (rowid,),
        ).fetchall()
        return [(r[0], r[1] or "you", r[2], r[3]) for r in rows]
    finally:
        db.close()


def chat_participant_names(chat_guid: str):
    """Saved contact names of everyone in a chat (for transcription hints)."""
    if not chat_guid:
        return []
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        handles = db.execute(
            "SELECT h.id FROM chat c "
            "JOIN chat_handle_join chj ON chj.chat_id = c.ROWID "
            "JOIN handle h ON h.ROWID = chj.handle_id WHERE c.guid = ?",
            (chat_guid,),
        ).fetchall()
    except Exception:
        handles = []
    finally:
        db.close()
    names = []
    for (hid,) in handles:
        n = contact_name(hid)
        if n and n != hid and n not in names:
            names.append(n)
    return names


# --- contact name lookup ----------------------------------------------------
_name_cache: dict = {}


def _addressbook_dbs():
    base = Path.home() / "Library" / "Application Support" / "AddressBook"
    return list(base.glob("AddressBook-v22.abcddb")) + \
        list(base.glob("Sources/*/AddressBook-v22.abcddb"))


def contact_name(handle: str) -> str:
    """Saved contact name for a phone/email handle, or the handle if no match.
    Phones match on digits only (ignores +1, spaces, dashes)."""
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
        except Exception:
            pass
        finally:
            db.close()
        if found:
            break
    name = found or handle
    _name_cache[handle] = name
    return name


# --- sending ----------------------------------------------------------------
def _send_applescript(target_clause: str, text: str):
    """Run the send with focus-restore so Messages doesn't pop to the front."""
    safe = text.replace('\\', '\\\\').replace('"', '\\"')
    script = f'''
    set frontApp to ""
    try
        tell application "System Events" to set frontApp to ¬
            name of first process whose frontmost is true
    end try
    tell application "Messages"
        set svc to 1st account whose service type = iMessage
        send "{safe}" to {target_clause}
    end tell
    if frontApp is not "" and frontApp is not "Messages" then
        try
            tell application "System Events" to ¬
                set frontmost of process frontApp to true
        end try
    end if'''
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.returncode, r.stderr.strip()


def send_imessage(handle: str, text: str):
    """Send to a single person (1:1)."""
    return _send_applescript(f'participant "{handle}" of svc', text)


def send_to_chat(chat_guid: str, text: str, fallback_handle: str = None):
    """Reply to the originating conversation — the GROUP chat, not just the
    sender. Falls back to the person if there's no chat GUID."""
    if chat_guid:
        rc, err = _send_applescript(f'chat id "{chat_guid}"', text)
        if rc == 0:
            return rc, err
        # Some 1:1 GUIDs aren't directly addressable — fall back to the person.
        if fallback_handle:
            return send_imessage(fallback_handle, text)
        return rc, err
    if fallback_handle:
        return send_imessage(fallback_handle, text)
    return 1, "no chat or handle"
