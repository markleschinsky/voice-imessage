# Putting the app on your iPhone (free, no $99 account)

You'll do this once in Xcode. It looks like a lot of steps, but each is a click.
Take it slow — if anything looks different than described, stop and ask me.

## Before you start
- Xcode finished installing (open it once; accept the license if asked).
- Your iPhone and Mac are on the **same Wi-Fi**.
- The relay is running on the Mac: double-click **Start Relay (test).command**.
  It prints your Mac's IP and token — these are already pre-filled in the app,
  but if your Mac IP isn't `10.27.16.133`, note the new one.

## 1. Create the project
1. Open **Xcode** → **Create New Project** (or File → New → Project).
2. Choose **iOS** → **App** → **Next**.
3. Product Name: **VoiceRelay**
   Interface: **SwiftUI**, Language: **Swift**. Leave the rest default → **Next**.
4. Pick any folder to save it (e.g. Desktop) → **Create**.

## 2. Add the code
Xcode made a few starter files. Replace their contents with mine:
1. In the left sidebar, click **VoiceRelayApp.swift** → select all (Cmd+A) →
   delete → paste the contents of this folder's `VoiceRelayApp.swift`.
2. Same for **ContentView.swift** → paste my `ContentView.swift`.
3. Right-click the yellow **VoiceRelay** folder → **New File… → Swift File** →
   name it **RelayClient** → paste my `RelayClient.swift`.

## 3. Permissions the app needs
1. Click the blue **VoiceRelay** project at the very top of the sidebar.
2. Select the **VoiceRelay** target → **Info** tab.
3. Hover any row, click **+**, and add these two keys:
   - **Privacy - Microphone Usage Description** → value: `Voice replies`
   - Key: **App Transport Security Settings** → inside it add
     **Allow Arbitrary Loads = YES** (lets it reach your Mac over plain Wi-Fi).
4. Go to the **Signing & Capabilities** tab → click **+ Capability** →
   add **Background Modes** → check **Audio, AirPlay, and Picture in Picture**.

## 4. Sign with your free Apple ID
1. Still in **Signing & Capabilities**: check **Automatically manage signing**.
2. **Team** dropdown → **Add an Account…** → sign in with your Apple ID
   (the free one is fine) → close that window.
3. Back in Team, pick your name (Personal Team). If it complains the bundle ID
   is taken, change **Bundle Identifier** to something unique like
   `com.mark.voicerelay2`.

## 5. Run it on your phone
1. Plug your iPhone into the Mac with a cable. Unlock it; tap **Trust** if asked.
2. At the top of Xcode, click the device dropdown and pick **your iPhone**.
3. Press the **▶︎ Run** button (or Cmd+R).
4. First time: on the **iPhone**, go to **Settings → General → VPN & Device
   Management** → tap your Apple ID → **Trust**. Then press Run again.

## 6. Use it
1. Make sure **Start Relay (test).command** is running on the Mac.
2. Open the **VoiceRelay** app on your phone → tap **Connect** → allow the mic.
   You should hear "Relay connected."
3. Text yourself — your phone reads it aloud, you speak your reply, the Mac
   sends it. All over your Wi-Fi.

## Notes / known limits (we'll tackle next)
- **Same Wi-Fi only** for now (no remote yet).
- The app must be **open** to receive — true background/always-on comes after
  this works (it needs push notifications + more capabilities).
- Free signing means the app **stops working after 7 days** — just press Run
  from Xcode again to refresh it.
- If your Mac's Wi-Fi IP changes, type the new IP into the app's Mac IP field.
