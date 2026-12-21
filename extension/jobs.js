// Starts, tracks and saves the extension's own downloads. Runs in the background service worker,
// which the browser may stop at any time, so everything it must remember lives in storage.session.
import { getSettings } from "./settings.js";
import { safeFolder } from "./hls.js";

const KEEP = 30;                                  // finished downloads kept in the popup's list
const RUNNING = new Set(["running", "saving"]);
const get = async (k, d) => (await chrome.storage.session.get(k))[k] ?? d;

let chain = Promise.resolve();                    // one change at a time
const locked = (fn) => (chain = chain.then(fn, fn));

export const listJobs = () => get("jobs", []);

function change(id, patch) {
  return locked(async () => {
    const jobs = await listJobs();
    const job = jobs.find((j) => j.id === id);
    if (!job || !RUNNING.has(job.status)) return;   // late news about something already finished
    Object.assign(job, patch);
    await chrome.storage.session.set({ jobs });
  });
}

let opening = null;
async function ensureOffscreen() {
  const there = await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] });
  if (there.length) return;
  opening ??= chrome.offscreen.createDocument({
    url: "offscreen.html", reasons: ["BLOBS"], justification: "Join video pieces into one file and save it.",
  }).finally(() => { opening = null; });
  await opening;
}

const toWorker = (msg) => chrome.runtime.sendMessage({ target: "offscreen", ...msg });

async function closeIfIdle() {
  if ((await listJobs()).some((j) => RUNNING.has(j.status))) return;
  await chrome.offscreen.closeDocument().catch(() => {});
  await dropRules();
}

/** Forget the Referer rules, unless a download still needs them. */
export async function dropRules() {
  if ((await listJobs()).some((j) => RUNNING.has(j.status))) return;
  const rules = await chrome.declarativeNetRequest.getSessionRules();
  await chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds: rules.map((r) => r.id) });
}

/** Start a download inside the browser. item: {url, kind, headers}. */
export async function startJob(item, title) {
  const s = await getSettings();
  const job = { id: crypto.randomUUID(), url: item.url, title: title || "video", status: "running",
    percent: -1, bytes: 0, speed: 0, text: "Starting…", time: Date.now() };
  await locked(async () => {
    const jobs = [job, ...(await listJobs())];
    const old = jobs.filter((j) => !RUNNING.has(j.status)).slice(KEEP).map((j) => j.id);
    await chrome.storage.session.set({ jobs: jobs.filter((j) => !old.includes(j.id)) });
  });
  try {
    await ensureOffscreen();
    await toWorker({ cmd: "start", job: { id: job.id, url: item.url, kind: item.kind || "file", title: job.title,
      headers: item.headers || {}, quality: Number(s.quality) || 0, saveMode: s.saveMode } });
  } catch (e) {
    await change(job.id, { status: "error", text: "The browser couldn't start the download. Try again." });
    throw e;
  }
  return { ok: true, id: job.id };
}

export async function cancelJob(id) {
  const job = (await listJobs()).find((j) => j.id === id);
  if (job?.downloadId != null) await chrome.downloads.cancel(job.downloadId).catch(() => {});
  else {
    const r = await toWorker({ cmd: "cancel", id }).catch(() => null);
    if (!r?.ok) await change(id, { status: "cancelled", text: "Cancelled" });
  }
  return { ok: true };
}

export function removeJob(id) {
  return locked(async () => {
    await chrome.storage.session.set({ jobs: (await listJobs()).filter((j) => j.id !== id || RUNNING.has(j.status)) });
    return { ok: true };
  });
}

export async function showJob(id) {
  const job = (await listJobs()).find((j) => j.id === id);
  if (job?.downloadId != null) chrome.downloads.show(job.downloadId);
  return { ok: true };
}

/** Many hosts only serve a video to the page that plays it: send that page's Referer/Origin along. */
export async function allowHost(url, headers) {
  const origin = new URL(url).origin;
  const set = [];
  for (const h of ["referer", "user-agent"]) if (headers[h]) set.push({ header: h, operation: "set", value: headers[h] });
  set.push(headers.origin ? { header: "origin", operation: "set", value: headers.origin } : { header: "origin", operation: "remove" });
  await locked(async () => {
    const rules = await chrome.declarativeNetRequest.getSessionRules();
    const urlFilter = `|${origin}/`;
    const old = rules.filter((r) => r.condition.urlFilter === urlFilter).map((r) => r.id);
    await chrome.declarativeNetRequest.updateSessionRules({
      removeRuleIds: old,
      addRules: [{
        id: Math.max(0, ...rules.map((r) => r.id)) + 1, priority: 1,
        action: { type: "modifyHeaders", requestHeaders: set },
        condition: { urlFilter, initiatorDomains: [chrome.runtime.id], resourceTypes: ["xmlhttprequest", "other"] },
      }],
    });
  });
  return { ok: true };
}

async function saveBlob(m) {
  const s = await getSettings();
  const folder = safeFolder(s.subfolder);
  const filename = `${folder && s.saveMode !== "ask" ? folder + "/" : ""}${m.name}.${m.ext}`;
  try {
    const downloadId = await chrome.downloads.download({
      url: m.url, filename, saveAs: s.saveMode === "ask", conflictAction: "uniquify",
    });
    await change(m.id, { downloadId, bytes: m.size, note: m.note, text: "Saving…" });
    const [d] = await chrome.downloads.search({ id: downloadId });   // it may have finished already
    if (d && d.state !== "in_progress") await downloadEnded(d.id, d.state, d.error);
  } catch (e) {
    const cancelled = /cancel/i.test(e.message);
    await change(m.id, cancelled ? { status: "cancelled", text: "Cancelled" }
      : { status: "error", text: `The browser couldn't save the file: ${e.message}` });
    await toWorker({ cmd: "release", id: m.id }).catch(() => {});
    await closeIfIdle();
  }
  return { ok: true };
}

async function downloadEnded(downloadId, state, error) {
  const job = (await listJobs()).find((j) => j.downloadId === downloadId);
  if (!job) return;
  if (state === "complete") {
    const [d] = await chrome.downloads.search({ id: downloadId });
    await change(job.id, { status: "done", percent: 100, text: d?.filename || "" });
  } else if (error === "USER_CANCELED") await change(job.id, { status: "cancelled", text: "Cancelled" });
  else await change(job.id, { status: "error", text: `The browser couldn't save the file (${error || "unknown error"}).` });
  await toWorker({ cmd: "release", id: job.id }).catch(() => {});
  await closeIfIdle();
}

chrome.downloads.onChanged.addListener((d) => {
  const state = d.state?.current;
  if (state === "complete" || state === "interrupted") downloadEnded(d.id, state, d.error?.current);
});

/** Messages from offscreen.js. Returns undefined when it isn't one of ours. */
export function onWorkerMessage(msg) {
  if (msg.cmd === "allowHost") return allowHost(msg.url, msg.headers);
  if (msg.cmd === "saveBlob") return saveBlob(msg);
  if (msg.cmd === "job") {
    return change(msg.id, msg.patch).then(async () => {
      if (!RUNNING.has(msg.patch.status)) await closeIfIdle();
      return { ok: true };
    });
  }
  return undefined;
}
