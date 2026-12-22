# Veolia Water US — Home Assistant Cookie Helper Extension

A lightweight Manifest V3 browser extension for **Chrome, Edge, Brave, Arc, Vivaldi, and Firefox (140+)** that reads your authenticated `mywater.veolia.us` session cookies (including `HttpOnly` cookies like `SSESS*` and `cf_clearance`) and either copies them for initial Home Assistant setup or pushes them straight into Home Assistant with one click.

> **Security & Privacy:** This extension never automates logins, never bypasses Cloudflare or CAPTCHAs, and never sends data to any third-party server. Your cookies and Home Assistant token are stored locally in your browser and sent only to the Home Assistant URL you configure.

## Install

### Chrome / Edge / Brave / Arc / Vivaldi (Unpacked — ~15 seconds)

1. Download and unzip `veolia-us-cookie-helper.zip` from the [latest GitHub Release](https://github.com/Tecnico1931/veolia-us-ha/releases/latest) (or clone the repo and use the `browser_extension/` folder).
2. Open your browser's Extensions page:
   - Chrome / Arc: `chrome://extensions`
   - Edge: `edge://extensions`
   - Brave: `brave://extensions`
3. Turn on **Developer mode** (top right).
4. Click **Load unpacked** and select the unzipped folder.
5. Pin **Veolia Water US — Home Assistant Cookie Helper** to your toolbar.

### Firefox / LibreWolf / Zen (140+)

**Option 1 — Signed `.xpi` (Permanent install, when attached to the release):**
1. Download `veolia-us-cookie-helper-firefox.xpi` from the [latest GitHub Release](https://github.com/Tecnico1931/veolia-us-ha/releases/latest).
2. Drag and drop the `.xpi` file onto Firefox (or open `about:addons` → gear icon → **Install Add-on From File…**).

**Option 2 — Unsigned `.zip` (Temporary add-on):**
1. Download `veolia-us-cookie-helper-firefox.zip` from the [latest GitHub Release](https://github.com/Tecnico1931/veolia-us-ha/releases/latest) and unzip it.
2. Open `about:debugging#/runtime/this-firefox` in Firefox.
3. Click **Load Temporary Add-on…** and select `manifest.json` inside the unzipped folder.
4. *(Note on persistence)* Standard Firefox removes temporary unsigned add-ons on browser restart. On **Firefox Developer Edition / Nightly / LibreWolf / Zen** (with `xpinstall.signatures.required = false` in `about:config`), you can install the `.zip` permanently via `about:addons` → gear icon → **Install Add-on From File…**.

## Usage

### First-Time Home Assistant Setup (No DevTools Needed)
1. Sign into [`https://mywater.veolia.us`](https://mywater.veolia.us) normally in your browser (complete Cloudflare + Email/SMS OTP).
2. Click the extension toolbar icon — it will show **Session Ready**.
3. Click **Copy for HA Setup** and paste directly into Home Assistant's **Veolia Water US → Browser Session Cookies** setup dialog.

### One-Click Push & Auto-Sync (Requires Veolia Water US `v0.2.0+` in HA)
1. In Home Assistant, open your **Profile → Security → Long-Lived Access Tokens** and create a token (e.g., `Veolia Cookie Helper`).
2. In the extension popup, enter:
   - **Home Assistant URL** (e.g., `https://ha.example.com`)
   - **Long-Lived Access Token**
   - *(Optional)* check **Auto-push cookies whenever I sign into mywater.veolia.us**
3. Click **Push Cookies to Home Assistant** — it calls `veolia_us.update_session` directly, updates your stored session cookies, and triggers an immediate refresh (even automatically recovering an entry waiting on reauthentication).
