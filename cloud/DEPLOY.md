# Deploy the cloud relay (remote access, no local network)

This puts a tiny always-on server on the internet so your phone reaches your Mac
from anywhere. You deploy it once. Recommended host: **Fly.io** (reliable
always-on small VM). Railway/Render also work.

## What you'll end up with
- A public URL like `https://voice-imessage-relay.fly.dev`
- A secret `RELAY_TOKEN` shared by the Mac and the phone app
- The phone connects to `wss://<your-domain>/ws?token=…&role=phone`
- The Mac dials out to `wss://<your-domain>/ws?token=…&role=mac`

## Deploy to Fly.io
1. **Install the Fly CLI** (one line in Terminal):
   `curl -L https://fly.io/install.sh | sh`
   then open a new Terminal so `flyctl` is on your PATH.
2. **Sign up / log in:** `fly auth signup` (or `fly auth login`). Free to start;
   a small always-on machine is ~a few $/mo.
3. From this `cloud/` folder: `cd` into it, then **`fly launch --no-deploy`**.
   - When asked, accept the app name (or pick your own) and a region near you.
   - It uses the included `fly.toml` (already set to stay always-on).
4. **Set your secret token** (make up a long random string):
   `fly secrets set RELAY_TOKEN=your-long-random-secret`
5. **Deploy:** `fly deploy`
6. **Get your URL:** `fly status` → note the hostname, e.g.
   `voice-imessage-relay.fly.dev`. Test it: open
   `https://<that-host>/` in a browser — it should say **"relay up"**.

## Point the Mac and phone at it
- **Mac:** edit `voice-imessage/cloud/link.conf`:
  ```json
  { "url": "wss://<your-host>", "token": "your-long-random-secret" }
  ```
  Then double-click **Start Cloud Link.command** (Terminal needs Full Disk
  Access, like the other launchers). It prints "connected to cloud relay".
- **Phone:** in the VoiceRelay app, set **Relay domain** = `<your-host>` and
  **Token** = the same secret, then tap **Connect**.

## Notes
- The Mac must still be **awake and online** (the cloud relay only connects the
  two; the Mac does the iMessage work).
- `wss://` is TLS — Fly gives a valid cert automatically, so no iOS ATS
  exemption is needed for the cloud path.
- Pause the menu-bar app while testing the cloud link so they don't both reply
  (`launchctl bootout gui/$(id -u)/com.markleschinsky.voiceimessage`).
- The relay forwards bytes only; it stores nothing and (beyond passing it
  through) never inspects message content.
