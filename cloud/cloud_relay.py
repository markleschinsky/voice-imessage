"""
Cloud relay — the public internet server that connects your phone to your Mac.

Deploy this to any always-on host (Fly.io / Railway / Render). It's a dumb,
secure pipe: your Mac dials OUT to it (no router config needed) and registers as
"mac"; your phone connects as "phone". Whatever one side sends, it forwards to
the other — byte-for-byte. It never sees iMessage content beyond passing it
through, and it stores nothing.

Pairing is by token: one Mac + one phone share a secret RELAY_TOKEN.

Env:
  RELAY_TOKEN   shared secret (set the same on the Mac and in the phone app)
  PORT          provided by the host (defaults to 8080 locally)

Run locally:  RELAY_TOKEN=test python cloud_relay.py
Endpoints:    /ws?token=<t>&role=mac    and    /ws?token=<t>&role=phone
"""

import os

from aiohttp import web

TOKEN = os.environ.get("RELAY_TOKEN", "changeme")
rooms = {}  # token -> {"mac": ws|None, "phone": ws|None}


async def ws_handler(request):
    token = request.query.get("token")
    role = request.query.get("role")
    if token != TOKEN or role not in ("mac", "phone"):
        return web.Response(status=403, text="bad token or role")

    ws = web.WebSocketResponse(max_msg_size=0, heartbeat=30)
    await ws.prepare(request)

    room = rooms.setdefault(token, {"mac": None, "phone": None})
    # Replace any stale connection for this role.
    old = room.get(role)
    if old is not None and not old.closed:
        await old.close()
    room[role] = ws
    other = "phone" if role == "mac" else "mac"
    print(f"{role} connected (token …{token[-4:]})", flush=True)

    try:
        async for msg in ws:
            peer = room.get(other)
            if peer is None or peer.closed:
                continue
            if msg.type == web.WSMsgType.BINARY:
                await peer.send_bytes(msg.data)
            elif msg.type == web.WSMsgType.TEXT:
                await peer.send_str(msg.data)
    finally:
        if room.get(role) is ws:
            room[role] = None
        print(f"{role} disconnected", flush=True)
    return ws


async def health(request):
    return web.Response(text="relay up")


app = web.Application()
app.router.add_get("/", health)
app.router.add_get("/ws", ws_handler)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    print(f"cloud relay listening on :{port}", flush=True)
    web.run_app(app, host="0.0.0.0", port=port)
