// Player bar, full-screen now playing, queue, connections and the pop-up card.
import { act, api, current, on, position, setReceiver, store } from "./api.js";
import { art, btn, dialog, fill, grip, h, icon, iconBtn, khz, menu, sentAs, sortable, time, toast, year } from "./ui.js";
import { effectsOn } from "./effects.js";
import { effectNames } from "./rack.js";
import { supportButton } from "./support.js";
import { addToPlaylist, artistLink, markPlaying, pickOutput, pref } from "./views.js";

const $ = id => document.getElementById(id);
const wideScreen = matchMedia("(min-width: 800px)");
let links = null, linksFor = null, dismissed = null, cardTimer = null;

// -- signal path -----------------------------------------------------------

/** How closely the outputs in use are together. */
const timing = p => p.rooms.some(r => r.kind === "player") && p.rooms.some(r => r.kind !== "player") || new Set(p.rooms.map(r => r.kind)).size > 1 ? "Several outputs" : p.rooms[0].kind === "sonos" ? "Sonos group" : "In step";
function signal(p) {
  const s = p.stream;
  if (!s) return null;
  const { output: o } = s, i = { ...s.source, ...s.source.original }; // what the file is, however it was sent
  const sent = sentAs(i);
  if (o.network) return { from: i.lossy || i.dsd ? i.format : `${i.format} ${i.bits ? `${i.bits}-bit ` : ""}${khz(i.rate)}`, brief: sent || `FLAC ${+(o.rate / 1000).toFixed(1)}`, state: p.rooms?.length ? timing(p) : o.network, good: false };
  if (effectsOn()) return { from: i.lossy || i.dsd ? `${i.format}` : `${i.format} ${i.bits ? `${i.bits}-bit ` : ""}${khz(i.rate)}`, brief: sent || (i.dsd ? i.format : `${i.format} ${i.bits ? `${i.bits}/` : ""}${+(i.rate / 1000).toFixed(1)}`), state: "Effects", good: false };
  if (i.dsd && !sent) return { from: i.format, brief: i.format, state: i.dop ? "Bit-perfect" : "Converted", good: !!i.dop };
  const brief = `${i.format} ${i.bits ? `${i.bits}/` : ""}${+(i.rate / 1000).toFixed(1)}`;
  const from = i.lossy ? `${i.format} ${khz(i.rate)}` : `${i.format} ${i.bits ? `${i.bits}-bit ` : ""}${khz(i.rate)}`;
  if (sent) return { from: i.dsd ? i.format : from, brief: sent, state: "Compressed", good: false };
  const turned = p.output?.kind !== "network" && p.volume != null && p.volume < 100 && !p.output?.has_volume;
  const state = o.converted ? "Converted" : p.rooms?.length ? timing(p) : turned ? "Volume" : o.shared ? "Shared mixer" : o.exact ? (i.lossy ? "Direct" : "Bit-perfect") : "Direct";
  return { from, brief, state, good: !o.converted && !o.shared && !p.rooms?.length && !turned };
}
function showSignal() {
  const p = store.player, s = p.stream, x = signal(p);
  if (!s) return;
  const o = s.output;
  const steps = [
    ["File", x.from, s.source.lossy ? "MP3 is lossy: some detail was discarded when the file was made." : "Lossless"],
    sentAs(s.source) ? ["Player", `Compressed at ${khz(s.source.rate)}`, `Some detail is discarded to save data.${effectsOn() ? "" : " No gain, normalization or crossfade."}`] :
    s.source.dsd ? ["Player", s.source.dop ? "DSD bits passed through untouched" : `Converted to ${khz(s.source.rate)} PCM`, s.source.dop ? "Carried as DoP, for a DAC that plays DSD" : "DSD needs a DAC that plays it. This conversion adds no gain or limiting; SACDs often sound quieter than CDs."] :
    ["Player", s.source.lossy ? "Decoded at 32-bit" : effectsOn() ? "Samples passed on to the effects" : "Samples passed through untouched", "No normalization, crossfade or resampling here"],
    s.source.sent && ["Sent to", p.output?.speaker_name || "", sentAs(s.source) ? `${sentAs(s.source)} kbit/s, lossy, to use less data. You can change this under “Play on”.`
      : `${s.source.sent === "pcm" ? "Uncompressed" : "FLAC, lossless"}: the same samples arrive there.`],
    effectsOn() && ["Effects", effectNames().join(" → "), "They change the sound on purpose. Switch them off under Effects to hear the song untouched."],
    p.rooms?.length && ["Rooms", p.rooms.map(r => r.name).join(", "), { "In step": "Each room is kept in step by adding or leaving out a few samples now and then, so this is not bit-perfect.", "Sonos group": "The Sonos players keep themselves together." }[timing(p)] || "Players are kept in step with each other. Sonos and Chromecast are started at the same moment, but keep their own time."],
    p.output?.kind !== "network" && p.volume != null && (p.volume < 100 || p.rooms?.length > 0) && ["Volume", `${p.volume}%`, p.output?.has_volume ? "Set in the sound card itself." : "Calculated, with dither. For untouched samples, turn off “Volume control” under “Play on”."],
    ["Output", p.output?.name || "", o.network ? `The ${o.network} fetches and decodes the song itself.` : o.converted && !s.source.dsd ? "This output does not support the song’s format, so the audio is converted. You allowed this in the output settings."
      : p.output?.id?.endsWith("|browser") ? "The browser and this device’s own mixer control the final format."
      : o.shared ? "The desktop mixer controls the final format and may resample."
        : `${khz(o.rate)}, ${o.bits}-bit${o.exact && !effectsOn() ? ". The hardware receives exactly what is in the file." : ""}`],
  ].filter(Boolean);
  const usage = streaming() && h("section", { class: "traffic" }, h("h3", {}, "Data used"),
    bandwidth(() => !usage.isConnected), h("small", { class: "dim" }, AHEAD));
  const d = dialog("Signal path", [h("ol", { class: "signal" }, steps.map(([a, b, c]) => h("li", {}, h("small", {}, a), h("b", {}, b), h("span", { class: "dim" }, c)))), usage, h("div", { class: "row end" }, btn("Effects", () => { d.close(); closeSheet(); setTimeout(() => { location.hash = "/effects"; }, 60); }, { ico: "effects" }))]);
}

