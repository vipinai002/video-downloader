// Pure helpers for deciding whether a network request is a downloadable video.
// Kept free of chrome.* so they can be unit-tested with plain Node.

const FILE_EXT = new Set(["mp4", "m4v", "webm", "mkv", "mov", "flv", "avi", "3gp", "wmv"]);
const SEGMENT_EXT = new Set(["ts", "m4s", "aac", "m4a", "vtt", "srt", "key", "jpg", "png", "webp", "gif",
  "cmfv", "cmfa", "cmft", "m4f"]);
const MIN_FILE_BYTES = 400 * 1024;   // smaller "videos" are usually ads, previews or thumbnails

// Hosts whose raw streams are useless (split audio/video, throttled) — the page link works better.
const PAGE_LINK_HOSTS = [/(^|\.)googlevideo\.com$/, /(^|\.)youtube\.com$/, /(^|\.)ytimg\.com$/,
  /(^|\.)fbcdn\.net$/, /(^|\.)cdninstagram\.com$/, /(^|\.)twimg\.com$/, /(^|\.)tiktokcdn[\w-]*\.com$/];

// Servers that only carry advertising videos. Ignored, unless you are on that company's own site.
const AD_HOSTS = ["teads.tv", "dms.licdn.com", "doubleclick.net", "googlesyndication.com", "2mdn.net", "adnxs.com",
  "innovid.com", "springserve.com", "spotxchange.com", "amazon-adsystem.com", "flashtalking.com", "celtra.com",
  "adform.net", "serving-sys.com", "smartadserver.com", "taboola.com", "outbrain.com", "moatads.com", "adsrvr.org",
  "rubiconproject.com", "pubmatic.com", "tremorhub.com", "unrulymedia.com", "criteo.com", "criteo.net", "yieldmo.com",
  "extremereach.io", "adsafeprotected.com", "vidazoo.com", "primis.tech", "sascdn.com", "trafficjunky.net",
  "exoclick.com", "exosrv.com", "tsyndicate.com", "juicyads.com", "magsrv.com"];
const hostOf = (url) => { try { return new URL(url).hostname.toLowerCase(); } catch { return ""; } };
const site = (host) => host.split(".").slice(-2)[0];

export function isAd(url, pageUrl) {
  const host = hostOf(url);
  if (!AD_HOSTS.some((a) => host === a || host.endsWith("." + a))) return false;
  const page = site(hostOf(pageUrl));
  return !(page === site(host) || (page === "linkedin" && host.endsWith("licdn.com")));
}

export function extOf(url) {
  try {
    const path = new URL(url).pathname.toLowerCase();
    const m = path.match(/\.([a-z0-9]{2,5})$/);
    return m ? m[1] : "";
  } catch { return ""; }
}

export function header(headers, name) {
  const h = (headers || []).find((x) => x.name.toLowerCase() === name);
  return h ? h.value : "";
}

/**
 * Classify a finished request. Returns {kind, size} or null.
 * kind: "hls" (.m3u8 stream), "dash" (.mpd stream) or "file" (plain video file).
 */
export function classify(url, contentType = "", contentLength = 0, requestType = "") {
  if (!/^https?:/i.test(url)) return null;
  let host = "";
  try { host = new URL(url).hostname; } catch { return null; }
  if (PAGE_LINK_HOSTS.some((re) => re.test(host))) return null;

  const ext = extOf(url);
  const ct = (contentType || "").toLowerCase().split(";")[0].trim();
  const size = Number(contentLength) || 0;

  if (ext === "m3u8" || ct.includes("mpegurl")) return { kind: "hls", size: 0 };
  if (ext === "mpd" || ct === "application/dash+xml") return { kind: "dash", size: 0 };

  if (SEGMENT_EXT.has(ext) || ct === "video/mp2t" || ct === "video/iso.segment") return null;
  if (/[/_-](seg|segment|chunk|frag|fragment)[-_]?\d+/i.test(url)) return null;  // pieces of a stream

  const looksVideo = FILE_EXT.has(ext) || ct.startsWith("video/");
  if (!looksVideo) return null;
  // A known small size means an ad/preview. Unknown size is OK if a <video> element asked for it.
  if (size && size < MIN_FILE_BYTES) return null;
  if (!size && requestType !== "media" && !FILE_EXT.has(ext)) return null;
  return { kind: "file", size };
}

