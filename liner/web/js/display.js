// The now-playing screen for a monitor or TV. It only watches; nothing here can control playback.
import { back, frame } from "./backdrop.js";
import { api, current, on, position, store } from "./api.js";
import { effectsOn } from "./effects.js";
import { fill, h, icon, khz, long, time, sentAs } from "./ui.js";

const ROWS = 12, PAUSED_FOR = 10 * 60e3;
const $ = id => document.getElementById(id);
let shown = null, listed = null, pausedAt = 0;

function coming(p) {
  const rest = p.queue.slice(p.index + 1);
  if (p.repeat === "all") rest.push(...p.queue.slice(0, p.index + 1));
  return rest.filter(t => !t.missing);
}

function song(t) {
  const key = `${t.qid} ${t.title} ${t.artist} ${t.album} ${t.cover}`;
  if (key === shown) return;
  shown = key;
  document.documentElement.style.setProperty("--tint", t.color || "#7fa3a8");
  const none = () => h("div", { class: "none" }, icon("albums"));
  const old = $("cover").querySelector("img");
  if (!t.cover) fill($("cover"), none());
  else if (old?.dataset.key !== t.cover) {
    const img = h("img", { alt: "", src: `/art/${t.cover}?s=1200`, "data-key": t.cover });
    img.decode().then(() => shown === key && fill($("cover"), img), () => shown === key && fill($("cover"), none()));
  }
  fill($("text"), h("h1", {}, t.title), h("p", { class: "artist" }, t.artist), t.album && h("p", { class: "album" }, t.album), h("p", { class: "made" }));
  made(t);
}

// One quiet line on where and by whom it was made.
async function made(t) {
  const m = await api(`tracks/${t.id}/making`).catch(() => null), el = $("text").querySelector(".made");
  if (!m || !el || current()?.id !== t.id) return;
  const names = xs => { const n = (xs || []).slice(0, 2).map(x => x.person); return n.join(" and "); };
  const parts = [["Recorded at ", names(m.studio)], ["Produced by ", names(m.producer)], ["Engineered by ", names(m.engineer)]].filter(x => x[1]);
  el.textContent = parts.slice(0, 2).map(x => x.join("")).join(" · ");
}

// The largest size that keeps the title on one line, or else the largest that shows all of it on two.
function fit() {
  const el = $("text").querySelector("h1");
  if (!el?.offsetHeight) return;
  const whole = [];
  for (const size of ["", "m", "l"]) {
    el.className = size;
    const line = parseFloat(getComputedStyle(el).lineHeight);
    if (el.offsetHeight < line * 1.5) return;
    if (el.scrollHeight < line * 2.5) whole.push(size);
  }
  el.className = whole[0] ?? "l";
}

function queue(p) {
  const list = coming(p), key = JSON.stringify([p.repeat, current()?.artist, list.length, list.slice(0, ROWS).map(t => [t.qid, t.title, t.artist])]);
  if (key === listed) return;
  listed = key;
  const more = list.length - ROWS, rows = list.slice(0, ROWS);
  const mixed = rows.some(t => t.artist !== current().artist); // an album needs no artist on every line
  $("now").classList.toggle("mixed", mixed);
  fill($("next"),
    h("h2", {}, p.repeat === "one" ? "Repeating this song" : "Up next",
      list.length > 0 && h("span", {}, more > 0 ? `and ${more.toLocaleString()} more` : long(list.reduce((s, t) => s + t.duration, 0)))),
    list.length ? h("ol", {}, rows.map(t => h("li", {}, h("b", {}, t.title), mixed && h("small", {}, t.artist), h("time", {}, digits(time(t.duration))))))
      : h("p", {}, "This is the last song in the queue."));
}

function status(p) {
  if (!store.online) return "Reconnecting to Clanker's Liner Notes…";
  if (p.state !== "playing") return "Paused";
  if (!p.stream) return "";
  const { source: i, output: o } = p.stream;
  if (effectsOn()) return `${i.format} ${i.dsd ? "" : khz(i.rate)} · Effects`.replace("  ", " ");
  if (sentAs(i)) return `${i.format} · Sent as ${sentAs(i)}`;
  if (i.dsd) return i.dop ? `${i.format} · Bit-perfect` : `${i.format} · Converted to ${khz(i.rate)}`;
  const path = o.converted ? "Converted" : o.shared ? "Shared mixer" : o.exact && !i.lossy ? "Bit-perfect" : "Direct";
  return `${i.format} ${i.bits && !i.lossy ? `${i.bits}-bit ` : ""}${khz(i.rate)} · ${path}`;
}

const text = (id, s) => { if ($(id).textContent !== s) $(id).textContent = s; };
// Digits keep equal widths so the time does not jitter; colons keep their natural one.
const digits = s => s.split(/(:)/).map(x => x === ":" ? h("i", {}, x) : x);
const clock = (id, s) => { if ($(id).textContent !== s) fill($(id), digits(s)); };

function tick() {
  const p = store.player, t = current();
  if (!p) return;
  const total = t?.duration || 0, at = Math.floor(position());
  if (t) {
    clock("elapsed", time(at));
    clock("left", `−${time(Math.ceil(total) - at)}`);
    text("status", status(p));
    $("fill").style.transform = `scaleX(${total ? Math.min(1, position() / total) : 0})`;
  }
  const playing = p.state === "playing" || p.state === "paused";
  if (p.state === "paused") pausedAt ||= Date.now(); else pausedAt = 0;
  document.body.classList.toggle("idle", !t || !playing || p.ended || (pausedAt && Date.now() - pausedAt > PAUSED_FOR) || false);
  back(p, t, coming(p)[0]);
}

function draw() {
  const p = store.player, t = current();
  if (t) { song(t); queue(p); }
  tick();
  fit();
}

function idle() {
  fill($("idle"), h("img", { src: "/icon.svg", alt: "" }), h("h1", {}, "Nothing playing"),
    store.hello?.address && h("p", {}, `Choose some music at ${store.hello.address}`));
}
const drift = () => {
  $("idle").style.setProperty("--x", `${(Math.random() * 40 - 20).toFixed(1)}vw`);
  $("idle").style.setProperty("--y", `${(Math.random() * 40 - 20).toFixed(1)}vh`);
  for (const k of ["--sx", "--sy"]) $("now").style.setProperty(k, `${(Math.random() * .8 - .4).toFixed(2)}vw`); // spares OLED TVs
};

on("player", draw);
on("effects", () => store.player && draw());
let again;
on("enriched", () => { clearTimeout(again); again = setTimeout(() => current() && made(current()), 1500); });
addEventListener("resize", fit);
document.fonts.ready.then(fit);
on("online", () => { idle(); tick(); });
idle();
on("display", tick);
setInterval(tick, 250);
requestAnimationFrame(frame);
setInterval(drift, 60e3);