// -- how much data streaming uses -------------------------------------------

const speed = bits => bits >= 999500 ? `${(bits / 1e6).toFixed(1)} Mbit/s` : `${Math.round(bits / 1000)} kbit/s`;
const amount = bytes => bytes >= 1e9 ? `${(bytes / 1e9).toFixed(2)} GB` : `${(bytes / 1e6).toFixed(1)} MB`;
const streaming = () => !!(store.player.stream && store.player.output?.speaker);

/** Live figures. They are only asked for while they are on screen: `gone` says when to stop. */
function bandwidth(gone) {
  const now = h("b", {}, "…"), minute = h("b", {}, "…"), total = h("b", {}, "…");
  const el = h("dl", { class: "usage" }, h("dt", {}, "Right now"), h("dd", {}, now), h("dt", {}, "Average, last minute"), h("dd", {}, minute),
    h("dt", {}, "Total sent here"), h("dd", {}, total));
  const tick = async () => {
    if (gone()) return;
    try {
      const u = await api("bandwidth");
      now.textContent = u.now ? speed(u.now) : "Idle";
      minute.textContent = speed(u.minute);
      total.textContent = amount(u.total);
    } catch { now.textContent = minute.textContent = "Unknown"; }
    setTimeout(tick, 1000);
  };
  setTimeout(tick);
  return el;
}
const AHEAD = "Songs are fetched ahead of time, so data arrives in bursts.";

// -- controls shared by bar and sheet ---------------------------------------

