const PORTAL_URL = "https://mywater.veolia.us/account-summary";
const AUTH_PATHS = ["/account-summary", "/water-usage", "/bill-payments-history"];
const MIN_SYNC_INTERVAL_MS = 10 * 60 * 1000; // 10 minutes debounce unless session cookie changed

function cookiesToMap(cookies) {
  const map = {};
  for (const c of cookies) {
    if (c.name && c.value) {
      map[c.name] = c.value;
    }
  }
  return map;
}

function getDrupalSessionValue(cookieMap) {
  for (const [k, v] of Object.entries(cookieMap)) {
    if (k.startsWith("SSESS") || k.startsWith("SESS")) {
      return `${k}=${v}`;
    }
  }
  return "";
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

  const originPattern = `${new URL(cfg.haUrl).origin}/*`;
  const hasPerm = await chrome.permissions.contains({ origins: [originPattern] });
  if (!hasPerm) {
    return;
  }

  const cookies = await chrome.cookies.getAll({ url: PORTAL_URL });
  const cookieMap = cookiesToMap(cookies);
  const sessionSig = getDrupalSessionValue(cookieMap);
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
      });
      await chrome.action.setBadgeBackgroundColor({ color: "#16a34a" });
      await chrome.action.setBadgeText({ text: "OK" });
      setTimeout(() => {
        chrome.action.setBadgeText({ text: "" });
      }, 4000);
    }
  } catch {
    // Silent retry on next authenticated portal visit
  }
}

chrome.tabs.onUpdated.addListener((_tabId, changeInfo, tab) => {
  if (changeInfo.status !== "complete" || !tab.url) {
    return;
  }
  try {
    const parsed = new URL(tab.url);
    if (
      parsed.hostname === "mywater.veolia.us" &&
      AUTH_PATHS.some((prefix) => parsed.pathname.startsWith(prefix))
    ) {
      void tryAutoSync();
    }
  } catch {
    // Ignore non-URL tabs
  }
});
