// Plays the shared queue in this browser, for phones above all. To the server this page is one
// more audio engine: it takes the same commands and reports the same events (see speaker.py).
// Songs arrive as whole files, so a browser can resume them after a dropout and keep playing
// with the screen locked. Coming songs are fetched completely before they are needed.
import { act, current, on, position, store } from "./api.js";
import { Rack } from "./effects.js";

const ALONE = 170000;            // go quiet after this long without the server, which gives up at 180 s
const PATIENCE = 45000;          // keep trying to fetch a song for this long
const KEEP = 60 << 20;           // larger songs are streamed and not held in memory
const HOLD = 100 << 20;          // about this much music is held in all
const hex = () => [...crypto.getRandomValues(new Uint8Array(8))].map(b => b.toString(16).padStart(2, "0")).join("");
const desktop = navigator.userAgent.match(/LinerDesktop\/([0-9a-f]{16})/)?.[1];

export const ref = desktop || localStorage.getItem("speaker") || (() => { const id = hex(); localStorage.setItem("speaker", id); return id; })();
export const inApp = !!desktop;  // the desktop app has an engine of its own
export const oldApp = !desktop && /Linux/.test(navigator.userAgent) && /AppleWebKit/.test(navigator.userAgent) && !/Chrom|Android/.test(navigator.userAgent);
const ua = navigator.userAgent, kind = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? (/Mobile/.test(ua) ? "Android phone" : "Android tablet")
  : `${/Firefox/.test(ua) ? "Firefox" : /Edg/.test(ua) ? "Edge" : /Chrom/.test(ua) ? "Chrome" : /Safari/.test(ua) ? "Safari" : "Browser"} on ${/Mac/.test(ua) ? "a Mac" : /Windows/.test(ua) ? "Windows" : "Linux"}`;
export const label = /phone/i.test(kind) ? "This phone" : /pad|tablet/i.test(kind) ? "This tablet" : "This browser";

let ws = null, wanted = false, session = hex(), seen = 0, alone = 0, retry = 500, unlocked = false, told = null;
let format = "opus-192", paused = false, seq = 0, cur = null, rest = [], next = null, fetching = null;
const stock = new Map();         // songs held in memory, by token
const els = inApp ? [] : [new Audio(), new Audio()];
const noOpus = els[0] && !els[0].canPlayType('audio/ogg; codecs="opus"');
let mp3 = noOpus;
const wait = ms => new Promise(r => setTimeout(r, ms));
const emit = (event, more = {}) => {
  const text = JSON.stringify({ event, ...more });
  if (event === "track") told = text; else if (event === "ended" || event === "error") told = null;
  if (ws?.readyState === 1) ws.send(text);
};

// -- effects -----------------------------------------------------------------

let graph = null, fx = null;    // the audio graph exists only once effects were wanted

/** Bring the effects in line with what is set. A player that was once led through the graph
 *  stays there, but with effects off the graph only passes sound on. */
function tune() {
  const wanted = fx?.on && fx.chain.some(e => e.on);
  if (!els.length || (!graph && !wanted)) return;
  if (!graph) {
    const ctx = new AudioContext({ latencyHint: "playback" });
    graph = { ctx, rack: null };
    ctx.onstatechange = () => { if (ctx.state === "running") tune(); };
  }
  const { ctx } = graph;
  if (ctx.state !== "running") { ctx.resume().catch(() => {}); if (!graph.rack) return; } // it needs a tap first, and the sound must not stop until then
  if (!graph.rack) {
    graph.rack = new Rack(ctx);
    graph.rack.output.connect(ctx.destination);
    for (const el of els) ctx.createMediaElementSource(el).connect(graph.rack.input);
  }
  graph.rack.set(wanted ? fx : null);
}

// -- songs -------------------------------------------------------------------

/** Ask the server to get a song ready, waiting out a network that is away. */
async function prepare(item, mine) {
  const begun = Date.now(), track = item.path.split(":")[1];
  for (let pause = 300; ; pause = Math.min(4000, pause * 2)) {
    let r = null;
    try { r = await fetch(`/api/tracks/${track}/prepare?format=${format}${mp3 ? "&mp3=1" : ""}`); } catch { /* offline for now */ }
    if (r?.ok) return r.json();
    if (r && r.status < 500) throw new Error(r.status === 404 ? "The file is missing." : await r.text());
    if (Date.now() - begun > PATIENCE || (mine && mine !== seq)) throw new Error("The server is not answering.");
    await wait(pause);
  }
}

function quiet(el) { el.pause(); if (el.blob) URL.revokeObjectURL(el.blob); el.blob = null; el.removeAttribute("src"); el.load(); }
const say = position => emit("track", { token: cur.item.token, position, source: cur.source,
  output: { rate: cur.source.rate, bits: cur.source.bits, channels: cur.source.channels, exact: false, converted: false, shared: true } });

