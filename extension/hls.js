// Pure HLS helpers: read .m3u8 playlists. No chrome.* here, so plain Node can test it.

/** "A=1,B="x,y",C=z" -> {A:"1", B:"x,y", C:"z"} */
export function attrs(line) {
  const out = {};
  for (const m of line.matchAll(/([A-Z0-9-]+)=("([^"]*)"|[^,]*)/g)) out[m[1]] = m[3] ?? m[2];
  return out;
}

const abs = (uri, base) => new URL(uri, base).href;

/** Master playlist -> {variants, audios}; null when the text is a plain media playlist. */
export function parseMaster(text, base) {
  if (!/^#EXT-X-STREAM-INF:/m.test(text)) return null;
  const lines = text.split(/\r?\n/).map((l) => l.trim());
  const variants = [], audios = [];
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    if (l.startsWith("#EXT-X-MEDIA:")) {
      const a = attrs(l.slice(13));
      if (a.TYPE === "AUDIO") {
        audios.push({ group: a["GROUP-ID"], uri: a.URI ? abs(a.URI, base) : null, isDefault: a.DEFAULT === "YES" });
      }
    } else if (l.startsWith("#EXT-X-STREAM-INF:")) {
      const a = attrs(l.slice(18));
      let j = i + 1;
      while (j < lines.length && (!lines[j] || lines[j].startsWith("#"))) j++;
      if (j >= lines.length) break;
      variants.push({
        url: abs(lines[j], base), bandwidth: Number(a.BANDWIDTH) || 0,
        height: Number((a.RESOLUTION || "").split("x")[1]) || 0, codecs: a.CODECS || "", audio: a.AUDIO || null,
      });
    }
  }
  return { variants, audios };
}

/** Pick the best variant no taller than maxHeight (0 = no limit). H.264 wins a tie: it plays everywhere. */
export function pickVariant({ variants, audios }, maxHeight = 0) {
  const audioOnly = (v) => v.codecs && !/avc|hvc|hev|vp0?9|av01|dvh/i.test(v.codecs) && !v.height;
  let list = variants.filter((v) => !audioOnly(v));
  if (!list.length) list = variants;
  const fits = list.filter((v) => !maxHeight || !v.height || v.height <= maxHeight);
  const h264 = (v) => (/avc/i.test(v.codecs) ? 1 : 0);
  const best = (fits.length ? fits : [...list].sort((a, b) => a.height - b.height).slice(0, 1))
    .sort((a, b) => b.height - a.height || h264(b) - h264(a) || b.bandwidth - a.bandwidth)[0];
  if (!best) return null;
  const group = audios.filter((a) => a.group === best.audio);
  const track = group.find((a) => a.isDefault) || group[0];
  return { ...best, audioUrl: track?.uri || null };
}

/** Media playlist -> {segments, live, drm, duration}. A segment: {url, range, map, key, group, duration}. */
export function parseMedia(text, base) {
  const segments = [];
  let seq = 0, key = null, map = null, group = 0, duration = 0, dur = 0, range = null, drm = false;
  let lastEnd = 0, lastUrl = "";
  const readRange = (s, url) => {
    const [len, off] = s.split("@").map(Number);
    const start = Number.isFinite(off) ? off : (url === lastUrl ? lastEnd : 0);
    return { start, end: start + len - 1 };
  };
  for (const raw of text.split(/\r?\n/)) {
    const l = raw.trim();
    if (!l) continue;
    if (l.startsWith("#EXT-X-MEDIA-SEQUENCE:")) seq = Number(l.slice(22)) || 0;
    else if (l.startsWith("#EXTINF:")) dur = parseFloat(l.slice(8)) || 0;
    else if (l.startsWith("#EXT-X-BYTERANGE:")) range = l.slice(17);
    else if (l === "#EXT-X-DISCONTINUITY") { if (segments.length) group++; }
    else if (l.startsWith("#EXT-X-MAP:")) {
      const a = attrs(l.slice(11));
      const url = abs(a.URI, base);
      map = { url, range: a.BYTERANGE ? readRange(a.BYTERANGE, "") : null };
      if (segments.length && segments.at(-1).group === group) group++;    // new header -> new part
    } else if (l.startsWith("#EXT-X-KEY:")) {
      const a = attrs(l.slice(11));
      const plain = !a.KEYFORMAT || a.KEYFORMAT === "identity";
      if (a.METHOD === "NONE") key = null;
      else if (a.METHOD === "AES-128" && plain && a.URI) key = { url: abs(a.URI, base), iv: a.IV || null };
      else drm = true;                                                     // SAMPLE-AES, Widevine, FairPlay…
    } else if (!l.startsWith("#")) {
      const url = abs(l, base);
      const r = range ? readRange(range, url) : null;
      if (r) { lastEnd = r.end + 1; lastUrl = url; }
      segments.push({ url, range: r, map, key: key && { ...key, seq }, group, duration: dur });
      duration += dur; seq++; dur = 0; range = null;
    }
  }
  return { segments, live: !/^#EXT-X-ENDLIST/m.test(text), drm, duration };
}

/** 16-byte IV: the one in the playlist, or the segment's sequence number. */
export function ivFor(key) {
  const iv = new Uint8Array(16);
  if (key.iv) {
    const hex = key.iv.replace(/^0x/i, "").padStart(32, "0");
    for (let i = 0; i < 16; i++) iv[i] = parseInt(hex.substr(i * 2, 2), 16);
  } else {
    new DataView(iv.buffer).setUint32(12, key.seq);
  }
  return iv;
}

/** Some hosts glue a small picture in front of each piece. Return the piece without it. */
export function withoutPicture(b) {
  const pic = (b[0] === 0x89 && b[1] === 0x50) || (b[0] === 0xff && b[1] === 0xd8) || (b[0] === 0x47 && b[1] === 0x49 && b[2] === 0x46)
    || (b[0] === 0x42 && b[1] === 0x4d);
  if (!pic) return b;
  const stop = Math.min(b.length - 377, 256 * 1024);
  for (let i = 1; i < stop; i++) {
    if (b[i] === 0x47 && b[i + 188] === 0x47 && b[i + 376] === 0x47) return b.subarray(i);
  }
  return b;
}

/** A Windows-safe file name without extension. */
export function safeName(title) {
  const t = (title || "").replace(/[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g, "").replace(/[<>:"/\\|?*~]/g, " ")
    .replace(/\s+/g, " ").trim().slice(0, 120).replace(/^[. ]+|[. ]+$/g, "");
  return !t || /^(con|prn|aux|nul|com\d|lpt\d)$/i.test(t) ? `video ${t}`.trim() : t;
}

/** Folder typed in Settings -> safe path inside Downloads ("" = Downloads itself). */
export function safeFolder(path) {
  return (path || "").split(/[\\/]+/).map((p) => p.trim()).filter((p) => p && !/^\.+$/.test(p) && !/^[a-z]:$/i.test(p))
    .map(safeName).join("/");
}