function controls() {
  const el = h("div", { class: "transport" },
    iconBtn("shuffle", "Shuffle", () => act("player/shuffle", { on: !store.player.shuffle }), "shuffle"),
    iconBtn("prev", "Previous", () => act("player/previous")),
    iconBtn("play", "Play", () => act("player/toggle"), "pp"),
    iconBtn("next", "Next", () => act("player/next")),
    iconBtn("repeat", "Repeat", () => act("player/repeat", { mode: { off: "all", all: "one", one: "off" }[store.player.repeat] }), "repeat"));
  el.update = () => {
    const p = store.player, [sh, , pp, , rp] = el.children;
    sh.setAttribute("aria-pressed", String(p.shuffle));
    const playing = p.state === "playing";
    if (pp.dataset.s !== String(playing)) {
      pp.dataset.s = String(playing);
      fill(pp, icon(playing ? "pause" : "play"));
      pp.title = playing ? "Pause" : "Play";
      pp.setAttribute("aria-label", pp.title);
    }
    fill(rp, icon(p.repeat === "one" ? "repeat1" : "repeat"));
    rp.setAttribute("aria-pressed", String(p.repeat !== "off"));
    rp.title = { off: "Repeat is off", all: "Repeating the queue", one: "Repeating this song" }[p.repeat];
    rp.setAttribute("aria-label", rp.title);
    [...el.children].forEach(b => { b.disabled = !p.queue?.length; });
  };
  return el;
}

function seekbar() {
  const now = h("span", {}, "0:00"), end = h("span", {}, "0:00");
  const input = h("input", { type: "range", min: "0", max: "1", step: "any", value: "0", "aria-label": "Position" });
  let held = false;
  input.addEventListener("input", () => { held = true; paint(+input.value); });
  input.addEventListener("change", () => { held = false; act("player/seek", { position: +input.value }); });
  const paint = t => {
    const d = current()?.duration || 0;
    now.textContent = time(t);
    input.style.setProperty("--p", d ? `${Math.min(100, 100 * t / d)}%` : "0%");
    input.setAttribute("aria-valuetext", `${time(t)} of ${time(d)}`);
  };
  const el = h("div", { class: "seek" }, now, input, end);
  el.tick = () => { if (!held) { const t = position(); input.value = t; paint(t); } };
  el.update = () => { const d = current()?.duration || 0; input.max = d || 1; input.disabled = !d; end.textContent = time(d); el.tick(); };
  return el;
}

function volume() {
  const input = h("input", { type: "range", min: "0", max: "100", "aria-label": "Volume" });
  let timer;
  input.addEventListener("input", () => {
    input.style.setProperty("--p", `${input.value}%`);
    clearTimeout(timer);
    timer = setTimeout(() => { timer = null; act("player/volume", { percent: +input.value }); }, 80);
  });
  const el = h("div", { class: "volume" }, icon("volume"), input);
  el.update = () => {
    const v = store.player.volume;
    el.hidden = v == null;
    input.title = store.player.rooms?.length ? "Volume of all rooms. Each room has its own under “Play on”." : "Volume";
    if (v != null && !timer) { input.value = v; input.style.setProperty("--p", `${v}%`); }
  };
  return el;
}

// Volume on the AV receiver. Buttons, not a slider: one stray tap can't be loud.
function receiverVolume() {
  const send = async (path, body) => { const r = await act(`receiver/${path}`, body); if (r) setReceiver(r); return r; };
  const mute = iconBtn("volume", "Mute", () => send("mute", { on: !store.receiver.muted }));
  const level = h("output", {});
  const stepper = (name, label, db) => {
    const b = iconBtn(name, label, e => { if (e.detail === 0) send("step", { db }); }); // keyboard
    let hold = 0;
    const stop = () => { hold++; };
    b.addEventListener("pointerdown", async e => {
      if (e.button || b.disabled) return;
      const mine = ++hold;
      let wait = 400; // hold to keep going, one confirmed step at a time
      while (await send("step", { db })) {
        await new Promise(r => setTimeout(r, wait));
        wait = 250;
        if (mine !== hold) return;
      }
    });
    for (const ev of ["pointerup", "pointercancel", "pointerleave", "blur", "contextmenu"]) b.addEventListener(ev, stop);
    b.addEventListener("contextmenu", e => e.preventDefault());
    addEventListener("blur", stop);
    return b;
  };
  const down = stepper("minus", "Volume down", -1), up = stepper("plus", "Volume up", 1);
  const el = h("div", { class: "rxvol", role: "group", "aria-label": "Receiver volume" }, mute, down, level, up);
  el.update = () => {
    const r = store.receiver;
    el.hidden = !r;
    if (!r) return;
    const ready = r.online && r.on;
    [mute, down, up].forEach(b => { b.disabled = !ready; });
    level.textContent = !r.online ? "Offline" : !r.on ? "Standby" : r.volume == null ? "–" : `${r.volume.toFixed(1).replace("-", "−")} dB`;
    level.classList.toggle("dim", !ready || r.muted);
    if (mute.dataset.m !== String(r.muted)) {
      mute.dataset.m = String(r.muted);
      fill(mute, icon(r.muted ? "muted" : "volume"));
    }
    mute.setAttribute("aria-pressed", String(r.muted));
    mute.title = r.muted ? "Unmute" : "Mute";
    mute.setAttribute("aria-label", mute.title);
    el.title = ready ? r.name : `${r.name}: ${r.online ? "in standby" : "not answering"}`;
  };
  return el;
}

