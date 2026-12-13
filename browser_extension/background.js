const PORTAL_URL = "https://mywater.veolia.us/account-summary";
const EXCLUDED_PATHS = ["/user/login", "/user/logout"];
const MIN_SYNC_INTERVAL_MS = 10 * 60 * 1000; // 10 minutes debounce unless session/CF cookie changed
const CLEAR_BADGE_ALARM = "veolia_clear_badge";
const COOKIE_DEBOUNCE_ALARM = "veolia_cookie_sync_debounce";

function cookiesToMap(cookies) {
  // Prefer most specific domain and latest expiration when duplicates exist
  const sorted = [...cookies].sort((a, b) => {
    const aHost = (a.domain || "").startsWith(".") ? 0 : 1;
    const bHost = (b.domain || "").startsWith(".") ? 0 : 1;
    if (aHost !== bHost) return aHost - bHost;
    const aLen = (a.domain || "").length;
    const bLen = (b.domain || "").length;
    if (aLen !== bLen) return aLen - bLen;
    return (a.expirationDate || 0) - (b.expirationDate || 0);
  });
  const map = {};
  for (const c of sorted) {
    if (c.name && c.value) {
      map[c.name] = c.value;
    }
  }
  return map;
}

function getSessionSignature(cookieMap) {
  let drupal = "";
  for (const [k, v] of Object.entries(cookieMap)) {
    if (k.startsWith("SSESS") || k.startsWith("SESS")) {
      drupal = `${k}=${v}`;
      break;
    }
  }
  if (!drupal) return "";
  const cf = cookieMap.cf_clearance || "";
  return `${drupal}|cf=${cf}`;
}

async function setBadge(text, color, clearAfterMin = 0.1) {
  await chrome.action.setBadgeBackgroundColor({ color });
  await chrome.action.setBadgeText({ text });
  if (clearAfterMin > 0) {
    chrome.alarms.create(CLEAR_BADGE_ALARM, { delayInMinutes: clearAfterMin });
  }
}

async function tryAutoSync() {
  const cfg = await chrome.storage.local.get([
    "haUrl",
    "haToken",
    "accountId",
    "autoSync",
    "lastSyncAt",
    "lastSessionSig",
  ]);
  if (!cfg.autoSync || !cfg.haUrl || !cfg.haToken) {
    return;
  }

  let originPattern;
  try {
    originPattern = `${new URL(cfg.haUrl).origin}/*`;
  } catch {
    return;
  }
  const hasPerm = await chrome.permissions.contains({ origins: [originPattern] });
  if (!hasPerm) {
    return;
  }

  const cookies = await chrome.cookies.getAll({ url: PORTAL_URL });
  const cookieMap = cookiesToMap(cookies);
  const sessionSig = getSessionSignature(cookieMap);
  if (!sessionSig) {
    return;
  }

  const lastTs = cfg.lastSyncAt ? Date.parse(cfg.lastSyncAt) : 0;
  const elapsed = Date.now() - lastTs;
  if (sessionSig === cfg.lastSessionSig && elapsed < MIN_SYNC_INTERVAL_MS) {
    return;
  }

  const payload = {
    cookies: cookieMap,
    user_agent: navigator.userAgent,
    refresh: true,
  };
  if (cfg.accountId) {
    payload.account_id = cfg.accountId;
  }

  try {
    const resp = await fetch(`${cfg.haUrl}/api/services/veolia_us/update_session`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${cfg.haToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });

    if (resp.ok) {
      await chrome.storage.local.set({
        lastSyncAt: new Date().toISOString(),
        lastSessionSig: sessionSig,
        lastSyncError: "",
      });
      await setBadge("OK", "#16a34a", 0.1);
    } else {
      await chrome.storage.local.set({
        lastSyncError: `Auto-sync failed (HTTP ${resp.status})`,
      });
      await setBadge("!", "#dc2626", 1);
    }
  } catch (err) {
    await chrome.storage.local.set({
      lastSyncError: `Auto-sync error: ${err?.message || err}`,
    });
    await setBadge("!", "#dc2626", 1);
  }
}

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === CLEAR_BADGE_ALARM) {
    void chrome.action.setBadgeText({ text: "" });
  } else if (alarm.name === COOKIE_DEBOUNCE_ALARM) {
    void tryAutoSync();
  }
});

chrome.tabs.onUpdated.addListener((_tabId, changeInfo, tab) => {
  if (changeInfo.status !== "complete" || !tab.url) {
    return;
  }
  try {
    const parsed = new URL(tab.url);
    if (
      parsed.hostname === "mywater.veolia.us" &&
      !EXCLUDED_PATHS.some((prefix) => parsed.pathname.startsWith(prefix))
    ) {
      void tryAutoSync();
    }
  } catch {
    // Ignore non-URL tabs
  }
});

chrome.cookies.onChanged.addListener((changeInfo) => {
  if (changeInfo.removed || !changeInfo.cookie) return;
  const { domain, name } = changeInfo.cookie;
  if (!domain || !domain.endsWith("veolia.us")) return;
  if (
    name === "cf_clearance" ||
    name.startsWith("SSESS") ||
    name.startsWith("SESS")
  ) {
    // Small debounce so login + Cloudflare cookies settle together before pushing
    chrome.alarms.create(COOKIE_DEBOUNCE_ALARM, { delayInMinutes: 0.05 });
  }
});
