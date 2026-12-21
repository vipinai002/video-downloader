// Background service worker: watches each tab's network traffic for video streams/files,
// remembers them per tab, and downloads the chosen one here (jobs.js) or through the desktop app.
import { classify, embeddedPlayer, header, isAd, totalFromRange, labelFor, partsOfMaster, sortItems, withoutParts } from "./sniff.js";
import { allowHost, cancelJob, dropRules, listJobs, onWorkerMessage, removeJob, showJob, startJob } from "./jobs.js";
import { getSettings } from "./settings.js";

const APP = "http://127.0.0.1:47815";
const KEEP_HEADERS = new Set(["referer", "user-agent", "origin", "cookie"]);
const TYPES = ["media", "xmlhttprequest", "other", "object"];
const MAX_ITEMS = 40;
const RANGE_PARAMS = ["range", "bytes", "start", "end", "rn", "rbuf", "CMCD"];

// requestId -> request headers we may need to replay (Referer/Cookie/User-Agent)
const pending = new Map();
// url -> those headers, for links found by the in-page hook (it can't see request headers)
const headersByUrl = new Map();

// ---------------------------------------------------------------- sniffing
chrome.webRequest.onSendHeaders.addListener((d) => {
  if (d.tabId < 0) return;
  const h = {};
  for (const { name, value } of d.requestHeaders || []) {
    if (KEEP_HEADERS.has(name.toLowerCase())) h[name.toLowerCase()] = value;
  }
  pending.set(d.requestId, h);
  if (pending.size > 3000) pending.delete(pending.keys().next().value);
  headersByUrl.delete(d.url);
  headersByUrl.set(d.url, h);
  if (headersByUrl.size > 500) headersByUrl.delete(headersByUrl.keys().next().value);
}, { urls: ["<all_urls>"], types: TYPES }, ["requestHeaders", "extraHeaders"]);

chrome.webRequest.onHeadersReceived.addListener((d) => {
  const reqHeaders = pending.get(d.requestId) || {};
  if (d.statusCode < 300) pending.delete(d.requestId);   // keep across redirects
  if (d.tabId < 0 || d.statusCode >= 400 || (d.statusCode >= 300 && d.statusCode < 400)) return;
  const ct = header(d.responseHeaders, "content-type");
  const size = totalFromRange(header(d.responseHeaders, "content-range"))
    || Number(header(d.responseHeaders, "content-length")) || 0;
  const hit = classify(d.url, ct, size, d.type);
  if (!hit) return;
  if (!reqHeaders.referer && d.initiator) reqHeaders.referer = d.initiator + "/";
  record(d.tabId, {
    url: d.url, kind: hit.kind, size: hit.size, contentType: ct,
    headers: reqHeaders, label: labelFor(d.url), time: Date.now(),
  });
}, { urls: ["<all_urls>"], types: TYPES }, ["responseHeaders"]);

chrome.webRequest.onErrorOccurred.addListener((d) => pending.delete(d.requestId), { urls: ["<all_urls>"], types: TYPES });

// New page in the tab -> forget what the old page played.
chrome.webNavigation.onCommitted.addListener((d) => {
  if (d.frameId === 0) clearTab(d.tabId);
});
chrome.tabs.onRemoved.addListener((tabId) => chrome.storage.session.remove(key(tabId)));

// ---------------------------------------------------------------- per-tab storage
// Service workers get stopped when idle, so the list lives in storage.session, not in memory.
const key = (tabId) => `tab:${tabId}`;

function dedupeKey(url) {
  try {
    const u = new URL(url);
    RANGE_PARAMS.forEach((p) => u.searchParams.delete(p));
    return u.toString();
  } catch { return url; }
}

let chain = Promise.resolve();   // serialise writes so two quick hits don't overwrite each other
function record(tabId, item) {
  chain = chain.then(async () => {
    const tab = await chrome.tabs.get(tabId);
    if (isAd(item.url, tab.url)) return;
    const items = await getItems(tabId);
    const k = dedupeKey(item.url);
    const same = items.find((x) => dedupeKey(x.url) === k);
    if (same) {
      same.size = Math.max(same.size || 0, item.size || 0);
      same.time = item.time;
      if (item.master) Object.assign(same, { master: true, children: item.children });
    } else {
      items.push(item);
      while (items.length > MAX_ITEMS) items.shift();
    }
    await chrome.storage.session.set({ [key(tabId)]: items });
    setBadge(tabId, withoutParts(items).length);
  }).catch(() => {});
}