const signalBadge = () => {
  let tip = null, timer;
  const hide = () => { clearTimeout(timer); tip?.remove(); tip = null; el.removeAttribute("aria-describedby"); };
  const show = () => {
    if (tip || !streaming() || !el.isConnected) return;
    const mine = tip = h("div", { class: "tip", role: "tooltip", id: "usage-tip" }, h("strong", {}, "Streaming from the server"),
      bandwidth(() => tip !== mine || !el.getClientRects().length), h("small", {}, AHEAD));
    document.body.append(mine);
    const b = el.getBoundingClientRect();
    mine.style.left = `${Math.max(8, Math.min(b.left + b.width / 2 - mine.offsetWidth / 2, innerWidth - mine.offsetWidth - 8))}px`;
    mine.style.bottom = `${innerHeight - b.top + 6}px`;
    el.setAttribute("aria-describedby", "usage-tip");
  };
  const el = h("button", { type: "button", class: "badge", onclick: () => { hide(); showSignal(); },
    onpointerenter: e => { if (e.pointerType !== "touch") timer = setTimeout(show, 150); }, onpointerleave: hide,
    onfocus: () => { if (el.matches(":focus-visible")) show(); }, onblur: hide,
    onkeydown: e => { if (e.key === "Escape" && tip) { e.stopPropagation(); hide(); } } });
  el.update = () => {
    const x = signal(store.player);
    el.hidden = !x;
    if (tip && !streaming()) hide();
    if (x) {
      fill(el, h("i", { class: x.good ? "lamp" : "lamp off" }), `${x.brief} · ${x.state}`);
      el.setAttribute("aria-label", `Signal path: ${x.from}, ${x.state}`);
    }
  };
  return el;
};

const linkBadge = cls => {
  const el = h("button", { type: "button", class: `ib links ${cls || ""}`, onclick: () => openPanel("links") }, icon("links"), h("em", {}));
  el.update = () => {
    const n = linksFor === current()?.id && links ? links.count : 0;
    el.lastChild.textContent = n || "";
    el.classList.toggle("has", n > 0);
    el.title = n ? `${n} connections in your library` : "Connections";
    el.setAttribute("aria-label", el.title);
  };
  return el;
};

// -- bar -------------------------------------------------------------------

const parts = [];
const part = x => { parts.push(x); return x; };

