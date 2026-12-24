// What moves quietly behind the now-playing screen: a turntable or the song's spectrum.
import { position, store } from "./api.js";
import { fill, h } from "./ui.js";

const $ = id => document.getElementById(id);
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const spectra = new Map(); // track id -> { fps, bands, data }, or null while loading or unavailable
let kind = "", label = null, song = null, levels = null, last = 0;

async function load(id) {
  if (spectra.has(id)) return;
  spectra.set(id, null);
  while (spectra.size > 4) spectra.delete(spectra.keys().next().value);
  const r = await fetch(`/api/tracks/${id}/spectrum`).catch(() => null);
  if (!r?.ok) return;
  const raw = new Uint8Array(await r.arrayBuffer());
  if (spectra.has(id)) spectra.set(id, { fps: raw[0], bands: raw[1], data: raw.subarray(2) });
}

// The arm reaches from the edge of the record to its label as the song goes by.
function arm(done) {
  const away = 47.0, length = 41, radius = 31.5 - done * 18, base = 150.7; // see #arm and #disc in display.css
  const angle = Math.acos((away ** 2 + length ** 2 - radius ** 2) / (2 * away * length)) * 180 / Math.PI;
  return `${(Math.round((base - angle) * 4) / 4).toFixed(2)}deg`; // a small step every few seconds
}

// Called a few times a second with the player, the song and the one after it.
export function back(p, t, next) {
  const want = store.display || "still";
  if (want !== kind) document.body.dataset.back = kind = want;
  document.body.classList.toggle("still", p.state !== "playing");
  song = p.state === "playing" ? t : null;
  if (!t || kind === "none") return;
  if (kind === "record" || kind === "still") {
    if (label !== (t.cover || "")) {
      label = t.cover || "";
      fill($("label"), t.cover && h("img", { alt: "", src: `/art/${t.cover}?s=640` }));
    }
    $("record").style.setProperty("--arm", arm(t.duration ? Math.min(1, position() / t.duration) : 0));
  } else if (song) {
    load(t.id);
    if (next && spectra.get(t.id)) load(next.id); // ready when its turn comes
  }
}

export function frame(now) {
  requestAnimationFrame(frame);
  if (kind !== "spectrum" || now - last < 38) return; // about 25 a second is plenty
  last = now;
  const s = song && spectra.get(song.id), ctx = $("bars").getContext("2d"), { width: w, height: hi } = ctx.canvas;
  const n = s?.bands || levels?.length;
  if (!n || (!song && !levels?.some(v => v > .004))) return;
  if (levels?.length !== n) levels = new Float32Array(n);
  const at = s ? Math.floor(position() * s.fps) * n : 0;
  ctx.clearRect(0, 0, w, hi);
  ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--tint");
  const step = w / n;
  for (let i = 0; i < n; i++) {
    const v = ((s && !calm.matches ? s.data[at + i] : 0) || 0) / 255;
    levels[i] += (v - levels[i]) * (v > levels[i] ? .45 : .12); // rise quickly, fall gently
    const tall = levels[i] ** 1.4 * hi;
    ctx.fillRect(i * step + step * .12, hi - tall, step * .76, tall);
  }
}
