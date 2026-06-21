"""
Accessibility probe — find the iMessage "typing…" indicator in the Messages
app's accessibility tree, with no SIP changes and no private frameworks.

It walks the Messages AX tree ~4x/second and prints elements that APPEAR and
DISAPPEAR. Open Messages to a conversation, have someone start/stop typing to
you, and watch for the element that pops in while they type and vanishes when
they stop — that's our deterministic "they're done" signal.

Run via:  Start AX Probe.command   (Terminal needs Accessibility permission)
"""

import time

from AppKit import NSWorkspace
from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementCopyAttributeValue,
    AXIsProcessTrustedWithOptions,
    kAXChildrenAttribute,
    kAXRoleAttribute,
    kAXRoleDescriptionAttribute,
    kAXDescriptionAttribute,
    kAXValueAttribute,
    kAXTitleAttribute,
)

MESSAGES_BUNDLE = "com.apple.MobileSMS"


def ensure_trusted():
    opts = {"AXTrustedCheckOptionPrompt": True}
    if not AXIsProcessTrustedWithOptions(opts):
        print("\n>>> Grant Accessibility to Terminal in the prompt / in")
        print(">>> System Settings → Privacy & Security → Accessibility,")
        print(">>> then re-run this. Waiting…\n")
        while not AXIsProcessTrustedWithOptions(None):
            time.sleep(1)
    print("Accessibility: trusted ✓")


def messages_pid():
    for app in NSWorkspace.sharedWorkspace().runningApplications():
        if app.bundleIdentifier() == MESSAGES_BUNDLE:
            return app.processIdentifier()
    return None


def attr(el, name):
    err, val = AXUIElementCopyAttributeValue(el, name, None)
    return val if err == 0 else None


def walk(el, depth, out):
    if el is None or depth > 14:
        return
    role = attr(el, kAXRoleAttribute) or ""
    rdesc = attr(el, kAXRoleDescriptionAttribute) or ""
    desc = attr(el, kAXDescriptionAttribute) or ""
    title = attr(el, kAXTitleAttribute) or ""
    val = attr(el, kAXValueAttribute)
    val = "" if val is None else str(val)
    sig = f"{role} | {rdesc} | {desc} | {title} | {val}"[:160].strip()
    if sig.strip(" |"):
        out.add(sig)
    children = attr(el, kAXChildrenAttribute) or []
    for c in children:
        walk(c, depth + 1, out)


def snapshot(pid):
    app_el = AXUIElementCreateApplication(pid)
    out = set()
    walk(app_el, 0, out)
    return out


def main():
    ensure_trusted()
    pid = messages_pid()
    if not pid:
        print("Messages app isn't running — open it to a conversation first.")
        return
    print(f"Watching Messages (pid {pid}). Have someone type to you…")
    print("Lines with '+' appeared, '-' disappeared. Look for a typing element.\n")
    prev = snapshot(pid)
    while True:
        time.sleep(0.25)
        cur = snapshot(pid)
        for s in cur - prev:
            print(f"+ {s}")
        for s in prev - cur:
            print(f"- {s}")
        prev = cur


if __name__ == "__main__":
    main()
