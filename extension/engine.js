// Downloads one video inside the browser: a plain file, or an HLS stream joined into an MP4.
// Data goes to the extension's private disk space (OPFS), not memory, so big videos are fine.
import { parseMaster, pickVariant, parseMedia, ivFor, withoutPicture } from "./hls.js";
import { Input, Output, ALL_FORMATS, BlobSource, EncodedPacketSink, EncodedVideoPacketSource,
  EncodedAudioPacketSource, Mp4OutputFormat, StreamTarget } from "./lib/mediabunny.min.mjs";

const PIECE = 4 * 1024 * 1024;      // plain files: size of one range request
const PARALLEL = 6;
const RETRIES = 5;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** An error whose text is meant for the user. */
export class UserError extends Error {}

const httpMessage = (status) => ({
  401: "The site refused the video (401). Sign in on the site, play the video, then try again.",
  403: "The site refused the video (403). Reload the page, press play, then try again.",
  404: "The video link no longer works (404). Reload the page, press play, then try again.",
  410: "The video link has expired (410). Reload the page, press play, then try again.",
  429: "The site says too many requests (429). Wait a few minutes, then try again.",
}[status] || `The site returned an error (${status}). Try again later.`);

export class Download {
  /** hooks: progress({percent, bytes, speed, text}), allow(url) sets the site's headers for that host. */
  constructor(job, hooks) {
    this.job = job;
    this.hooks = hooks;
    this.abort = new AbortController();
    this.bytes = 0;
    this.files = [];
    this.samples = [];
    this.hosts = new Map();
  }

  cancel() { this.abort.abort(); }

  // ---------------------------------------------------------------- network
  async request(url, headers, redirected = false) {
    const host = new URL(url).host;
    if (!this.hosts.has(host)) this.hosts.set(host, this.hooks.allow(url));
    await this.hosts.get(host);
    const r = await fetch(url, { headers, credentials: "include", cache: "no-store", signal: this.abort.signal });
    // Sent on to another server that hasn't been given the page's Referer yet: ask it again, properly.
    if (!r.ok && !redirected && r.redirected && !this.hosts.has(new URL(r.url).host)) {
      r.body?.cancel();
      return this.request(r.url, headers, true);
    }
    if (!r.ok) { const e = new UserError(httpMessage(r.status)); e.status = r.status; r.body?.cancel(); throw e; }
    return r;
  }

  /** Whole body as bytes, retried when the connection drops or the server hiccups. */
  async bytesOf(url, range) {
    const headers = range ? { Range: `bytes=${range.start}-${range.end}` } : undefined;
    for (let i = 0; ; i++) {
      try {
        const r = await this.request(url, headers);
        let data = new Uint8Array(await r.arrayBuffer());
        if (range) {
          if (r.status !== 206) data = data.slice(range.start, range.end + 1);   // server ignored the range
          if (data.length !== range.end - range.start + 1) throw new Error("incomplete piece");
        }
        return { data, url: r.url };
      } catch (e) {
        this.abort.signal.throwIfAborted();
        if (i >= RETRIES || [401, 403, 404, 410].includes(e.status)) {
          throw e instanceof UserError ? e : new UserError("The connection kept dropping. Check your internet and try again.");
        }
        await sleep(400 * 2 ** i);
      }
    }
  }

  async textOf(url) {
    const { data, url: finalUrl } = await this.bytesOf(url);
    return { text: new TextDecoder().decode(data).replace(/^\uFEFF/, "").trimStart(), url: finalUrl };
  }

  // ---------------------------------------------------------------- disk
  async tempFile(suffix) {
    const root = await navigator.storage.getDirectory();
    const name = `vdl-${this.job.id}-${suffix}`;
    this.files.push(name);
    return root.getFileHandle(name, { create: true });
  }

  async cleanup() {
    const root = await navigator.storage.getDirectory();
    for (const f of this.files) await root.removeEntry(f).catch(() => {});
  }

