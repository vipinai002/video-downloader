// Runs inside the page itself (MAIN world), in every frame, before the page's own scripts.
// Many file hosts disguise their streams: the playlist is served as ".txt" or "application/octet-stream",
// so it can't be recognised from its address or type. A real HLS playlist always starts with
// "#EXTM3U" (DASH with "<MPD"), so we peek at the first bytes of what the player downloads.
// Found links are posted to relay.js, which forwards them to the extension.
(() => {
  if (window.__vdlHooked) return;
  window.__vdlHooked = true;

  const PEEK = 32768;      // enough for the list of qualities at the top of a playlist
  const report = (kind, url, children) => {
    try {
      const abs = new URL(url, location.href).href;
      if (/^https?:/i.test(abs)) window.postMessage({ __vdl: true, kind, url: abs, children }, "*");
    } catch {}
  };
  // A "master" playlist lists the same video in every quality: note those, so they aren't offered separately.
  // (background.js does the same for players this script can't see into.)
  const partsOf = (text, url) => {
    if (!text.includes("#EXT-X-STREAM-INF")) return undefined;
    const parts = [];
    for (const raw of text.split("\n")) {
      const line = raw.trim();
      const u = line.startsWith("#") ? (/^#EXT-X-MEDIA:.*URI="([^"]+)"/.exec(line) || [])[1] : line;
      if (u && parts.length < 60) { try { parts.push(new URL(u, new URL(url, location.href)).href); } catch {} }
    }
    return parts;
  };
  const inspect = (url, head) => {
    if (!url || typeof head !== "string") return;
    const h = head.replace(/^﻿/, "").trimStart();
    if (h.startsWith("#EXTM3U")) report("hls", url, partsOf(h, url));
    else if (h.startsWith("<MPD") || (h.startsWith("<?xml") && h.includes("<MPD"))) report("dash", url);
  };
  const decode = (bytes) => {
    try { return new TextDecoder().decode(bytes.subarray(0, PEEK)); } catch { return ""; }
  };
  // Hosts even label playlists as images or HTML, so only skip types that can't be one.
  const skipType = (ct) => /javascript|ecmascript|text\/css|^font\/|woff/i.test(ct || "");

  // ---- fetch(): read only the first chunk of a copy, never the whole (possibly huge) body
  const origFetch = window.fetch;
  if (origFetch) {
    window.fetch = function (...args) {
      const p = origFetch.apply(this, args);
      p.then((res) => {
        try {
          if (!res.ok || !res.body || skipType(res.headers.get("content-type"))) return;
          const reader = res.clone().body.getReader();
          reader.read().then(({ value }) => {
            reader.cancel().catch(() => {});
            if (value) inspect(res.url, decode(value));
          }).catch(() => {});
        } catch {}
      }).catch(() => {});
      return p;
    };
  }

  // ---- XMLHttpRequest (hls.js, video.js, JW Player and most players use this)
  const XHR = window.XMLHttpRequest;
  if (XHR) {
    const origSend = XHR.prototype.send;
    XHR.prototype.send = function (...args) {
      this.addEventListener("load", () => {
        try {
          if (this.status >= 400 || skipType(this.getResponseHeader("content-type"))) return;
          const rt = this.responseType;
          if (rt === "" || rt === "text") inspect(this.responseURL, this.responseText.slice(0, PEEK));
          else if (rt === "arraybuffer" && this.response) inspect(this.responseURL, decode(new Uint8Array(this.response)));
        } catch {}
      });
      return origSend.apply(this, args);
    };
  }
})();
