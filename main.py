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
import subprocess
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import pyaudio
import rumps

# Shared "brain" used by both this desktop app and the mobile relay.
import imessage_core as core
from imessage_core import (
    IN_RATE, CHUNK, START_WAIT_S, MAX_RECORD_S,
    contact_name, chat_participant_names, fetch_messages_since,
    latest_incoming_rowid, transcribe, is_typing_now, start_typing_monitor,
)

LOG_FILE = Path(__file__).parent / "debug.log"


def log(msg: str):
    line = f"{datetime.now():%H:%M:%S}  {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")


TICK_S = 0.4       # how often we check for new texts + whether they're done
GRACE_S = 0.6      # flush this long after typing stops (also the fallback when
                   # there's no typing indicator, e.g. green-bubble SMS)


def send_imessage(handle: str, text: str):
    rc, err = core.send_imessage(handle, text)
    log("send osascript OK" if rc == 0 else f"send FAILED rc={rc} err={err!r}")


DING = "/System/Library/Sounds/Glass.aiff"     # "ready to listen" cue (local)


def announce(text: str):
    # Shared Kokoro neural voice (synthesized in the core), played locally.
    # Same voice the phone/browser clients hear. Falls back to the system
    # `say` voice if synthesis ever fails, so an announcement is never dropped.
    try:
        wav = core.synthesize_wav(text)
        subprocess.run(["afplay", wav])
        try:
            os.remove(wav)
        except OSError:
            pass
    except Exception:
        log("TTS synth failed; falling back to `say`:\n" + traceback.format_exc())
        subprocess.run(["say", "-r", "210", text])


def ding():
    # Non-blocking so recording can start right at the chime. Volume boosted a
    # bit since opening the mic puts AirPods in quieter headset mode.
    subprocess.Popen(["afplay", "-v", "2", DING])


TYPING_TICK = "/System/Library/Sounds/Tink.aiff"   # soft "they're still typing" cue


def typing_tick():
    subprocess.Popen(["afplay", "-v", "0.25", TYPING_TICK])


# --- the voice loop ---------------------------------------------------------
write_wav = core.frames_to_wav   # shared WAV writer


def do_announce(label, text):
    """Read a message aloud — no chime, no recording. `label` is the contact
    name to prefix (first message of a burst) or None for follow-ups."""
    set_stage(ICON_ON)
    announce(f"{label}. {text}" if label else text)


def do_reply(sender, chat_guid, test):
    """Chime, record your spoken reply, transcribe, and send it to the
    originating conversation (the group chat if it is one, else the person).
    Only runs once the sender has finished typing their whole burst."""
    # Open the mic first, let the AirPods headset-mode switch settle (~0.4s,
    # discarded), then chime and record together.
    pa = pyaudio.PyAudio()
    dev = mic_index_for(APP.mic if APP else None)
    mic = pa.open(format=pyaudio.paInt16, channels=1, rate=IN_RATE,
                  input=True, input_device_index=dev, frames_per_buffer=CHUNK)
    for _ in range(int(IN_RATE / CHUNK * 0.4)):
        mic.read(CHUNK, exception_on_overflow=False)
    set_stage(ICON_RECORD)  # icon: now recording your reply
    ding()  # your cue to start talking
    # Skip the chime period so the tone doesn't trip the voice detector.
    for _ in range(int(IN_RATE / CHUNK * 0.9)):
        mic.read(CHUNK, exception_on_overflow=False)

    cps = IN_RATE / CHUNK
    start_chunks = int(START_WAIT_S * cps)
    det = core.SpeechDetector()
    for i in range(int(MAX_RECORD_S * cps)):
        data = mic.read(CHUNK, exception_on_overflow=False)
        if det.feed(data):
            break                       # you finished talking
        if not det.started and i >= start_chunks:
            break                       # you never spoke
    mic.close(); pa.terminate()

    if not det.started:
        log("listening done; no speech — treating as no reply")
        return
    wav = write_wav(det.frames)
    # Bias transcription toward the names of who you're talking to (sender +
    # group members), so it spells "Arvind"/"Hassan" right.
    hints = []
    s_name = contact_name(sender)
    if s_name and s_name != sender:
        hints.append(s_name)
    for n in chat_participant_names(chat_guid):
        if n not in hints:
            hints.append(n)
    reply = transcribe(wav, hints)
    try:
        os.remove(wav)
    except OSError:
        pass

    log(f"drafted reply={reply!r} (hints={hints})")
    if reply and APP:
        APP.bump_stats(words=len(reply.split()))     # tally words transcribed
    if reply and sender and sender != "you":
        if APP:
            APP.last_sent = reply       # so we skip our own reply (test mode)
            APP.last_named = None       # next message from them = fresh turn = name
        set_stage(ICON_SEND)
        rc, err = core.send_to_chat(chat_guid, reply, fallback_handle=sender)
        if rc == 0:
            if APP:
                APP.bump_stats(sent=1)               # tally texts sent
            log(f"sent to chat {chat_guid!r}")
        else:
            log(f"send FAILED: {err!r}")
    else:
        log("NOT sent (empty reply or sender is 'you')")