  /** Runs `make(i)` for 0..n-1 a few at a time and hands results to `use` strictly in order. */
  async inOrder(n, make, use) {
    const waiting = new Map();
    let next = 0;
    const launch = () => {
      while (next < n && waiting.size < PARALLEL) {
        const p = make(next);
        p.catch(() => {});          // reported when its turn comes
        waiting.set(next++, p);
      }
    };
    for (let i = 0; i < n; i++) {
      launch();
      const value = await waiting.get(i);
      waiting.delete(i);
      this.abort.signal.throwIfAborted();
      await use(value, i);
    }
  }

  got(bytes, fraction, text = "") {
    this.bytes += bytes;
    const now = performance.now();
    this.samples.push([now, this.bytes]);
    while (this.samples.length > 2 && now - this.samples[0][0] > 4000) this.samples.shift();
    const [t0, b0] = this.samples[0];
    const speed = now > t0 ? ((this.bytes - b0) * 1000) / (now - t0) : 0;
    this.hooks.progress({ percent: fraction == null ? -1 : Math.floor(fraction * 100), bytes: this.bytes, speed, text });
  }

  // ---------------------------------------------------------------- entry point
  /** Returns {file, ext, note}. */
  async run() {
    try {
      if (this.job.kind === "dash") throw new UserError("This kind of stream (DASH) needs the app. Open it and use “Send to app”.");
      if (this.job.kind === "hls") return await this.hls(this.job.url);
      return await this.plain(this.job.url);
    } catch (e) {
      if (e?.name === "QuotaExceededError") throw new UserError("Not enough free disk space for this video.");
      throw e;
    }
  }