async function getItems(tabId) {
  return (await chrome.storage.session.get(key(tabId)))[key(tabId)] || [];
}

/** Browsers can play HLS by themselves, out of sight of hook.js. Read those playlists once to learn which
 *  one is the whole video. Sites that refuse are simply left as they are. */
async function readPlaylists(tabId) {
  const todo = (await getItems(tabId)).filter((x) => x.kind === "hls" && !x.master && !x.read).slice(-8);
  if (!todo.length) return;
  const found = await Promise.all(todo.map(async (x) => {
    try {
      await allowHost(x.url, x.headers || {});
      const r = await fetch(x.url, { credentials: "include", signal: AbortSignal.timeout(4000) });
      const parts = r.ok && Number(r.headers.get("content-length") || 0) < 2e6 ? partsOfMaster(await r.text(), r.url) : [];
      return [x.url, parts];
    } catch { return [x.url, []]; }
  }));
  await dropRules();
  chain = chain.then(async () => {
    const items = await getItems(tabId);
    for (const [url, parts] of found) {
      const item = items.find((x) => x.url === url);
      if (item) Object.assign(item, { read: true }, parts.length ? { master: true, children: parts } : {});
    }
    await chrome.storage.session.set({ [key(tabId)]: items });
    setBadge(tabId, withoutParts(items).length);
  }).catch(() => {});
  await chain;
}

function clearTab(tabId) {
  chain = chain.then(async () => {
    await chrome.storage.session.remove(key(tabId));
    setBadge(tabId, 0);
  }).catch(() => {});
}

function setBadge(tabId, n, text) {
  chrome.action.setBadgeBackgroundColor({ tabId, color: text === "!" ? "#c62828" : "#2f6fdf" }).catch(() => {});
  chrome.action.setBadgeText({ tabId, text: text ?? (n ? String(n) : "") }).catch(() => {});
}

async function flash(tabId, text) {
  setBadge(tabId, 0, text);
  setTimeout(async () => setBadge(tabId, withoutParts(await getItems(tabId)).length), 2500);
}

// ---------------------------------------------------------------- talking to the app
async function ping() {
  try {
    const r = await fetch(`${APP}/ping`, { cache: "no-store" });
    return r.ok ? { ok: true, ...(await r.json()) } : { ok: false };
  } catch { return { ok: false }; }
}

function browserName() {
  const brands = (navigator.userAgentData?.brands || []).map((b) => b.brand).join();
  if (navigator.brave || brands.includes("Brave")) return "brave";
  return brands.includes("Microsoft Edge") ? "edge" : "chrome";
}

/** Tells the app the extension is here, so its setup guide can show "Connected". */
async function hello() {
  const { lastHello = 0 } = await chrome.storage.session.get("lastHello");
  if (Date.now() - lastHello < 10 * 60 * 1000) return;
  try {
    const r = await fetch(`${APP}/hello`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ browser: browserName(), version: chrome.runtime.getManifest().version }) });
    if (r.ok) await chrome.storage.session.set({ lastHello: Date.now() });
  } catch {}                                   // the app isn't open; nothing depends on it
}
hello();

