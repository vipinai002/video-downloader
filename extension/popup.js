import { humanSize } from "./sniff.js";
import { getFolder, getSettings } from "./settings.js";

const $ = (id) => document.getElementById(id);
const send = (msg) => chrome.runtime.sendMessage(msg);
const params = new URLSearchParams(location.search);   // ?tabId= lets tests open the popup as a page
let tabId, settings, folder = null;
let appOnline = null;
let items = [];
let siteName = "";                // set on sites whose videos only the app can download
let players = [];                 // YouTube, Vimeo… players inside this page
const sent = new Set();
const SITE_NAMES = { "youtube.com": "YouTube", "m.youtube.com": "YouTube", "music.youtube.com": "YouTube Music", "youtu.be": "YouTube",
  "vimeo.com": "Vimeo", "x.com": "X", "twitter.com": "X", "instagram.com": "Instagram", "facebook.com": "Facebook", "tiktok.com": "TikTok", "reddit.com": "Reddit" };
const PAGE_SITES = /(^|\.)(youtube\.com|youtu\.be|vimeo\.com|x\.com|twitter\.com|instagram\.com|facebook\.com|tiktok\.com|reddit\.com)$/;

function host(url) {
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return ""; }
}

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text) e.textContent = text;
  return e;
}

function showError(text) {
  $("error").textContent = text || "";
  $("error").hidden = !text;
}

// ---------------------------------------------------------------- buttons
async function toApp(button, msg) {
  showError("");
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "Sending…";
  const r = await send({ ...msg, tabId });
  if (r?.ok) {
    button.textContent = "Sent ✓";
    if (msg.url) sent.add(msg.url);
    return;
  }
  button.disabled = false;
  button.textContent = label;
  if (r?.error === "APP_OFFLINE") {
    setOnline(false);
    showError("The Video Downloader app isn't open. Open it, then try again.");
  } else showError(r?.error || "Something went wrong.");
}

async function here(button, item) {
  showError("");
  button.disabled = true;
  // The browser may want the folder confirmed again after a restart; it only asks from a click.
  if (settings.saveMode === "folder" && folder) {
    try {
      if ((await folder.queryPermission({ mode: "readwrite" })) === "prompt") await folder.requestPermission({ mode: "readwrite" });
    } catch {}                    // no access: it is saved in Downloads and the row says so
  }
  const r = await send({ cmd: "grab", tabId, url: item.url });
  button.disabled = false;
  if (!r?.ok) showError(r?.error || "The download couldn't start.");
}

function setOnline(ok) {
  if (ok === appOnline) return;
  appOnline = ok;
  $("status").textContent = ok ? "App connected" : "App not open";
  $("status").className = "pill" + (ok ? " ok" : "");
  $("status").title = ok ? "" : "That's fine: caught videos download without it.";
  const who = siteName ? `${siteName} videos` : "These sites";
  $("pageHint").textContent = ok ? `${who} need the app; the browser can't save them by itself. Press Send to app and it downloads there.`
    : `${who} need the Video Downloader app. Open it, then press Send to app.`;
  $("sendPage").disabled = !ok;
  render();
  renderPlayers();
}

// ---------------------------------------------------------------- caught videos
function kindLabel(item) {
  if (item.kind === "hls") return "Stream";
  if (item.kind === "dash") return "Stream (DASH)";
  const ext = (item.url.split("?")[0].match(/\.(\w{2,4})$/) || [, "video"])[1].toUpperCase();
  return `${ext} file`;
}

function render() {
  const list = $("list");
  list.replaceChildren();
  $("count").textContent = items.length ? `(${items.length})` : "";
  $("empty").hidden = items.length > 0;
  $("caughtBox").hidden = !!siteName && !items.length;   // waiting for a video to be caught would be pointless here
  items.forEach((item, i) => {
    const row = el("div", "item");
    const info = el("div", "info");
    const title = el("div", "title");
    title.append(el("span", "badge" + (i === 0 ? " best" : ""), i === 0 ? `${kindLabel(item)} · best match` : kindLabel(item)),
      document.createTextNode(" " + (item.label || "video")));
    title.title = item.url;
    info.append(title, el("div", "meta", [humanSize(item.size), host(item.url)].filter(Boolean).join(" · ")));
    const onlyApp = item.kind === "dash";
    const appFirst = onlyApp || settings.engine === "app";
    const app = el("button", appFirst && i === 0 ? "primary" : "", sent.has(item.url) ? "Sent ✓" : "Send to app");
    app.disabled = sent.has(item.url) || !appOnline;
    app.title = appOnline ? "Download it with the app" : "Open the Video Downloader app first";
    app.addEventListener("click", () => toApp(app, { cmd: "send", url: item.url }));
    const own = el("button", !appFirst && i === 0 ? "primary" : "", "Download");
    own.addEventListener("click", () => here(own, item));
    const buttons = el("div", "buttons");
    if (onlyApp) buttons.append(app);
    else if (appFirst) buttons.append(app, own);
    else { buttons.append(own); if (appOnline) buttons.append(app); }
    row.append(info, buttons);
    list.append(row);
  });
}

