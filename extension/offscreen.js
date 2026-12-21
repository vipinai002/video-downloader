// Invisible page that does the extension's downloads, so they keep going when the popup closes.
import { Download, UserError } from "./engine.js";
import { safeName } from "./hls.js";
import { getFolder } from "./settings.js";

const active = new Map();      // job id -> Download
const urls = new Map();        // job id -> {url, dl}, waiting for the browser to save the file
const tell = (msg) => chrome.runtime.sendMessage(msg).catch(() => undefined);
const update = (id, patch) => tell({ cmd: "job", id, patch });

// Left-overs from a browser that was closed mid-download.
const ready = (async () => {
  const root = await navigator.storage.getDirectory();
  for await (const name of root.keys()) if (name.startsWith("vdl-")) await root.removeEntry(name).catch(() => {});
})().catch(() => {});

async function freeName(dir, name, ext) {
  for (let i = 0; ; i++) {
    const n = i ? `${name} (${i}).${ext}` : `${name}.${ext}`;
    try { await dir.getFileHandle(n); } catch (e) { if (e.name === "NotFoundError") return n; throw e; }
  }
}

/** Save into the folder picked in Settings. Returns its file name, or null when we have no access. */
async function saveToFolder(file, name, ext) {
  const dir = await getFolder().catch(() => null);
  if (!dir || (await dir.queryPermission({ mode: "readwrite" })) !== "granted") return null;
  try {
    const n = await freeName(dir, name, ext);
    const out = await (await dir.getFileHandle(n, { create: true })).createWritable();
    await file.stream().pipeTo(out);
    return `${dir.name}\\${n}`;
  } catch (e) {
    if (e?.name === "QuotaExceededError") throw e;
    return null;                 // folder deleted, drive unplugged…
  }
}

async function start(job) {
  await ready;
  let last = 0;
  const dl = new Download(job, {
    allow: (url) => tell({ cmd: "allowHost", url, headers: job.headers }),
    progress: (p) => {
      const now = Date.now();
      if (now - last < 400 && !p.text) return;
      last = now;
      update(job.id, { status: "running", ...p });
    },
  });
  active.set(job.id, dl);
  try {
    const { file, ext, note = "" } = await dl.run();
    const name = safeName(job.title);
    update(job.id, { status: "running", percent: 100, bytes: file.size, speed: 0, text: "Saving…" });
    let extra = note;
    if (job.saveMode === "folder") {
      const saved = await saveToFolder(file, name, ext);
      if (saved) {
        await dl.cleanup();
        await update(job.id, { status: "done", bytes: file.size, text: saved, note });
        return;
      }
      extra = [note, "Your chosen folder wasn't available, so it's in Downloads. Pick the folder again in Settings."].filter(Boolean).join(" ");
    }
    const url = URL.createObjectURL(file.slice(0, file.size, ext === "webm" ? "video/webm" : ext === "mp4" ? "video/mp4" : "application/octet-stream"));
    urls.set(job.id, { url, dl });
    await tell({ cmd: "saveBlob", id: job.id, url, name, ext, size: file.size, note: extra });
  } catch (e) {
    await dl.cleanup().catch(() => {});
    if (dl.abort.signal.aborted) await update(job.id, { status: "cancelled", text: "Cancelled" });
    else {
      console.error(e);
      await update(job.id, { status: "error", text: e instanceof UserError ? e.message
        : "The download failed. Reload the page, press play and try again, or use “Send to app”." });
    }
  } finally { active.delete(job.id); }
}

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg.target !== "offscreen") return false;
  if (msg.cmd === "start") { start(msg.job); reply({ ok: true }); }
  else if (msg.cmd === "cancel") { active.get(msg.id)?.cancel(); reply({ ok: active.has(msg.id) }); }
  else if (msg.cmd === "release") {      // the browser has finished with the file
    const u = urls.get(msg.id);
    if (!u) { reply({ ok: true }); return false; }
    URL.revokeObjectURL(u.url);
    urls.delete(msg.id);
    u.dl.cleanup().catch(() => {}).then(() => reply({ ok: true }));   // this page may be closed right after
    return true;
  } else if (msg.cmd === "busy") reply({ busy: active.size + urls.size });
  return false;
});
