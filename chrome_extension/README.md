# Live Text Bridge Extension (Chrome)

This extension captures visible caption/transcript-like text from webpages and forwards it to the local Python bridge.

## Install (Developer mode)

1. Open `chrome://extensions`.
2. Enable `Developer mode`.
3. Click `Load unpacked`.
4. Select the `chrome_extension/` folder from this project.

## Runtime behavior

1. It runs on all regular webpage tabs (`<all_urls>`).
2. It scans for visible caption/transcript containers and sends detected lines to:
   - `http://127.0.0.1:8765/caption`
3. Click the extension icon to toggle ON/OFF (badge shows `ON` or `OFF`).

## Important limitation (Chrome Live Caption)

Chrome's accessibility "Live Caption" is browser UI, not webpage DOM.
Because of that, this extension cannot read that overlay directly.
It only captures caption/transcript text rendered inside the webpage itself.

If you need Chrome Live Caption overlay text, use the app mode:

`python scripts/run_realtime.py --capture-source screen_ocr`

which performs OCR over a screen region instead of webpage DOM extraction.

## Optional settings (advanced)

The extension stores these keys in `chrome.storage.local`:

- `bridge_enabled` (boolean)
- `bridge_endpoint` (string)
- `bridge_token` (string)

You can change them from the service worker console if needed.