function buildBar() {
  const cover = h("button", { type: "button", class: "cov", "aria-label": "Open now playing", onclick: openSheet });
  const text = h("div", { class: "np" });
  const notice = h("div", { class: "notice", role: "alert", hidden: true });
  const out = h("button", { type: "button", class: "out", onclick: pickOutput }, icon("speaker"), h("span", {}));
  const left = h("div", { class: "left" }, cover, text);
  left.addEventListener("click", e => { if (!wideScreen.matches && !e.target.closest("button")) openSheet(); });
  $("bar").append(notice, left,
    h("div", { class: "mid" }, part(controls()), part(seekbar())),
    h("div", { class: "right" }, part(signalBadge()), part(volume()), part(receiverVolume()), part(linkBadge()),
      iconBtn("queue", "Queue", () => openPanel("queue"), "wide"), out));
  let shown;
  part({
    update() {
      const p = store.player, t = current();
      if (shown !== t?.qid || !t) {
        shown = t?.qid;
        fill(cover, art(t?.cover, 160));
        fill(text, ...(t ? [h("a", { class: "t", href: `#/album/${t.album_id}` }, t.title), h("div", { class: "s" }, artistLink(t))]
          : [h("span", { class: "t dim" }, "Nothing playing")]));
      }
      const place = p.output?.speaker && !p.output.id.endsWith("|browser") ? `${p.output.speaker_name}: ` : "";
      out.lastChild.textContent = p.rooms?.length > 1 ? `${p.rooms.length} rooms` : p.output ? place + p.output.name : "Choose output";
      out.title = `Playing on: ${p.rooms?.length ? p.rooms.map(r => r.name).join(", ") : p.output?.name || "not chosen"}`;
      out.classList.toggle("ask", !p.output);
      const n = p.notice;
      notice.hidden = !n || n.id === notice.dismissed;
      if (n) {
        fill(notice, ...[h("span", {}, n.message),
          ["unsupported", "device", "no_output"].includes(n.kind) && btn("Choose output", pickOutput),
          n.kind === "unsupported" && p.output?.kind === "hardware" && btn("Convert for this output", () => act("output/prefs", { id: p.output.id, allow_conversion: true })),
          iconBtn("close", "Dismiss", () => { notice.dismissed = n.id; notice.hidden = true; })].filter(Boolean));
      }
    },
  });
}

// -- full-screen now playing -------------------------------------------------

function buildSheet() {
  const cover = h("div", { class: "bigcover" }), text = h("div", { class: "np" });
  $("sheet").append(
    h("header", {}, iconBtn("down", "Close now playing", closeSheet), h("span", { class: "grow" }), iconBtn("more", "More", e => {
      const t = current();
      if (t) menu(e.currentTarget, [
        ["Add to playlist…", () => addToPlaylist({ tracks: [t.id] }, `“${t.title}”`)],
        ["Go to album", () => { closeSheet(); setTimeout(() => { location.hash = `/album/${t.album_id}`; }, 60); }],
        ["Go to artist", () => { closeSheet(); setTimeout(() => { location.hash = `/artist/${t.artist_id}`; }, 60); }]]);
    })),
    h("div", { class: "stage" }, cover, h("div", { class: "side" }, text, part(seekbar()), part(controls()), part(volume()), part(receiverVolume()),
      h("div", { class: "row foot" }, part(signalBadge()), h("span", { class: "grow" }), iconBtn("effects", "Effects", () => { closeSheet(); setTimeout(() => { location.hash = "/effects"; }, 60); }), iconBtn("speaker", "Choose output", pickOutput),
        part(linkBadge()), iconBtn("queue", "Queue", () => openPanel("queue"))))));
  let shown;
  part({
    update() {
      const t = current();
      if (shown === t?.qid) return;
      shown = t?.qid;
      fill(cover, art(t?.cover, 1200, "", t ? `Cover of ${t.album}` : ""));
      fill(text, h("h1", {}, t?.title || "Nothing playing"), h("p", {}, t ? `${t.artist} — ${t.album}` : ""));
      document.documentElement.style.setProperty("--tint", t?.color || "transparent");
    },
  });
}
export function openSheet() {
  if (!$("sheet").hidden) return;
  closePanel();
  hideCard();
  $("sheet").hidden = false;
  history.pushState({ ...history.state, overlay: true }, "");
  $("sheet").querySelector("button").focus({ preventScroll: true });
}
function closeSheet() { if (!$("sheet").hidden) history.back(); }

// -- side panel --------------------------------------------------------------