async function refresh() {
  const r = await send({ cmd: "list", tabId });
  if (r?.items) { items = r.items; players = r.players || []; render(); renderPlayers(); }
}

function renderPlayers() {
  $("players").replaceChildren(...players.map((p) => {
    const row = el("div", "item"), info = el("div", "info");
    info.append(el("div", "title", `${p.site} video on this page`), el("div", "meta", p.url.replace(/^https:\/\/(www\.)?/, "")));
    const b = el("button", "primary", sent.has(p.url) ? "Sent ✓" : "Send to app");
    b.disabled = sent.has(p.url) || !appOnline;
    b.addEventListener("click", () => toApp(b, { cmd: "sendPage", url: p.url }));
    row.append(info, b);
    return row;
  }));
}

// ---------------------------------------------------------------- downloads
const rows = new Map();
function jobRow(id) {
  const row = el("div", "item job");
  const info = el("div", "info");
  const title = el("div", "title"), meta = el("div", "meta"), bar = document.createElement("progress");
  bar.max = 100;
  info.append(title, bar, meta);
  const main = el("button"), close = el("button", "icon", "✕");
  close.title = "Remove from this list (the file stays)";
  close.setAttribute("aria-label", close.title);
  close.addEventListener("click", () => send({ cmd: "removeJob", id }));
  const buttons = el("div", "buttons line");
  buttons.append(main, close);
  row.append(info, buttons);
  return { row, title, meta, bar, main, close };
}

function renderJobs(jobs) {
  $("jobsBox").hidden = !jobs.length;
  for (const [id, r] of rows) if (!jobs.some((j) => j.id === id)) { r.row.remove(); rows.delete(id); }
  jobs.forEach((j, i) => {
    if (!rows.has(j.id)) rows.set(j.id, jobRow(j.id));
    const r = rows.get(j.id);
    if ($("jobs").children[i] !== r.row) $("jobs").insertBefore(r.row, $("jobs").children[i] || null);
    const running = j.status === "running";
    r.title.textContent = r.title.title = j.title;
    r.bar.hidden = !running;
    if (j.percent >= 0) r.bar.value = j.percent; else r.bar.removeAttribute("value");
    r.meta.classList.toggle("bad", j.status === "error");
    r.meta.textContent = running
      ? (j.text || [j.percent >= 0 ? `${j.percent}%` : "", humanSize(j.bytes), j.speed ? `${humanSize(j.speed)}/s` : ""].filter(Boolean).join(" · "))
      : j.status === "done" ? [`Done · ${humanSize(j.bytes)}`, j.note].filter(Boolean).join(" · ") : j.text;
    r.meta.title = j.status === "done" ? j.text : "";
    r.main.hidden = !(running || (j.status === "done" && j.downloadId != null));
    r.main.textContent = running ? "Cancel" : "Show";
    r.main.onclick = () => send({ cmd: running ? "cancelJob" : "showJob", id: j.id });
    r.close.hidden = running;
  });
}

/** After an update the files on disk are new, but the browser still runs the old version. */
async function checkUpdated() {
  const disk = await (await fetch(chrome.runtime.getURL("manifest.json"))).json();
  $("updated").hidden = disk.version === chrome.runtime.getManifest().version;
}

async function main() {
  checkUpdated().catch(() => {});
  const tab = params.get("tabId")
    ? await chrome.tabs.get(Number(params.get("tabId")))
    : (await chrome.tabs.query({ active: true, currentWindow: true }))[0];
  tabId = tab.id;
  settings = await getSettings();
  folder = await getFolder().catch(() => null);
  $("pageTitle").textContent = tab.title || tab.url;
  $("pageHost").textContent = host(tab.url);
  if (PAGE_SITES.test(host(tab.url))) {
    siteName = SITE_NAMES[host(tab.url)] || host(tab.url);
    $("pageHead").textContent = `Download from ${siteName}`;
    $("caughtBox").before($("pageBox"));
    $("sendPage").classList.add("primary");
  }
  $("sendPage").addEventListener("click", (e) => toApp(e.currentTarget, { cmd: "sendPage" }));
  $("settings").addEventListener("click", () => chrome.runtime.openOptionsPage());
  $("reload").addEventListener("click", async () => {
    await send({ cmd: "reload", tabId });
    window.close();
  });

  renderJobs((await send({ cmd: "jobs" }))?.jobs || []);
  await refresh();
  // Update live while the video keeps playing in the page.
  chrome.storage.session.onChanged.addListener((changes) => {
    if (changes[`tab:${tabId}`]) refresh();
    if (changes.jobs) renderJobs(changes.jobs.newValue || []);
  });
  setOnline(!!(await send({ cmd: "ping" }))?.ok);
  setInterval(async () => setOnline(!!(await send({ cmd: "ping" }))?.ok), 2000);
}

main().catch((e) => showError(e.message || String(e)));