async function start(item, at = 0) {
  const mine = ++seq, held = stock.get(item.token);
  fetching?.abort(); // the song wanted now comes first
  fetching = null;
  els.forEach(quiet);
  cur = { item, el: els[0], source: null, at };
  next = null;
  try {
    const got = held?.format === format ? held : await prepare(item, mine);
    if (mine !== seq) return;
    cur.source = got.source;
    const el = cur.el;
    el.src = got.blob ? el.blob = URL.createObjectURL(got.blob) : got.url;
    await new Promise((ok, no) => { el.onloadedmetadata = ok; el.onerror = () => no(el.error || new Error("damaged")); });
    if (mine !== seq) return;
    if (at > 0) el.currentTime = at;
    el.onerror = () => broken(mine);
    await sound(mine, at);
  } catch (e) {
    if (mine !== seq) return;
    if (e instanceof MediaError && !mp3 && format !== "flac") { mp3 = true; return start(item, at); }
    skip(e instanceof MediaError ? "This browser cannot play it." : e.message);
  }
}

async function sound(mine, at) {
  if (paused) return;
  if (graph && graph.ctx.state !== "running") graph.ctx.resume().catch(() => {});
  try { await cur.el.play(); } catch (e) {
    if (mine !== seq || e.name === "AbortError") return;
    unlocked = false;
    return emit("error", { kind: "device", token: cur.item.token, message: `${label.replace("This", "Your")} needs a tap before it may play. Press play on it.` });
  }
  if (mine === seq) { say(at); show(); }
}

/** The connection failed in the middle of a song: pick it up where it stopped. */
function broken(mine) {
  if (mine !== seq || !cur) return;
  const at = cur.el.currentTime || cur.at;
  setTimeout(() => { if (mine === seq) start(cur.item, at); }, 1000);
}

function skip(message) {
  emit("error", { kind: "decode", token: cur.item.token, message });
  advance();
}

function advance() {
  const item = rest.shift();
  if (!item) { stop(); return emit("ended"); }
  if (next?.ready && next.item.token === item.token) {
    const old = cur.el, mine = ++seq;
    cur = { item, el: next.el, source: next.source, at: 0 };
    next = null;
    cur.el.onerror = () => broken(mine);
    sound(mine, 0);   // at once: no waiting between the end of one song and the next
    quiet(old);
  } else start(item);
}

/** Fetch the coming songs, once the present one no longer needs the connection. With them in
 *  memory, minutes without a network go unnoticed. One at a time, the nearest first. */
async function ahead() {
  if (!cur?.source || fetching) return;
  const b = cur.el.buffered, at = cur.el.currentTime, end = b.length ? b.end(b.length - 1) : 0, left = cur.source.duration - at;
  if (end - at < left - 1.5) return;
  for (const token of stock.keys()) if (!rest.some(x => x.token === token)) stock.delete(token);
  if (rest[0] && stock.get(rest[0].token)?.format === format) load(rest[0]);
  let bytes = 0;
  const item = rest.find(x => { const s = stock.get(x.token); bytes += s?.blob?.size || 0; return s?.format !== format; });
  if (!item || bytes > HOLD) return;
  const f = fetching = new AbortController();
  try {
    const wanted = format, got = await prepare(item, seq), r = await fetch(got.url, { signal: f.signal });
    const small = r.ok && +r.headers.get("Content-Length") < KEEP;
    if (!small) f.abort();
    stock.set(item.token, { format: wanted, source: got.source, url: got.url, blob: small ? await r.blob() : null });
  } catch { /* tried again at the next tick */ }
  if (fetching === f) fetching = null;
}

/** Put the next song into the idle player, so that it starts the moment this one ends. */
function load(item) {
  if (next?.item.token === item.token && next.format === format) return;
  const el = els.find(x => x !== cur.el), s = stock.get(item.token);
  quiet(el);
  el.onerror = null;
  el.src = s.blob ? el.blob = URL.createObjectURL(s.blob) : s.url;
  el.load();
  next = { item, el, format, source: s.source, ready: true };
}

function stop() { seq++; fetching?.abort(); fetching = null; stock.clear(); els.forEach(quiet); cur = next = null; rest = []; told = null; show(); }

for (const el of els) {
  el.preload = "auto";
  el.addEventListener("ended", () => { if (el === cur?.el && cur.source) advance(); });
}
setInterval(() => {
  if (!cur?.source || paused || cur.el.paused) return;
  emit("position", { token: cur.item.token, position: cur.el.currentTime });
  ahead();
}, 1000);