let tab = null;
export function openPanel(which) {
  const el = $("panel");
  if (tab === which && wideScreen.matches && $("sheet").hidden) return closePanel();
  if (!tab && !wideScreen.matches) history.pushState({ ...history.state, overlay: true }, "");
  else if (!tab && !$("sheet").hidden) history.pushState({ ...history.state, overlay: true }, "");
  tab = which;
  el.hidden = false;
  document.body.classList.add("panel-open");
  hideCard();
  drawPanel(true);
}
function closePanel(fromHistory) {
  if (!tab) return;
  tab = null;
  $("panel").hidden = true;
  document.body.classList.remove("panel-open");
  if (!fromHistory && history.state?.overlay) history.back();
}
addEventListener("popstate", () => {
  // Phone "back" closes what is on top, one layer at a time.
  if (tab && (!wideScreen.matches || !$("sheet").hidden)) closePanel(true);
  else if (!$("sheet").hidden) $("sheet").hidden = true;
});
addEventListener("keydown", e => {
  if (e.key !== "Escape" || document.querySelector("dialog[open], .menu")) return;
  if (!$("card").hidden) dismissCard();
  else if (tab) closePanel();
  else closeSheet();
});

function drawPanel(fresh) {
  if (!tab) return;
  const el = $("panel"), old = el.querySelector(".scroll"), keep = old && !fresh ? old.scrollTop : null;
  if (el.querySelector("[data-busy]")) return; // mid-drag
  const tabBtn = (id, label) => h("button", { type: "button", role: "tab", "aria-selected": String(tab === id), onclick: () => { tab = id; drawPanel(true); } }, label);
  const n = links && linksFor === current()?.id ? links.count : 0;
  const body = h("div", { class: "scroll" }, tab === "queue" ? queueView() : linksView());
  fill(el, h("header", {}, h("div", { class: "ptabs", role: "tablist" }, tabBtn("queue", "Queue"), tabBtn("links", n ? `Connections (${n})` : "Connections")),
    iconBtn("close", "Close panel", () => closePanel())), body);
  if (keep != null) body.scrollTop = keep;
  else if (tab === "queue") body.querySelector(".on")?.scrollIntoView({ block: "center" });
}

function queueView() {
  const p = store.player, q = p.queue || [];
  if (!q.length) return h("p", { class: "empty" }, "The queue is empty. Play an album, or add songs from their menu.");
  const list = h("div", { class: "tracks covers queue" }, q.map((t, i) => h("div", {
    class: `track ${i === p.index ? "on" : ""} ${i < p.index ? "past" : ""}`, "data-sort": t.qid,
    onclick: e => { if (!e.target.closest("a, button.ib")) act("queue/jump", { qid: t.qid }); },
  }, grip(), art(t.cover, 160), h("div", { class: "main" }, h("button", { type: "button", class: "t" }, t.title), h("div", { class: "s" }, t.artist)),
  h("span", { class: "d" }, time(t.duration)), iconBtn("close", `Remove ${t.title}`, () => act("queue/remove", { qid: t.qid })))));
  sortable(list, (qid, to) => act("queue/move", { qid, to }));
  const left = q.slice(p.index + 1).reduce((s, t) => s + t.duration, 0) + Math.max(0, (current()?.duration || 0) - position());
  return [h("div", { class: "row between" }, h("span", { class: "dim" }, `${q.length - Math.max(0, p.index)} to play, ${time(left)} left`),
    h("span", { class: "row" }, h("button", { type: "button", class: "textbtn", onclick: () => addToPlaylist({ tracks: q.map(t => t.id) }, "the queue") }, "Save"),
      h("button", { type: "button", class: "textbtn", onclick: () => act("queue/clear") }, "Clear"))), list];
}

// -- connections -------------------------------------------------------------

async function loadLinks(force) {
  const t = current();
  if (!t) { links = linksFor = null; return refreshLinks(); }
  if (linksFor === t.id && !force) return;
  if (linksFor !== t.id) { links = null; linksFor = t.id; hideCard(); }
  const got = await api(`tracks/${t.id}/connections`).catch(() => null);
  if (current()?.id !== t.id || !got) return;
  links = got;
  refreshLinks();
  if (store.player.state === "playing") showCard(t);
}
function refreshLinks() {
  parts.forEach(p => p.classList?.contains("links") && p.update());
  if (tab === "links") drawPanel();
}