async function post(payload) {
  let r;
  try {
    r = await fetch(`${APP}/add`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
  } catch {
    throw new Error("APP_OFFLINE");
  }
  if (!r.ok) throw new Error(`The app refused the link (${r.status}).`);
  return { ok: true };
}

/** "Some Video Title - SiteName" -> "Some Video Title" */
function cleanTitle(title) {
  const t = (title || "").trim();
  const stripped = t.replace(/\s*[|\-–—]\s*[^|\-–—]{1,30}$/, "").trim();
  return stripped.length >= 8 ? stripped : t;
}

async function findItem(tabId, url) {
  const tab = await chrome.tabs.get(tabId);
  const item = (await getItems(tabId)).find((x) => x.url === url)
    || { url, kind: classify(url)?.kind || "file", headers: { referer: tab.url, "user-agent": navigator.userAgent } };
  return { tab, item };
}

/** Download inside the browser; no app needed. */
async function grabItem(tabId, url) {
  const { tab, item } = await findItem(tabId, url);
  return startJob(item, cleanTitle(tab.title));
}

/** What a right-click does: the way chosen in Settings. DASH streams always need the app. */
async function download(tabId, url) {
  const { item } = await findItem(tabId, url);
  const viaApp = item.kind === "dash" || (await getSettings()).engine === "app";
  return viaApp ? sendItem(tabId, url) : grabItem(tabId, url);
}

async function sendItem(tabId, url) {
  const { tab, item } = await findItem(tabId, url);
  return post({ url: item.url, title: cleanTitle(tab.title), page_url: tab.url, headers: item.headers, mode: "stream" });
}

async function sendPage(tabId, url) {
  const tab = await chrome.tabs.get(tabId);
  return post({
    url: url || tab.url, title: url ? null : cleanTitle(tab.title), page_url: tab.url,
    headers: { "user-agent": navigator.userAgent }, mode: "page",
  });
}

// ---------------------------------------------------------------- popup messages
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.target === "offscreen") return false;
  // Everything but "found" is for the extension's own pages, never for content scripts.
  if (msg.cmd !== "found" && !sender.url?.startsWith(chrome.runtime.getURL(""))) return false;
  if (msg.cmd === "found") {   // from relay.js: the in-page hook recognised a stream by its content
    const tabId = sender.tab?.id;
    if (tabId >= 0 && /^https?:/i.test(msg.url) && ["hls", "dash"].includes(msg.kind)) {
      const headers = { ...(headersByUrl.get(msg.url) || {}) };
      if (!headers.referer && sender.url) headers.referer = sender.url;   // the frame that played it
      if (!headers["user-agent"]) headers["user-agent"] = navigator.userAgent;
      record(tabId, { url: msg.url, kind: msg.kind, size: 0, contentType: "", headers,
                      label: labelFor(msg.url), time: Date.now(),
                      ...(msg.children?.length ? { master: true, children: msg.children } : {}) });
    }
    return false;
  }
  const forWorker = onWorkerMessage(msg);
  if (forWorker) {
    forWorker.then(reply, (e) => reply({ error: e.message || String(e) }));
    return true;
  }
  (async () => {
    switch (msg.cmd) {
      case "list": {
        readPlaylists(msg.tabId);              // the popup refreshes when this finds something
        const tab = await chrome.tabs.get(msg.tabId);
        const frames = await chrome.webNavigation.getAllFrames({ tabId: msg.tabId }).catch(() => []) || [];
        const players = new Map(frames.filter((f) => f.frameId).map((f) => embeddedPlayer(f.url)).filter(Boolean).map((p) => [p.url, p]));
        return { items: sortItems(withoutParts(await getItems(msg.tabId))), players: [...players.values()],
                 tab: { title: tab.title, url: tab.url } };
      }
      case "ping": { const r = await ping(); if (r.ok) hello(); return r; }
      case "send": return sendItem(msg.tabId, msg.url);
      case "grab": return grabItem(msg.tabId, msg.url);
      case "jobs": return { jobs: await listJobs() };
      case "cancelJob": return cancelJob(msg.id);
      case "removeJob": return removeJob(msg.id);
      case "showJob": return showJob(msg.id);
      case "sendPage": return sendPage(msg.tabId, msg.url);
      case "reload": await chrome.tabs.reload(msg.tabId); return { ok: true };
      default: throw new Error("unknown command");
    }
  })().then(reply, (e) => reply({ error: e.message || String(e) }));
  return true;   // reply asynchronously
});

// ---------------------------------------------------------------- right-click menu
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "vdl-media", title: "Download this video", contexts: ["video", "audio"] });
    chrome.contextMenus.create({ id: "vdl-link", title: "Download link with Video Downloader", contexts: ["link"] });
    chrome.contextMenus.create({ id: "vdl-page", title: "Download the video on this page", contexts: ["page", "frame"] });
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (!tab || tab.id < 0) return;
  try {
    if (info.menuItemId === "vdl-link" && info.linkUrl) {
      await sendPage(tab.id, info.linkUrl);
    } else if (info.menuItemId === "vdl-media" && /^https?:/i.test(info.srcUrl || "")) {
      await download(tab.id, info.srcUrl);
    } else {
      // blob: players or "this page": use the best stream we caught, else the page link.
      await readPlaylists(tab.id);
      const [best] = sortItems(withoutParts(await getItems(tab.id)));
      await (best ? download(tab.id, best.url) : sendPage(tab.id));
    }
    flash(tab.id, "✓");
  } catch (e) {
    flash(tab.id, "!");
    chrome.action.setTitle({ tabId: tab.id, title: e.message === "APP_OFFLINE"
      ? "This one needs the Video Downloader app. Open it, then try again." : e.message }).catch(() => {});
  }
});
