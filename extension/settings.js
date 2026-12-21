// The extension's settings, plus the folder the user picked (folder handles can only live in IndexedDB).
export const DEFAULTS = { engine: "extension", saveMode: "downloads", subfolder: "Video Downloader", quality: 0 };

export async function getSettings() {
  return { ...DEFAULTS, ...(await chrome.storage.local.get("settings")).settings };
}
export const setSettings = async (patch) => chrome.storage.local.set({ settings: { ...(await getSettings()), ...patch } });

function db() {
  return new Promise((ok, fail) => {
    const r = indexedDB.open("vdl", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("kv");
    r.onsuccess = () => ok(r.result);
    r.onerror = () => fail(r.error);
  });
}
async function kv(mode, run) {
  const d = await db();
  try {
    return await new Promise((ok, fail) => {
      const req = run(d.transaction("kv", mode).objectStore("kv"));
      req.onsuccess = () => ok(req.result);
      req.onerror = () => fail(req.error);
    });
  } finally { d.close(); }
}
export const getFolder = () => kv("readonly", (s) => s.get("folder"));
export const setFolder = (handle) => kv("readwrite", (s) => s.put(handle, "folder"));