const mini = (a, sub) => h("div", { class: "mini" },
  h("a", { href: `#/album/${a.album_id || a.id}`, onclick: leave }, art(a.cover, 160)),
  h("div", { class: "main" }, h("a", { class: "t", href: `#/album/${a.album_id || a.id}`, onclick: leave }, a.title), h("div", { class: "s" }, sub)),
  iconBtn("play", `Play ${a.title}`, () => act("play", a.album_id ? { tracks: [a.id] } : { album: a.id, shuffle: false })),
  iconBtn("queue", `Add ${a.title} to queue`, async () => { if (await act("queue/add", a.album_id ? { tracks: [a.id] } : { album: a.id })) toast(`Added ${a.title} to the queue`); }));
// On a phone the panel covers the page, so following a link has to close it.
function leave(e) {
  if (wideScreen.matches && $("sheet").hidden) return;
  e.preventDefault();
  const to = e.currentTarget.getAttribute("href"), both = !$("sheet").hidden;
  history.go(both ? -2 : -1);
  tab = null;
  $("panel").hidden = true;
  $("sheet").hidden = true;
  document.body.classList.remove("panel-open");
  setTimeout(() => { location.hash = to; }, 80);
}

function linksView() {
  const t = current();
  if (!t) return h("p", { class: "empty" }, "Play something to see how it connects to the rest of your library.");
  if (!links) return h("p", { class: "empty" }, "Looking…");
  const c = links, names = xs => xs.length < 3 ? xs.join(" and ") : `${xs.slice(0, -1).join(", ")} and ${xs.at(-1)}`;
  const role = v => [v.roles, v.begin && `${year(v.begin)}–${year(v.end)}`].filter(Boolean).join(", ");
  const empty = !c.count && !c.elsewhere.length && !c.recorded_by.length && !c.credits.length && !hasMaking(c.making);
  return [
    h("p", { class: "for" }, "For ", h("b", {}, t.title)),
    c.is_cover && h("p", { class: "dim" }, "This is a cover."),
    t.artist_id && supportButton(t.artist_id),
    empty && h("p", { class: "empty" }, "No connections found yet. Clanker's Liner Notes checks MusicBrainz the first time a song plays, so more can appear in a moment."),
    madeOf(c.making),
    c.versions.length > 0 && h("section", {}, h("h3", {}, "Other recordings of this song"),
      c.versions.map(v => mini(v, [v.artist, ` · ${v.album}`]))),
    c.members.map(m => h("section", {}, h("h3", {}, m.artist), h("p", { class: "dim" }, m.via.map(v => v.roles === "solo" ? `${v.person}’s own records` : `${v.person}${role(v) ? ` (${role(v)})` : ""}`).join("; ")),
      m.albums.map(a => mini(a, [year(a.date)])))),
    c.players.map(p => h("section", {}, h("h3", {}, p.person), h("p", { class: "dim" }, `${p.here.replaceAll(",", ", ").replace(/ {2,}/g, " ")} on this song`),
      p.albums.map(a => mini(a, `${a.artist} · ${a.role}`)))),
    c.crew.map(p => h("section", {}, h("h3", {}, makerLink(p.kind, p)), h("p", { class: "dim" }, p.kind === "studio" ? "Also used for these albums" : `${p.here || p.kind} on this album`),
      p.albums.slice(0, 5).map(a => mini(a, p.kind === "studio" ? a.artist : `${a.artist} · ${a.role}`)))),
    c.elsewhere.length > 0 && h("section", {}, h("h3", {}, "Related bands you don’t have"),
      h("ul", { class: "plain" }, c.elsewhere.map(e => h("li", {}, h("b", {}, e.artist), h("small", {}, names(e.via)))))),
    c.recorded_by.length > 0 && h("section", {}, h("h3", {}, "Also recorded by"),
      h("ul", { class: "plain" }, c.recorded_by.map(r => h("li", {}, h("b", {}, r.artist), h("small", {}, r.year))))),
    c.credits.length > 0 && h("section", {}, h("h3", {}, "On this recording"),
      h("ul", { class: "plain" }, c.credits.map(r => h("li", {}, h("b", {}, r.id ? makerLink(r.kind, r) : r.person), h("small", {}, r.role))))),
  ];
}
const makerLink = (kind, p) => h("a", { class: "maker", href: `#/${kind === "studio" ? "studio" : "person"}/${p.id}`, onclick: leave }, p.name || p.person);
const hasMaking = m => !!m && !!(m.writer?.length || m.recorded || m.studio?.length || m.producer?.length || m.engineer?.length);
/** Where, when and by whom the playing song was made. */
function madeOf(m) {
  if (!hasMaking(m)) return null;
  const people = (label, xs, kind) => xs?.length > 0 && h("li", {}, h("small", {}, label),
    h("span", {}, xs.flatMap((p, i) => [i > 0 && ", ", p.known ? makerLink(kind, p) : p.person])));
  return h("section", {}, h("h3", {}, "How it was made"), h("ul", { class: "making" },
    people(m.writer?.length > 1 ? "Songwriters" : "Songwriter", m.writer, "person"), people("Studio", m.studio, "studio"), m.recorded && h("li", {}, h("small", {}, "Recorded"), h("span", {}, m.recorded)),
    people("Producer", m.producer, "producer"), people("Engineer", m.engineer, "engineer")),
  h("p", {}, h("a", { class: "maker", href: `#/album/${m.album_id}`, onclick: leave }, "Full credits and the story")));
}

