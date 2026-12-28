# ReCall browser extension

Highlight text on any page, right-click, **Capture to ReCall**. The page's address is saved
with it, and a notification says what was added.

## Install

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and choose this folder.

With the backend on `localhost:8000` and no `API_KEY`, that is all. Otherwise open the
extension's settings, enter the address and key, and allow access when Chrome asks.

## What it can access

It reads a page only when you use the menu item, and sends the text only to the address in
its settings. The key is stored on this computer and is not synced to your browser account.

| File | What |
|---|---|
| `background.js` | Menu item and capture |
| `popup.*`, `options.*` | Status window and settings |
| `api.js` | Shared calls to ReCall |
