# Veolia Water US (`mywater.veolia.us`) for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2025.11%2B-blue.svg)](https://www.home-assistant.io/)

A Home Assistant custom integration (HACS-ready, zero external pip dependencies) for **Veolia North America's `mywater.veolia.us`** customer portal (formerly SUEZ North America).

Because `mywater.veolia.us` AMI smart meters report hourly data with an upstream ~17-hour lag, this integration imports hourly consumption directly into **Home Assistant Recorder external statistics** (`async_add_external_statistics`) so every gallon lines up on its exact hour in the **Home Assistant Energy / Water Dashboard** — alongside live billing, meter register, and usage summary sensors.

---

## Features

- **Home Assistant Energy / Water Dashboard ready**
  - Backfills up to **365 days** of hourly AMI usage (default **90 days**, fetched in **30-day** chunks) into external long-term statistic `veolia_us:water_consumption_<account_id>` (`gal` or `CCF`, `1 CCF = 748 gal`). *(If you switch between `gal` and `CCF` after importing, clear the statistic in Developer Tools → Statistics and press **Re-run full backfill** so prior history matches the new unit.)*
  - Rolling **72-hour rewrite window** on each refresh anchors from your Recorder's existing cumulative sum so `PARTIAL` / delayed intervals finalize cleanly without drift.
  - Handles the `mywater.veolia.us` **DST fall-back quirk** (25-hour days with duplicated `00:00:00`–`01:00:00` rows) so Recorder imports never collide on duplicate UTC timestamps.
  - Optional **Estimated Water Cost** external statistic (`veolia_us:water_cost_<account_id>`, `USD`) derived from your latest bill's marginal consumption rate.
- **Two authentication methods + native HA Reauthentication**
  1. **Browser Session Cookies / Copy as cURL (Recommended when Cloudflare challenges headless logins)** — Sign in normally in your browser, paste a DevTools `Copy as cURL` command or `Cookie` header, and the integration automatically extracts cookies + User-Agent and persists rotated cookies.
  2. **Username & Password + Email/SMS OTP** — Submits the Drupal 11 login form and walks through Email/SMS delivery selection and OTP code entry directly inside Home Assistant's UI when Cloudflare allows direct login from your network.
  - If your session later expires, Home Assistant's built-in **Reauthenticate** banner prompts you to refresh credentials or cookies without losing entities or Energy Dashboard history.
- **18 Sensors + 3 Alert Binary Sensors + 2 Diagnostic Buttons**
  - Usage & Comparisons: `Current bill usage`, `Yesterday usage`, `Last 7 days usage`, `Last 30 days usage`, `7-day daily average`, `30-day daily average`, `Week-over-week usage change` (`%`), `Last billed usage`, `Meter register reading` (`CCF`, `total_increasing`)
  - Leak Detection & Alerts (`binary_sensor`, configurable in **Options**): `Possible water leak` (flags 24+ consecutive non-zero AMI hours or 3 straight days `>= 30%` above your 30-day baseline), `High water usage` (yesterday `>= 50%` above trailing 30-day average), `Stale meter reading` (no new AMI reading in `48+` hours), plus optional **Appliance / irrigation exclusion entities** (e.g. washer cycles or sprinkler zones) so expected laundry/watering days don't trigger false elevated-usage alerts while 24h+ continuous-flow leaks always alert.
  - Billing: `Balance due`, `Payment due date`, `Last payment`, `Last bill consumption charge` (with `effective_rate_per_gallon` / `effective_rate_per_ccf` attributes), `Last bill base charge`, `Last bill fees and taxes`
  - Diagnostics: `Session status`, `Latest meter reading time` (tracks upstream AMI lag), `Unread messages`, `Refresh water data` button, `Re-run full backfill` button, plus PII-redacted **Diagnostics** download.

---

## Installation

### Option 1: Install via HACS (Recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Tecnico1931&repository=veolia-us-ha&category=integration)

Or manually in HACS:

1. In Home Assistant, open **HACS** → **⋮ (top-right menu)** → **Custom repositories**:
   - **Repository:** `https://github.com/Tecnico1931/veolia-us-ha`
   - **Category:** `Integration`
   - Click **Add**, then search for **Veolia Water US (MyWater)** in HACS and click **Download**.
2. **Restart Home Assistant**.

### Option 2: Manual Installation (Direct Copy)

1. Copy the folder `custom_components/veolia_us` into your Home Assistant config directory:
   ```text
   <HA config>/custom_components/veolia_us/
   ```
   (For example, `/config/custom_components/veolia_us/` on Home Assistant OS, or alongside `configuration.yaml` in Docker/Core.)
2. **Restart Home Assistant**.

---

## Setup in Home Assistant

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=veolia_us)

1. Click the badge above (or go to **Settings → Devices & services → Add Integration** and search for **Veolia Water US (MyWater)**).
2. Choose your authentication method:

### Method A: Browser Session Cookies (Easiest with our Cookie Helper Extension)

