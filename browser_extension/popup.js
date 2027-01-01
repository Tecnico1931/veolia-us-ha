const api = globalThis.browser ?? globalThis.chrome;
const PORTAL_BASE = "https://mywater.veolia.us";
const PORTAL_URL = `${PORTAL_BASE}/account-summary`;
const STORAGE_KEYS = ["haUrl", "haToken", "accountId", "autoSync", "syncDays", "lastSyncAt", "lastSyncError"];

let currentCookies = [];

function normalizeHaUrl(raw) {
  const trimmed = (raw || "").trim().replace(/\/+$/, "");
  if (!trimmed) return "";
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
    return `${parsed.origin}${parsed.pathname.replace(/\/+$/, "")}`;
  } catch {
    return "";
  }
}

function cookiesToMap(cookies) {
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
  return `${drupal}|cf=${cookieMap.cf_clearance || ""}`;
}

function cookiesToHeader(cookies) {
  return Object.entries(cookiesToMap(cookies))
    .map(([k, v]) => `${k}=${v}`)
    .join("; ");
}

function cookiesToCurl(cookies) {
  const header = cookiesToHeader(cookies).replace(/'/g, "'\\''");
  const ua = navigator.userAgent.replace(/'/g, "'\\''");
  return `curl '${PORTAL_URL}' -H 'user-agent: ${ua}' -b '${header}'`;
}

function setFeedback(text, kind = "") {
  const el = document.getElementById("feedback");
  el.textContent = text;
  el.className = `feedback ${kind}`.trim();
}

async function loadCookies() {
  const all = await api.cookies.getAll({ url: PORTAL_URL });
  currentCookies = all;

  const map = cookiesToMap(all);
  const names = Object.keys(map);
  const hasDrupalSession = names.some((n) => n.startsWith("SSESS") || n.startsWith("SESS"));
  const hasCfClearance = names.includes("cf_clearance");

  const badge = document.getElementById("status-badge");
  const meta = document.getElementById("session-meta");
  const copyCurlBtn = document.getElementById("copy-curl-btn");
  const copyHeaderBtn = document.getElementById("copy-header-btn");
  const pushBtn = document.getElementById("push-ha-btn");
  const syncDataBtn = document.getElementById("sync-data-btn");

  if (hasDrupalSession) {
    badge.textContent = "Session Ready";
    badge.className = "badge badge-ok";
    const extras = hasCfClearance ? "Drupal session + cf_clearance" : "Drupal session cookie";
    meta.textContent = `${names.length} cookies detected (${extras}).`;
    copyCurlBtn.disabled = false;
    copyHeaderBtn.disabled = false;
    pushBtn.disabled = false;
    syncDataBtn.disabled = false;
  } else if (names.length > 0) {
    badge.textContent = "Not Signed In";
    badge.className = "badge badge-warn";
    meta.textContent = `Found ${names.length} cookies, but no Drupal SSESS session yet. Sign into mywater.veolia.us first.`;
    copyCurlBtn.disabled = false;
    copyHeaderBtn.disabled = false;
    pushBtn.disabled = true;
    syncDataBtn.disabled = true;
  } else {
    badge.textContent = "No Cookies";
    badge.className = "badge badge-warn";
    meta.textContent = "Sign into mywater.veolia.us in this browser, then reopen this popup.";
    copyCurlBtn.disabled = true;
    copyHeaderBtn.disabled = true;
    pushBtn.disabled = true;
    syncDataBtn.disabled = true;
  }
}

async function saveSettings() {
  const haUrl = normalizeHaUrl(document.getElementById("ha-url").value);
  const haToken = document.getElementById("ha-token").value.trim();
  const accountId = normalizeAccountId(document.getElementById("account-id").value);
  const autoSync = document.getElementById("auto-sync").checked;
  const syncDays = Number(document.getElementById("sync-days").value || 14);
  await api.storage.local.set({ haUrl, haToken, accountId, autoSync, syncDays });
  return { haUrl, haToken, accountId, autoSync, syncDays };
}

function formatYmd(dt) {
  const y = dt.getFullYear();
  const m = String(dt.getMonth() + 1).padStart(2, "0");
  const d = String(dt.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function addDays(dt, delta) {
  const copy = new Date(dt.getTime());
  copy.setDate(copy.getDate() + delta);
  return copy;
}

function normalizeAccountId(raw) {
  const digits = String(raw || "").replace(/\D+/g, "");
  if (digits.length === 14 && digits.startsWith("1000")) {
    return digits.slice(4);
  }
  return digits;
}

function extractAccountIdFromHtml(html) {
  const usageMatch = html.match(/\/water-usage\/(\d{8,14})\b/);
  if (usageMatch) return normalizeAccountId(usageMatch[1]);
  const genericMatch = html.match(/\/(?:account-summary|account)\/(\d{8,14})\b/);
  return genericMatch ? normalizeAccountId(genericMatch[1]) : "";
}

function extractBillIdFromHtml(html) {
  const m = html.match(/\/account\/\d{8,14}\/bill\/(\d+)/);
  return m ? m[1] : "";
}

async function fetchPortalText(url) {
  const resp = await fetch(url, { credentials: "include" });
  if (!resp.ok) {
    throw new Error(`Portal returned HTTP ${resp.status} for ${new URL(url).pathname}`);
  }
  return resp.text();
}

async function syncDataToHomeAssistant() {
  setFeedback("");
  const haUrl = normalizeHaUrl(document.getElementById("ha-url").value);
  const haToken = document.getElementById("ha-token").value.trim();
  const configuredAccountId = normalizeAccountId(document.getElementById("account-id").value);
  const syncDays = Math.max(7, Math.min(90, Number(document.getElementById("sync-days").value || 14)));

  if (!haUrl) {
    setFeedback("Enter a valid Home Assistant URL (e.g. https://ha.example.com).", "err");
    return;
  }
  if (!haToken) {
    setFeedback("Enter a Home Assistant Long-Lived Access Token.", "err");
    return;
  }
  if (!currentCookies.length) {
    setFeedback("No mywater.veolia.us cookies found. Sign in first.", "err");
    return;
  }

  const granted = await requestHostPermission(haUrl);
  if (!granted) {
    setFeedback("Permission to contact your Home Assistant URL was denied.", "err");
    return;
  }

  await saveSettings();

  const btn = document.getElementById("sync-data-btn");
  const pushBtn = document.getElementById("push-ha-btn");
  btn.disabled = true;
  pushBtn.disabled = true;
  btn.textContent = "Syncing…";

  try {
    setFeedback("Fetching account summary from mywater.veolia.us…");
    const summaryUrl = configuredAccountId
      ? `${PORTAL_BASE}/account-summary/${configuredAccountId}`
      : PORTAL_URL;
    const summaryHtml = await fetchPortalText(summaryUrl);
    if (summaryHtml.includes('id="user-login-form"') || summaryHtml.includes("Just a moment...")) {
      setFeedback("Portal session expired — reload mywater.veolia.us and sign in first.", "err");
      return;
    }

    const acctId = configuredAccountId || extractAccountIdFromHtml(summaryHtml);
    if (!acctId) {
      setFeedback("Could not detect Veolia account ID from page. Enter your 10-digit Account ID above.", "err");
      return;
    }

    let billHtml = null;
    const billId = extractBillIdFromHtml(summaryHtml);
    if (billId) {
      try {
        billHtml = await fetchPortalText(`${PORTAL_BASE}/account/${acctId}/bill/${billId}`);
      } catch {
        // optional
      }
    }

    let unreadText = null;
    try {
      unreadText = await fetchPortalText(`${PORTAL_BASE}/message-center/unread-count`);
    } catch {
      // optional
    }

    const today = new Date();
    const hourlyChunks = [];
    let chunkEnd = new Date(today.getTime());
    const earliest = addDays(today, -syncDays);
    let chunkIndex = 0;

    while (chunkEnd >= earliest) {
      chunkIndex += 1;
      const chunkStart = addDays(chunkEnd, -29) < earliest ? earliest : addDays(chunkEnd, -29);
      setFeedback(`Fetching hourly CSV chunk ${chunkIndex} (${formatYmd(chunkStart)} → ${formatYmd(chunkEnd)})…`);
      try {
        const csvText = await fetchPortalText(
          `${PORTAL_BASE}/cp-vna-suez-water-usage/csv/${acctId}/${formatYmd(chunkStart)}/${formatYmd(chunkEnd)}/HOURLY/GAL`
        );
        if (csvText && !csvText.trimStart().startsWith("<")) {
          hourlyChunks.push(csvText);
        }
      } catch {
        // continue with remaining chunks
      }
      chunkEnd = addDays(chunkStart, -1);
    }

    setFeedback("Fetching 35-day daily summary CSV…");
    let dailyCsv = null;
    try {
      const dText = await fetchPortalText(
        `${PORTAL_BASE}/cp-vna-suez-water-usage/csv/${acctId}/${formatYmd(addDays(today, -35))}/${formatYmd(today)}/DAILY/GAL`
      );
      if (dText && !dText.trimStart().startsWith("<")) {
        dailyCsv = dText;
      }
    } catch {
      // optional
    }

    setFeedback("Uploading data to Home Assistant…");
    const payload = {
      account_id: acctId,
      account_summary_html: summaryHtml,
    };
    if (billHtml) payload.bill_detail_html = billHtml;
    if (unreadText !== null) payload.unread_messages = unreadText;
    if (hourlyChunks.length > 0) payload.hourly_csv = hourlyChunks;
    if (dailyCsv) payload.daily_csv = dailyCsv;

    const resp = await fetch(`${haUrl}/api/services/veolia_us/import_data`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${haToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      if (resp.status === 401) {
        detail = "401 Unauthorized — check your Long-Lived Access Token.";
      } else if (resp.status === 400 || resp.status === 404) {
        detail = `HTTP ${resp.status} — make sure Veolia Water US v0.7.0+ is installed & restarted in Home Assistant.`;
      } else {
        try {
          const body = await resp.text();
          if (body) detail += `: ${body.slice(0, 140)}`;
        } catch {
          // ignore
        }
      }
      setFeedback(detail, "err");
      return;
    }

    const nowIso = new Date().toISOString();
    await api.storage.local.set({
      lastSyncAt: nowIso,
      lastSyncError: "",
    });
    updateLastSyncText(nowIso);
    setFeedback(
      `Synced data to Home Assistant (${hourlyChunks.length} hourly chunk${hourlyChunks.length === 1 ? "" : "s"}${dailyCsv ? " + daily CSV" : ""})!`,
      "ok"
    );
  } catch (err) {
    setFeedback(`Sync error: ${err.message || err}`, "err");
  } finally {
    btn.disabled = false;
    pushBtn.disabled = false;
    btn.textContent = "Sync Data to HA";
  }
}

function requestHostPermission(haUrl) {
  // Must be called synchronously inside a user-gesture handler (required by Firefox)
  const originPattern = `${new URL(haUrl).origin}/*`;
  return api.permissions.request({ origins: [originPattern] });
}

async function pushToHomeAssistant() {
  setFeedback("");
  const haUrl = normalizeHaUrl(document.getElementById("ha-url").value);
  const haToken = document.getElementById("ha-token").value.trim();
  const accountId = normalizeAccountId(document.getElementById("account-id").value);

  if (!haUrl) {
    setFeedback("Enter a valid Home Assistant URL (e.g. https://ha.example.com).", "err");
    return;
  }
  if (!haToken) {
    setFeedback("Enter a Home Assistant Long-Lived Access Token.", "err");
    return;
  }
  if (!currentCookies.length) {
    setFeedback("No mywater.veolia.us cookies found. Sign in first.", "err");
    return;
  }

  const granted = await requestHostPermission(haUrl);
  if (!granted) {
    setFeedback("Permission to contact your Home Assistant URL was denied.", "err");
    return;
  }

  await saveSettings();

  const btn = document.getElementById("push-ha-btn");
  btn.disabled = true;
  btn.textContent = "Pushing…";

  try {
    const cookieMap = cookiesToMap(currentCookies);
    const payload = {
      cookies: cookieMap,
      user_agent: navigator.userAgent,
      refresh: true,
    };
    if (accountId) {
      payload.account_id = accountId;
    }

    const resp = await fetch(`${haUrl}/api/services/veolia_us/update_session`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${haToken}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const body = await resp.text();
        if (body) {
          try {
            const parsed = JSON.parse(body);
            if (parsed && parsed.message) {
              detail += `: ${parsed.message}`;
            } else {
              detail += `: ${body.slice(0, 120)}`;
            }
          } catch {
            detail += `: ${body.slice(0, 120)}`;
          }
        }
      } catch {
        // ignore
      }
      if (resp.status === 401) {
        detail = "401 Unauthorized — check your Long-Lived Access Token.";
      } else if (resp.status === 404) {
        detail = "Service not found (404) — make sure Veolia Water US v0.2.0+ is installed in HA.";
      }
      setFeedback(detail, "err");
      return;
    }

    const nowIso = new Date().toISOString();
    await api.storage.local.set({
      lastSyncAt: nowIso,
      lastSessionSig: getSessionSignature(cookieMap),
      lastSyncError: "",
    });
    updateLastSyncText(nowIso);
    setFeedback(`Pushed ${Object.keys(cookieMap).length} cookies to Home Assistant!`, "ok");
  } catch (err) {
    setFeedback(`Network error: ${err.message || err}`, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "Push Cookies";
  }
}

function updateLastSyncText(iso) {
  const el = document.getElementById("last-sync");
  if (!iso) {
    el.textContent = "";
    return;
  }
  const dt = new Date(iso);
  el.textContent = `Last pushed: ${dt.toLocaleString()}`;
}

async function init() {
  const stored = await api.storage.local.get(STORAGE_KEYS);
  if (stored.haUrl) document.getElementById("ha-url").value = stored.haUrl;
  if (stored.haToken) document.getElementById("ha-token").value = stored.haToken;
  if (stored.accountId) document.getElementById("account-id").value = stored.accountId;
  if (stored.syncDays) document.getElementById("sync-days").value = String(stored.syncDays);
  document.getElementById("auto-sync").checked = Boolean(stored.autoSync);
  updateLastSyncText(stored.lastSyncAt);
  if (stored.lastSyncError) {
    setFeedback(stored.lastSyncError, "err");
  }

  await loadCookies();

  document.getElementById("sync-data-btn").addEventListener("click", syncDataToHomeAssistant);
  document.getElementById("sync-days").addEventListener("change", saveSettings);

  document.getElementById("open-portal-btn").addEventListener("click", () => {
    api.tabs.create({ url: PORTAL_URL });
  });

  document.getElementById("copy-curl-btn").addEventListener("click", async () => {
    await navigator.clipboard.writeText(cookiesToCurl(currentCookies));
    setFeedback("Copied cookies + User-Agent! Paste directly into HA setup.", "ok");
  });

  document.getElementById("copy-header-btn").addEventListener("click", async () => {
    await navigator.clipboard.writeText(cookiesToHeader(currentCookies));
    setFeedback("Copied Cookie header to clipboard.", "ok");
  });

  document.getElementById("toggle-token-btn").addEventListener("click", () => {
    const input = document.getElementById("ha-token");
    input.type = input.type === "password" ? "text" : "password";
  });

  for (const id of ["ha-url", "ha-token", "account-id", "auto-sync"]) {
    document.getElementById(id).addEventListener("change", async () => {
      const haUrl = normalizeHaUrl(document.getElementById("ha-url").value);
      const autoSync = document.getElementById("auto-sync").checked;
      if ((id === "auto-sync" || id === "ha-url") && autoSync && haUrl) {
        await requestHostPermission(haUrl);
      }
      await saveSettings();
    });
  }

  document.getElementById("push-ha-btn").addEventListener("click", pushToHomeAssistant);
}

init();