  // ---------------------------------------------------------------- plain files
  async plain(url) {
    const first = await this.request(url, { Range: "bytes=0-1023" });
    const type = (first.headers.get("content-type") || "").toLowerCase();
    const total = first.status === 206 ? Number(/\/(\d+)$/.exec(first.headers.get("content-range") || "")?.[1]) || 0 : 0;
    const reader = first.body.getReader();
    let head = new Uint8Array(0);
    while (head.length < 16) {
      const { value, done } = await reader.read();
      if (done) break;
      const j = new Uint8Array(head.length + value.length);
      j.set(head); j.set(value, head.length); head = j;
    }
    const start = new TextDecoder().decode(head.subarray(0, 512)).trimStart();
    if (start.startsWith("#EXTM3U")) { reader.cancel(); return this.hls(url); }
    if (/^<(!doctype|html|head|\?xml)/i.test(start) || (type.startsWith("text/html") && start.startsWith("<"))) {
      reader.cancel();
      throw new UserError("The site sent a web page instead of the video. Reload the page, press play, then try again.");
    }
    const handle = await this.tempFile("file");
    const out = await handle.createWritable();
    try {
      if (total) {
        reader.cancel();
        const n = Math.ceil(total / PIECE);
        await this.inOrder(n, (i) => this.bytesOf(url, { start: i * PIECE, end: Math.min(total, (i + 1) * PIECE) - 1 }),
          async ({ data }) => { await out.write(data); this.got(data.length, (this.bytes + data.length) / total); });
      } else {
        const size = Number(first.headers.get("content-length")) || 0;
        await out.write(head);
        this.got(head.length, size ? head.length / size : null);
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          await out.write(value);
          this.got(value.length, size ? Math.min(1, (this.bytes + value.length) / size) : null);
        }
        if (size && !first.headers.get("content-encoding") && this.bytes !== size) {
          throw new UserError("The download stopped early. Try again.");
        }
      }
      await out.close();
    } catch (e) { await out.abort().catch(() => {}); throw e; }
    return { file: await handle.getFile(), ext: extension(head, type, url) };
  }

  // ---------------------------------------------------------------- HLS streams
  async hls(url) {
    let { text, url: base } = await this.textOf(url);
    if (!text.startsWith("#EXTM3U")) throw new UserError("The stream link has expired. Reload the page, press play, then try again.");
    let audioUrl = null;
    const master = parseMaster(text, base);
    if (master) {
      const v = pickVariant(master, this.job.quality);
      if (!v) throw new UserError("This stream has no video in it.");
      audioUrl = v.audioUrl === v.url ? null : v.audioUrl;
      ({ text, url: base } = await this.textOf(v.url));
    }
    const lists = [parseMedia(text, base)];
    if (audioUrl) { const a = await this.textOf(audioUrl); lists.push(parseMedia(a.text, a.url)); }
    if (lists.some((l) => l.drm)) throw new UserError("This video is copy-protected (DRM), so it can't be downloaded.");
    if (lists.some((l) => l.live)) throw new UserError("This is a live stream. It can be downloaded once it has ended.");
    if (lists.some((l) => !l.segments.length)) throw new UserError("This stream is empty. Reload the page and try again.");

    const total = lists.reduce((n, l) => n + l.segments.length, 0);
    const done = { n: 0, total };
    const parts = [];
    for (const [i, l] of lists.entries()) parts.push(await this.fetchList(l, i ? "audio" : "video", done));
    this.hooks.progress({ percent: 100, bytes: this.bytes, speed: 0, text: "Joining into an MP4…" });
    try {
      return { file: await this.toMp4(parts, lists[0].duration), ext: "mp4" };
    } catch (e) {
      this.abort.signal.throwIfAborted();
      if (e?.name === "QuotaExceededError") throw e;
      console.warn("MP4 step failed", e);
      if (parts.length > 1) throw new UserError("The video and sound couldn't be joined here. Use “Send to app” for this one.");
      const mp4 = lists[0].segments[0].map;
      return { file: parts[0].file, ext: mp4 ? "mp4" : "ts", note: "Saved as it came, because it couldn't be converted. VLC plays it." };
    }
  }

  /** Download every piece of one playlist into one file; remember where each continuous part starts. */
  async fetchList(list, suffix, done) {
    const handle = await this.tempFile(suffix);
    const out = await handle.createWritable();
    const keys = new Map(), maps = new Map();
    const keyOf = (k) => {
      if (!keys.has(k.url)) {
        keys.set(k.url, this.bytesOf(k.url).then(({ data }) => {
          if (data.length !== 16) throw new UserError("The site didn't hand over the stream's key. Reload the page and try again.");
          return crypto.subtle.importKey("raw", data, "AES-CBC", false, ["decrypt"]);
        }));
        keys.get(k.url).catch(() => {});
      }
      return keys.get(k.url);
    };
    const mapOf = (m) => {
      const id = m.url + JSON.stringify(m.range);
      if (!maps.has(id)) { maps.set(id, this.bytesOf(m.url, m.range)); maps.get(id).catch(() => {}); }
      return maps.get(id);
    };
    const groups = [];
    let pos = 0, current = -1;
    try {
      await this.inOrder(list.segments.length, async (i) => {
        const s = list.segments[i];
        let { data } = await this.bytesOf(s.url, s.range);
        if (s.key) {
          const key = await keyOf(s.key);
          try {
            data = new Uint8Array(await crypto.subtle.decrypt({ name: "AES-CBC", iv: ivFor(s.key) }, key, data));
          } catch { throw new UserError("A piece of the stream couldn't be unlocked. Reload the page and try again."); }
        }
        return withoutPicture(data);
      }, async (data, i) => {
        const s = list.segments[i];
        if (s.group !== current) {
          current = s.group;
          groups.push({ start: pos, end: pos });
          if (s.map) { const { data: init } = await mapOf(s.map); await out.write(init); pos += init.length; }
        }
        await out.write(data);
        pos += data.length;
        groups.at(-1).end = pos;
        done.n++;
        this.got(data.length, done.n / done.total);
      });
      await out.close();
    } catch (e) { await out.abort().catch(() => {}); throw e; }
    return { file: await handle.getFile(), groups };
  }

  /** Repackage the parts as one MP4. Copies the video as it is: fast, no quality loss. */
  async toMp4(parts, expected) {
    const handle = await this.tempFile("out");
    const writable = await handle.createWritable();
    const output = new Output({ format: new Mp4OutputFormat({ fastStart: false }), target: new StreamTarget(writable, { chunked: true }) });
    const inputs = [];
    const open = (part, g) => {
      const input = new Input({ formats: ALL_FORMATS, source: new BlobSource(part.file.slice(g.start, g.end)) });
      inputs.push(input);
      return input;
    };
    let video = null, audio = null, clock = 0, finished = false;
    try {
      const rounds = Math.max(...parts.map((p) => p.groups.length));
      if (parts.length > 1 && parts[0].groups.length !== parts[1].groups.length) throw new Error("parts don't line up");
      for (let r = 0; r < rounds; r++) {
        const main = open(parts[0], parts[0].groups[r]);
        const second = parts[1] ? open(parts[1], parts[1].groups[r]) : main;
        const vt = await main.getPrimaryVideoTrack();
        const at = await second.getPrimaryAudioTrack();
        if (r === 0) {
          if (!vt && !at) throw new Error("no tracks");
          if (parts[1] && !at) throw new Error("no sound track");
          if (vt) { video = new EncodedVideoPacketSource(await vt.getCodec()); output.addVideoTrack(video); }
          if (at) { audio = new EncodedAudioPacketSource(await at.getCodec()); output.addAudioTrack(audio); }
          await output.start();
        }
        const v0 = vt ? await vt.getFirstTimestamp() : Infinity, a0 = at ? await at.getFirstTimestamp() : Infinity;
        // Separate sound may count time from somewhere else entirely; then line the starts up.
        const apart = second !== main && Math.abs(v0 - a0) > 5;
        const zero = Math.min(v0, a0);
        const lanes = [];
        if (vt && video) lanes.push(await lane(vt, video, apart ? v0 : zero, r === 0));
        if (at && audio) lanes.push(await lane(at, audio, apart ? a0 : zero, r === 0));
        let end = clock;
        for (;;) {
          this.abort.signal.throwIfAborted();
          const l = lanes.filter((x) => x.packet).sort((x, y) => x.time() - y.time())[0];
          if (!l) break;
          const t = Math.max(0, clock + l.time());
          end = Math.max(end, t + l.packet.duration);
          await l.source.add(l.packet.clone({ timestamp: t }), l.meta);
          l.meta = undefined;
          await l.advance();
        }
        clock = end;
      }
      if (expected > 5 && clock < expected * 0.9) throw new Error(`only ${clock}s of ${expected}s could be read`);
      await output.finalize();
      finished = true;
      return await handle.getFile();
    } finally {
      if (!finished) { await output.cancel().catch(() => {}); await writable.abort().catch(() => {}); }
      for (const i of inputs) i.dispose?.();
    }
  }
}

async function lane(track, source, zero, first) {
  const it = new EncodedPacketSink(track).packets();
  const l = {
    source, packet: null, meta: first ? { decoderConfig: await track.getDecoderConfig() } : undefined,
    time() { return this.packet.timestamp - zero; },
    async advance() { const { value, done } = await it.next(); this.packet = done ? null : value; },
  };
  await l.advance();
  return l;
}

/** File ending from the content itself, then the type, then the address. */
export function extension(head, type, url) {
  const ascii = String.fromCharCode(...head.subarray(0, 16));
  if (ascii.slice(4, 8) === "ftyp") return ascii.slice(8, 10) === "qt" ? "mov" : "mp4";
  if (head[0] === 0x1a && head[1] === 0x45) return type.includes("matroska") || /\.mkv(\?|$)/i.test(url) ? "mkv" : "webm";
  if (ascii.startsWith("FLV")) return "flv";
  if (ascii.startsWith("RIFF")) return "avi";
  if (head[0] === 0x47) return "ts";
  const m = /\.(mp4|m4v|webm|mkv|mov|flv|avi|3gp|wmv)(\?|#|$)/i.exec(url);
  return m ? m[1].toLowerCase() : "mp4";
}