Use the included **[Veolia Water US — Cookie Helper Browser Extension](browser_extension/README.md)** (Chrome, Edge, Brave, Arc, Vivaldi, and Firefox 140+) — no DevTools required:

1. Download `veolia-us-cookie-helper.zip` (Chromium) or `veolia-us-cookie-helper-firefox.zip` (Firefox) from the [latest Release](https://github.com/Tecnico1931/veolia-us-ha/releases/latest) and install it per the [extension README](browser_extension/README.md).
2. Sign into [`https://mywater.veolia.us`](https://mywater.veolia.us) normally (completing Cloudflare + Email/SMS OTP).
3. Click the extension toolbar icon → **Copy for HA Setup** → paste directly into Home Assistant's **Browser Session Cookies** step.
4. *(1-click Push Cookies or Direct Browser Data Sync)* Enter your Home Assistant URL and a Long-Lived Access Token inside the extension popup:
   - **Sync Data to HA (`v0.7.0+`):** Fetches `/account-summary`, bill detail, and hourly/daily CSVs right inside your authenticated browser and posts them directly to `veolia_us.import_data` — works even when Cloudflare returns `HTTP 403` to Home Assistant's Python client without issuing a `cf_clearance` cookie.
   - **Push Cookies:** Pushes fresh cookies directly to `veolia_us.update_session` (or enable **Auto-push cookies whenever I sign into mywater.veolia.us**) so Home Assistant can poll automatically whenever Cloudflare allows it.

*(Manual DevTools fallback: sign into `mywater.veolia.us`, open DevTools → Network → reload `/account-summary` → right-click `account-summary` → **Copy as cURL** → paste into Home Assistant.)*

#### Session Keep-Alive & Updating Cookies via `curl`
- **Automatic Session Keep-Alive (`v0.3.2+`):** By default, the integration resets Drupal's `autologout` timer (`/autologout_ajax_set_last`) and fetches a lightweight authenticated page (`/user-myprofile`) every **15 minutes** (auto-adapting to `<= 45%` of the portal's `drupalSettings.autologout.timeout`, which is 4 hours / `14400s` on NJ accounts; configurable under **Configure → Session keep-alive ping interval**, `0` to disable), persisting any rotated `Set-Cookie` headers without reloading the integration.
- **Push fresh cookies from any terminal / script via `curl`:**
  ```bash
  curl -X POST "https://<YOUR_HA_URL>/api/services/veolia_us/update_session" \
    -H "Authorization: Bearer <YOUR_HA_LONG_LIVED_TOKEN>" \
    -H "Content-Type: application/json" \
    -d '{"cookies": "_cfuvid=...; SSESS...=...", "refresh": true}'
  ```

### Method B: Username & Password (+ Email/SMS OTP)

1. Select **Username & Password (+ Email/SMS OTP if allowed by Cloudflare)**.
2. Enter your `mywater.veolia.us` username/email and password.
3. If Veolia prompts for **Email/SMS verification**, Home Assistant will show a step to pick Email/SMS (if asked) and enter your one-time code, with **Remember this device** enabled.
4. If Cloudflare challenges direct HTTP login from your Home Assistant host, the flow will report a clear `cloudflare_blocked` message — switch to **Method A** above.

---

## Add to the Home Assistant Energy / Water Dashboard

[![Open your Home Assistant instance and show your Energy configuration panel.](https://my.home-assistant.io/badges/config_energy.svg)](https://my.home-assistant.io/redirect/config_energy/)

1. Open **Settings → Dashboards → Energy** using the badge above.
2. Under **Water consumption**, click **Add water source**.
3. Select the external statistic:
   - `veolia_us:water_consumption_<your_account_id>` (**Veolia Water Consumption**)
4. *(Optional)* To also track estimated hourly water cost:
   - Open **Settings → Devices & services → Veolia Water US → Configure**, enable **Also import estimated hourly water cost statistics (USD)**, and press the **Re-run full backfill** button.
   - In the Energy Dashboard water source dialog, select **Use an entity tracking the total costs** → `veolia_us:water_cost_<your_account_id>`.

---

## Diagnostic Probe CLI (Optional)

You can test your session cookies or login directly from a terminal (all account/meter IDs are redacted in output):

```bash
# Using a saved 'Copy as cURL' or Cookie header file:
python3 scripts/probe_portal.py --cookie-file /path/to/curl.txt --tz America/New_York

# Or testing direct login (+ interactive Email/SMS OTP):
python3 scripts/probe_portal.py --username you@example.com --tz America/New_York
```

*(Note: the standalone CLI uses `aiohttp`, which is already bundled inside Home Assistant; to run it on your laptop outside HA, run `pip install aiohttp`.)*

---

## Running Unit Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## Credits & References

- Architecture & HA Recorder external-statistics pattern inspired by [Matbe34/veoliaHA](https://github.com/Matbe34/veoliaHA) (Veolia Spain / Liferay portals).
- Compared against [tetienne/veolia-custom-component](https://github.com/tetienne/veolia-custom-component) (Veolia France) and legacy US scraper [tommywestside/water-usage-importer](https://github.com/tommywestside/water-usage-importer).
