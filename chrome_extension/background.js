const SETTINGS_KEYS = {
  enabled: "bridge_enabled",
  endpoint: "bridge_endpoint",
  token: "bridge_token",
};

const DEFAULT_SETTINGS = {
  [SETTINGS_KEYS.enabled]: true,
  [SETTINGS_KEYS.endpoint]: "http://127.0.0.1:8765/caption",
  [SETTINGS_KEYS.token]: "",
};

async function ensureDefaults() {
  const current = await chrome.storage.local.get(Object.values(SETTINGS_KEYS));
  const update = {};
  for (const [key, value] of Object.entries(DEFAULT_SETTINGS)) {
    if (current[key] === undefined) {
      update[key] = value;
    }
  }
  if (Object.keys(update).length > 0) {
    await chrome.storage.local.set(update);
  }
}

async function getSettings() {
  await ensureDefaults();
  const values = await chrome.storage.local.get(Object.values(SETTINGS_KEYS));
  return {
    enabled: Boolean(values[SETTINGS_KEYS.enabled]),
    endpoint:
      (values[SETTINGS_KEYS.endpoint] || DEFAULT_SETTINGS[SETTINGS_KEYS.endpoint]).trim(),
    token: (values[SETTINGS_KEYS.token] || "").trim(),
  };
}

async function updateBadge() {
  const { enabled } = await getSettings();
  await chrome.action.setBadgeText({ text: enabled ? "ON" : "OFF" });
  await chrome.action.setBadgeBackgroundColor({ color: enabled ? "#0B8043" : "#A50E0E" });
}

async function toggleEnabled() {
  const { enabled } = await getSettings();
  await chrome.storage.local.set({ [SETTINGS_KEYS.enabled]: !enabled });
  await updateBadge();
}

async function forwardText(payload) {
  const settings = await getSettings();
  if (!settings.enabled) {
    return { ok: true, skipped: true };
  }
  if (!settings.endpoint) {
    return { ok: false, error: "endpoint_not_configured" };
  }

  const headers = { "Content-Type": "application/json" };
  if (settings.token) {
    headers["X-Bridge-Token"] = settings.token;
  }

  const response = await fetch(settings.endpoint, {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
    keepalive: true,
  });

  if (!response.ok && response.status !== 204) {
    return { ok: false, status: response.status };
  }
  return { ok: true };
}

chrome.runtime.onInstalled.addListener(async () => {
  await ensureDefaults();
  await updateBadge();
});

chrome.runtime.onStartup.addListener(async () => {
  await updateBadge();
});

chrome.storage.onChanged.addListener(async (changes, area) => {
  if (area !== "local") {
    return;
  }
  if (SETTINGS_KEYS.enabled in changes) {
    await updateBadge();
  }
});

chrome.action.onClicked.addListener(async () => {
  await toggleEnabled();
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.type !== "LIVE_TEXT") {
    return false;
  }

  const payload = {
    text: String(message.text || ""),
    ts: Number(message.ts || Date.now() / 1000),
    page_url: sender.tab?.url || message.page_url || "",
    page_title: sender.tab?.title || message.page_title || "",
  };

  forwardText(payload)
    .then((result) => sendResponse(result))
    .catch((error) => {
      sendResponse({ ok: false, error: String(error) });
    });
  return true;
});