const commands = {
  devices: () => emit("devices", { devices: outputs() }),
  device({ device }) {
    const was = format;
    format = device.transport === "pcm" ? "flac" : device.transport || format;
    mp3 = noOpus && format !== "flac";
    if (cur && was !== format) start(cur.item, cur.el.currentTime || cur.at);
  },
  play(m) { paused = !!m.paused; rest = [...(m.upcoming || [])]; start(m.item, m.position || 0); },
  upcoming({ after, items }) {
    if (cur?.item.token !== after) return;
    rest = [...items];
    if (next && next.item.token !== rest[0]?.token) { quiet(next.el); next = null; }
  },
  pause() { paused = true; if (!cur) return; cur.el.pause(); emit("paused", { position: cur.source ? cur.el.currentTime : cur.at }); show(); },
  resume() {
    paused = false;
    if (!cur) return;
    emit("resumed");
    if (cur.source) sound(seq, cur.el.currentTime);
  },
  seek({ position: at }) {
    if (!cur) return;
    if (!cur.source) return start(cur.item, at);
    cur.el.currentTime = Math.min(at, Math.max(0, cur.source.duration - 0.1));
    emit("position", { token: cur.item.token, position: cur.el.currentTime });
  },
  effects(m) { fx = m.effects; tune(); },
  stop,
};

// -- connection --------------------------------------------------------------

const outputs = () => [{ id: "browser", kind: "shared", name: kind, card: "", card_index: null, connected: true, busy: false, caps: null }];

function connect() {
  if (ws || !wanted) return;
  const s = ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/speaker`);
  s.onopen = () => {
    retry = 500;
    clearTimeout(alone);
    alone = 0;
    s.send(JSON.stringify({ id: ref, name: kind, session, seen, devices: outputs(), effects: "AudioContext" in window && "createMediaElementSource" in AudioContext.prototype }));
    if (told) s.send(told);
  };
  s.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.n) seen = m.n;
    commands[m.cmd]?.(m);
  };
  s.onclose = e => {
    ws = null;
    if (e.code === 4001) { wanted = false; return stop(); } // another tab of this browser took over
    alone ||= setTimeout(() => { alone = 0; session = hex(); stop(); }, ALONE);
    setTimeout(connect, retry);
    retry = Math.min(5000, retry * 2);
  };
}

/** Phones only let a page make sound after a tap, separately for each player. */
function unlock() {
  if (unlocked || cur?.source) return;
  unlocked = true;
  const nothing = "data:audio/wav;base64,UklGRiYAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQIAAAAAAA==";
  for (const el of els) { el.src = nothing; el.play().then(() => { if (el.src === nothing) el.pause(); }).catch(() => {}); }
}

/** Play here. Has to be called from a tap or click. */
export async function playHere() {
  unlock();
  wanted = true;
  connect();
  for (let i = 0; i < 50 && ws?.readyState !== 1; i++) await wait(100);
  await wait(150); // let the server read our greeting
  return act("output", { id: `${ref}|browser` });
}

// The page was reloaded, or opened again, while its browser is the chosen output.
const tabs = "BroadcastChannel" in window ? new BroadcastChannel("liner-speaker") : null;
let taken = false;
if (tabs) tabs.onmessage = e => { if (e.data === "who" && wanted) tabs.postMessage("me"); if (e.data === "me") taken = true; };
let asked = false;
if (!inApp) {
  let chosen = false;
  on("player", async () => {
    const here = store.player.output?.speaker === ref;
    if (wanted && chosen && !here) { // someone chose another output, so stop offering this one
      wanted = chosen = false;
      stop();
      emit("bye");
      return ws?.close();
    }
    chosen = here;
    if (!here || wanted || asked) return;
    asked = true;
    tabs?.postMessage("who");
    await wait(400);
    if (!taken) { wanted = true; connect(); }
  });
  document.addEventListener("click", () => { if (wanted) { unlock(); tune(); } }, true);
  addEventListener("pagehide", e => { if (!e.persisted) emit("bye"); });
}

// -- lock screen -------------------------------------------------------------

function show() {
  const m = navigator.mediaSession;
  if (!m) return;
  const t = cur && store.player?.queue?.find(x => x.qid === cur.item.token);
  m.playbackState = !cur ? "none" : paused ? "paused" : "playing";
  if (!t) return;
  m.metadata = new MediaMetadata({ title: t.title, artist: t.artist, album: t.album || "",
    artwork: t.cover ? [{ src: `/art/${t.cover}?s=640`, sizes: "640x640" }] : [] });
  for (const [name, f] of [["play", () => act("player/play")], ["pause", () => act("player/pause")], ["nexttrack", () => act("player/next")],
    ["previoustrack", () => act("player/previous")], ["seekto", d => act("player/seek", { position: d.seekTime })]]) {
    try { m.setActionHandler(name, f); } catch { /* not offered here */ }
  }
  if (cur?.source) try { m.setPositionState({ duration: cur.source.duration, position: Math.min(position(), cur.source.duration) }); } catch { /* old browser */ }
}
on("player", () => { if (cur && current()?.qid === cur.item.token) show(); });
