// Isolated-world helper: hook.js (in the page) can't talk to the extension directly,
// so it posts a message here and this forwards it. Only messages from this same frame are accepted.
const seen = new Set();
window.addEventListener("message", (e) => {
  const d = e.data;
  if (e.source !== window || !d || d.__vdl !== true || typeof d.url !== "string") return;
  if (!["hls", "dash"].includes(d.kind) || seen.has(d.url)) return;
  seen.add(d.url);
  const children = Array.isArray(d.children) ? d.children.filter((u) => typeof u === "string").slice(0, 60) : undefined;
  chrome.runtime.sendMessage({ cmd: "found", kind: d.kind, url: d.url, children }).catch(() => {});
});
