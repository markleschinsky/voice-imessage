# Accessibility-Tree Insights (Messages app)

Findings from probing the macOS **Accessibility (AX) tree** of the Messages app
(`ax_probe.py`). The AX tree is a sanctioned, no-SIP, no-private-framework view
of everything Messages renders. It's a goldmine of signals beyond chat.db — but
it requires a rendered Messages window and Accessibility permission. Use it as a
**rich secondary source** alongside the system-log typing detector and chat.db.

> Privacy note (read first): the AX tree exposes the **full content** of every
> visible conversation — deeply personal. Anything built on it must never log,
> store, or transmit message content beyond what's strictly required for the
> immediate action, and users must be told plainly what's read. Treat this as a
> hard product constraint.

## Signals the AX tree exposes (observed)
Each element is `AXRole | roleDescription | description | title | value`.

- **Typing indicator** — `AXStaticText … "<Name> is typing"`. Name format
  **varies**: full name ("Arvind Asokan is typing"), first name only
  ("Arvind is typing"), or contact name. → contact matching must handle
  first-name-only and full-name.
- **Message content + sender + time** — `AXGroup … "<Sender>, <text>, <time>"`
  and `AXTextArea … <text>`. Both your messages ("Your iMessage, …") and theirs.
- **Read / unread state** — the literal token `"Unread"` appears in the element
  string (e.g. "… , Unread, <text>, <time>"). → enables **announce unread-only**.
- **Delivery / read receipts** — `AXStaticText … "Delivered"` (and read states).
- **Reactions / tapbacks** — "You loved …", "<Name> laughed at this",
  "<Name> loved …". → announce richer context ("Arvind loved your message").
- **Edited / unsent messages** — "<Name> unsent a message", edit affordances.
- **Attachments** — "Includes picture", "Attachment: 1 Photo", "Save photo".
- **Links + preview titles** — `AXLink … "<page title>, <domain>, 1 image"`,
  plus `AXGenericElement` for the domain/title.
- **Group vs 1:1** — window titles are the chat name ("Arvind & Nate",
  "Muhil & Shawn") for groups vs a person's name for 1:1.
- **Conversation list** — pinned chats, per-chat last-message preview, summaries
  (Apple Intelligence "Summary, …"), muted state ("Muted").
- **Image understanding** — Quick Look exposes **OCR'd text** of images and an
  "Analyze Image" affordance, so the *contents* of incoming photos/screenshots
  are partially readable. → describe incoming images/articles aloud (later).
- **Per-keystroke draft** — the compose field (`AXTextField "Message"`) updates
  character-by-character; the probe also shows the live in-progress message.

## Product opportunities (ranked)
1. **Announce reactions & receipts** — "Arvind loved your last message",
   "delivered/read". Cheap, high-delight, pure-AX, no new permissions beyond
   Accessibility. Good next feature.
2. **Unread-only mode** — only read messages still marked "Unread"; skip ones you
   already saw on another device. Reduces noise massively.
3. **Describe attachments** — detect "Includes picture"/link previews and speak
   the link's title/domain ("Arvind sent an article: '<title>' from cnbc.com");
   later, OCR/Analyze-Image to summarize photos.
4. **Smarter end-of-burst** — combine the system-log typing signal with the AX
   "Unread" count and the live draft to know not just *that* they're typing but
   *how much* is queued.
5. **AX as a fallback reader** — if chat.db access ever breaks (OS update, FDA
   revoked), the AX tree can recover sender/text/time without the DB.
6. **Edit/unsent awareness** — if a message is unsent before you reply, drop it
   from the queue so you don't reply to something they retracted.

## Practical gotchas
- **Needs a rendered window** — AX only sees what Messages is drawing; a fully
  closed Messages app yields nothing (this is why typing detection uses the
  system log instead, which works headless).
- **Huge, noisy tree** — the full app tree is thousands of elements and changes
  constantly (every keystroke, menu open, hover). Scope queries to the focused
  conversation / specific roles; don't walk the whole tree at high frequency.
- **Name normalization** — match contacts on first-name and full-name; strip
  "Unread"/"Muted"/"Summary" tokens before parsing sender/text.
- **Quick Look / dialogs leak in** — open previews, Writing Tools, and context
  menus add transient elements; filter by the conversation window.

## How this complements the two existing signals
- **System log (`imagent`)** → headless "is anyone typing?" (no window needed).
- **chat.db** → durable message history, chat GUIDs, contact joins.
- **AX tree (this doc)** → live UI richness: read/unread, reactions, receipts,
  attachments, link/image content — when a Messages window is present.

## Status
Insights captured; none of items 1–6 are built yet. Typing detection currently
uses the system log (see `ARCHITECTURE.md` / `imessage_core.py`). The legacy
AX-based `who_is_typing()` in the core demonstrates AX reads in practice.