# Single worker so announcements and the reply prompt never overlap, and play in
# the order they were queued: announce… announce… (typing stops) → reply.
import queue
MSG_QUEUE: "queue.Queue" = queue.Queue()


def queue_worker():
    while True:
        item = MSG_QUEUE.get()
        if APP:
            APP.busy = True       # so the typing tick doesn't talk over us
        try:
            kind = item[0]
            if kind == "announce":
                do_announce(item[1], item[2])
            elif kind == "reply":
                do_reply(item[1], item[2], item[3])
        except Exception:
            log("ERROR in worker:\n" + traceback.format_exc())
        finally:
            if APP:
                APP.busy = False
            set_stage(ICON_ON if (APP and APP.on) else ICON_OFF)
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
            "mic": d.get("mic"),                # device name, or None for default
            "words": d.get("words", 0),         # running tally: words transcribed
            "texts": d.get("texts", 0)}         # running tally: texts sent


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
        self.words, self.texts = st["words"], st["texts"]   # running tallies
        self.last_sent = None          # text of our last reply (skip self-echo)
        self.last_seen = latest_incoming_rowid(self.test)
        self.active_sender = None      # who we're currently in a conversation with
        self.active_chat = None        # chat GUID to reply into (group or 1:1)
        self.last_named = None         # last sender we spoke the name for
        self.reply_armed_at = None     # when to prompt your reply (None = not armed)
        self.busy = False              # worker is announcing/recording right now
        self.last_tick_sound = 0       # last time we played the "still typing" cue
        self.timer = rumps.Timer(self.tick, TICK_S)
        # Build the menu explicitly so the grayed-out tally sits at the very top.
        # A MenuItem with no callback renders disabled/gray.
        self.stats_item = rumps.MenuItem(self._stats_title())
        self.menu = [
            self.stats_item,
            rumps.separator,
            "Toggle listening",
            "Test mode (use my own texts)",
        ]
        self._build_mic_menu()
        try:
            self.menu["Test mode (use my own texts)"].state = self.test
        except KeyError:
            pass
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
            {"on": self.on, "test": self.test, "mic": self.mic,
             "words": self.words, "texts": self.texts}))

    def _stats_title(self):
        return f"{self.words:,} words transcribed · {self.texts:,} texts sent"

    def bump_stats(self, words=0, sent=0):
        # Tiny: two int adds, a title set, one small file write. Called off the
        # hot path (after a reply is transcribed/sent).
        self.words += words
        self.texts += sent
        self.stats_item.title = self._stats_title()
        self._save()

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

    def tick(self, _):
        if not self.on:
            return
        now = time.time()
        # 1) Read each new text aloud IMMEDIATELY (no chime yet). Each new message
        #    also cancels any armed reply — they're clearly still going.
        try:
            new = fetch_messages_since(self.last_seen, self.test)
        except Exception:
            log("ERROR reading DB:\n" + traceback.format_exc())
            return
        for rowid, sender, text, chat_guid in new:
            self.last_seen = max(self.last_seen, rowid)
            if not (sender and text):
                continue
            if text == self.last_sent:       # skip our own reply (test mode)
                continue
            # Say the name only the first time this person texts before you reply;
            # stay nameless for every follow-up until you've sent a reply (which
            # resets last_named), even though the typing bubble drops between msgs.
            if sender != self.last_named:
                name = contact_name(sender)
                label = name if name != sender else "New message"
                self.last_named = sender
            else:
                label = None
            MSG_QUEUE.put(("announce", label, text))
            self.active_sender = sender
            self.active_chat = chat_guid     # reply into this conversation
            self.reply_armed_at = None       # new message → don't prompt yet
            log(f"announce text from {sender!r} (name={'yes' if label else 'no'})")

        # 2) Only once they've STOPPED typing (headless system-log signal) for a
        #    short grace, prompt your spoken reply — then the conversation resets.
        if not self.active_sender:
            return
        if is_typing_now():
            self.reply_armed_at = None       # still typing → keep reading, no chime
            # Not silent while they type: a soft cue every ~1.5s (when idle).
            if not self.busy and MSG_QUEUE.empty() and now - self.last_tick_sound > 1.5:
                typing_tick()
                self.last_tick_sound = now
        elif self.reply_armed_at is None:
            self.reply_armed_at = now + GRACE_S
        elif now >= self.reply_armed_at:
            log(f"done typing — prompting reply to {self.active_sender!r}")
            MSG_QUEUE.put(("reply", self.active_sender, self.active_chat, self.test))
            self.active_sender = None
            self.active_chat = None
            self.reply_armed_at = None


if __name__ == "__main__":
    start_typing_monitor()    # headless typing detector (system log)
    threading.Thread(target=core.warm_tts, daemon=True).start()  # preload Kokoro
    threading.Thread(target=queue_worker, daemon=True).start()
    App().run()