/** Total size from "Content-Range: bytes 0-1023/52428800" (video players often fetch in ranges). */
export function totalFromRange(contentRange) {
  const m = /\/(\d+)\s*$/.exec(contentRange || "");
  return m ? Number(m[1]) : 0;
}

/** Short human label, e.g. "720p · master.m3u8". */
export function labelFor(url) {
  let name = "";
  try { name = decodeURIComponent(new URL(url).pathname.split("/").filter(Boolean).pop() || ""); } catch {}
  const q = url.match(/(?:^|[^\d])(2160|1440|1080|720|480|360|240)p?(?:[^\d]|$)/i);
  return [q ? `${q[1]}p` : "", name.slice(0, 60)].filter(Boolean).join(" · ");
}

/** Best guess at the one the user wants: a master HLS playlist, then DASH, then the biggest file. */
export function rank(item) {
  const name = item.url.toLowerCase();
  if (item.kind === "hls" && item.master) return 500;      // seen to list every quality, with sound
  if (item.kind === "hls") return /master|playlist|manifest/.test(name) ? 400 : /index/.test(name) ? 350 : 300;
  if (item.kind === "dash") return 250;
  return 100 + Math.min(99, Math.round((item.size || 0) / (20 * 1024 * 1024)));
}

/** The streams a "master" playlist is made of (every quality and sound track), or [] for a plain playlist. */
export function partsOfMaster(text, url) {
  if (!text.trimStart().startsWith("#EXTM3U") || !text.includes("#EXT-X-STREAM-INF")) return [];
  const parts = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const u = line.startsWith("#") ? (/^#EXT-X-MEDIA:.*URI="([^"]+)"/.exec(line) || [])[1] : line;
    if (u && parts.length < 60) { try { parts.push(new URL(u, url).href); } catch {} }
  }
  return parts;
}

/** Leave out streams that are only one part (one quality, or only the sound) of a stream that is listed too. */
export function withoutParts(items) {
  const bare = (u) => u.split(/[?#]/)[0];
  const parts = new Set(items.flatMap((x) => (x.children || []).map(bare)));
  // The files of a DASH stream lie in the folder of its manifest and are picture or sound only.
  const dash = items.filter((x) => x.kind === "dash").map((x) => bare(x.url).replace(/[^/]*$/, ""));
  return items.filter((x) => x.master || !(parts.has(bare(x.url)) || (x.kind === "file" && dash.some((d) => x.url.startsWith(d)))));
}

/** Players of big video sites shown inside another page (common on news sites). The app downloads these. */
export function embeddedPlayer(frameUrl) {
  let m;
  if ((m = /^https:\/\/(?:www\.)?youtube(?:-nocookie)?\.com\/embed\/([\w-]{11})(?:[?&#/]|$)/.exec(frameUrl))) {
    return { site: "YouTube", url: `https://www.youtube.com/watch?v=${m[1]}` };
  }
  if ((m = /^https:\/\/player\.vimeo\.com\/video\/\d+/.exec(frameUrl))) return { site: "Vimeo", url: frameUrl };
  if ((m = /^https:\/\/(?:www\.|geo\.)?dailymotion\.com\/(?:embed\/video\/|player[\w/]*\.html\?(?:.*&)?video=)(\w+)/.exec(frameUrl))) {
    return { site: "Dailymotion", url: `https://www.dailymotion.com/video/${m[1]}` };
  }
  if (/^https:\/\/www\.facebook\.com\/plugins\/video\.php/.test(frameUrl)) {
    const href = new URL(frameUrl).searchParams.get("href");
    if (/^https:\/\/(www\.)?facebook\.com\//.test(href || "")) return { site: "Facebook", url: href };
  }
  return null;
}

export function sortItems(items) {
  return [...items].sort((a, b) => rank(b) - rank(a) || b.time - a.time);
}

export function humanSize(n) {
  if (!n) return "";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i >= 2 ? 1 : 0)} ${u[i]}`;
}