// -- the unobtrusive card ----------------------------------------------------
// Never takes focus, never covers the controls, leaves by itself, and once
// dismissed stays away for the rest of the song.

function showCard(t) {
  const x = links?.headline, el = $("card");
  if (!x || !pref.card || tab || dismissed === t.qid || !$("sheet").hidden || !el.hidden || !wideScreen.matches) return;
  dismissed = t.qid; // once per song
  fill(el, 
    h("button", { type: "button", class: "body", onclick: () => openPanel("links") }, art(x.cover, 160),
      h("span", {}, h("b", {}, x.text), h("small", {}, x.sub), links.count > 1 && h("small", {}, `and ${links.count - 1} more`))),
    iconBtn("close", "Dismiss", dismissCard));
  el.hidden = false;
  const arm = () => { clearTimeout(cardTimer); cardTimer = setTimeout(hideCard, 12000); };
  el.onpointerenter = () => clearTimeout(cardTimer);
  el.onpointerleave = arm;
  arm();
}
function hideCard() { clearTimeout(cardTimer); $("card").hidden = true; }
function dismissCard() { dismissed = current()?.qid; hideCard(); }

// -- wiring ------------------------------------------------------------------

export function initPlayer() {
  buildBar();
  buildSheet();
  let last;
  on("effects", () => { if (store.player) parts.forEach(p => p.update()); });
  on("player", ({ trackChanged, queueChanged }) => {
    parts.forEach(p => p.update());
    const t = current();
    document.title = t && store.player.state === "playing" ? `${t.title} · ${t.artist}` : "Clanker's Liner Notes";
    if (trackChanged || last !== t?.id) { last = t?.id; markPlaying(); loadLinks(); }
    if (links?.headline && t && store.player.state === "playing") showCard(t);
    if (tab === "queue" && (queueChanged || trackChanged)) drawPanel();
    if (tab === "links" && trackChanged) drawPanel(true);
  });
  on("receiver", () => { if (store.player) parts.filter(p => p.classList?.contains("rxvol")).forEach(p => p.update()); });
  let wait;
  on("enriched", () => { clearTimeout(wait); wait = setTimeout(() => loadLinks(true), 400); });
  const bars = parts.filter(p => p.tick);
  setInterval(() => { if (!document.hidden && store.player?.state === "playing") bars.forEach(b => b.tick()); }, 250);
  addEventListener("keydown", e => {
    if (e.target.closest?.("input, textarea, select, button, a, dialog") || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === " ") { e.preventDefault(); act("player/toggle"); }
    if (e.key === "/") { e.preventDefault(); location.hash = "/search"; }
  });
}
