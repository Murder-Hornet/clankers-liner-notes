// The page where effects are switched on, ordered and adjusted.
import { api, on, store } from "./api.js";
import { effectsOn, filtersOf, overtones, response } from "./effects.js";
import { askText, btn, confirm, fill, grip, h, iconBtn, menu, sortable, toast } from "./ui.js";

const me = Math.random().toString(36).slice(2);
const KINDS = { bell: "Bell", lowshelf: "Low shelf", highshelf: "High shelf", lowcut: "Low cut", highcut: "High cut", notch: "Notch" };
const svg = (tag, props, ...kids) => {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(props || {})) k.startsWith("on") ? el.addEventListener(k.slice(2), v) : el.setAttribute(k, v);
  el.append(...kids);
  return el;
};
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const copy = x => JSON.parse(JSON.stringify(x));
let spec = null, own = {}, mine = null, page = null, busy = false, again = false;
const open = new Set();

/** Send the settings, at most some ten times a second while a knob is turned. */
async function send() {
  if (busy) { again = true; return; }
  busy = true;
  do {
    again = false;
    store.effects = copy(mine);
    try { await api("effects", { ...mine, by: me }); } catch (e) { toast(e.message, { bad: true }); }
    await new Promise(r => setTimeout(r, 70));
  } while (again);
  busy = false;
}

// -- knobs -------------------------------------------------------------------

export function show(v, unit) {
  if (unit === "Hz") return v >= 1000 ? `${+(v / 1000).toFixed(2)} kHz` : `${+v.toFixed(v < 100 ? 1 : 0)} Hz`;
  const digits = unit === "%" ? 0 : unit === "ms" && v >= 100 ? 0 : Math.abs(v) >= 100 ? 0 : unit === "" ? 2 : 1;
  const n = +v.toFixed(digits);
  return `${unit === "dB" && n > 0 ? "+" : ""}${String(n).replace("-", "−")}${unit === ":1" ? ":1" : unit ? ` ${unit}` : ""}`;
}
export function read(text, unit) {
  const m = String(text).replace(/[−–]/g, "-").replace(",", ".").match(/(-?\d*\.?\d+)\s*(k?)/i);
  return m ? parseFloat(m[1]) * (unit === "Hz" && m[2] ? 1000 : 1) : NaN;
}

/** A knob for any value between two limits. Drag, scroll, use the arrow keys, or type the number. */
function knob(p, value, change) {
  const { min, max, log, unit } = p, both = min < 0 && max > 0;
  const to = v => log ? Math.log(v / min) / Math.log(max / min) : (v - min) / (max - min);
  const from = t => log ? min * (max / min) ** t : min + t * (max - min);
  const point = (t, r) => { const a = (t * 270 - 225) * Math.PI / 180; return `${(32 + r * Math.cos(a)).toFixed(2)} ${(32 + r * Math.sin(a)).toFixed(2)}`; };
  const arc = (a, b) => { const [s, e] = a < b ? [a, b] : [b, a]; return `M${point(s, 27)}A27 27 0 ${(e - s) * 270 > 180 ? 1 : 0} 1 ${point(e, 27)}`; };
  const fillArc = svg("path", { class: "lit" }), mark = svg("path", { class: "mark" });
  const face = svg("svg", { viewBox: "0 0 64 64", "aria-hidden": "true" }, svg("path", { class: "ring", d: arc(0, 1) }), fillArc, svg("circle", { cx: 32, cy: 32, r: 20 }), mark);
  const dial = h("div", { class: "dial", role: "slider", tabindex: "0", "aria-label": p.name, "aria-valuemin": String(min), "aria-valuemax": String(max), title: p.hint || p.name }, face);
  const input = h("input", { type: "text", "aria-label": `${p.name}, value`, inputmode: "decimal", autocomplete: "off", spellcheck: "false" });
  const draw = () => {
    const t = to(value);
    fillArc.setAttribute("d", Math.abs(t - (both ? to(0) : 0)) < 0.002 ? "" : arc(both ? to(0) : 0, t));
    mark.setAttribute("d", `M${point(t, 9)}L${point(t, 17)}`);
    dial.setAttribute("aria-valuenow", String(+value.toFixed(3)));
    dial.setAttribute("aria-valuetext", show(value, unit));
    if (document.activeElement !== input) input.value = show(value, unit);
  };
  const set = v => { v = clamp(v, min, max); if (v !== value) { value = v; draw(); change(v); } };
  const nudge = step => { let v = from(clamp(to(value) + step, 0, 1)); if (both && Math.abs(v) < (max - min) * Math.abs(step) * 0.49) v = 0; set(v); };
  dial.addEventListener("pointerdown", e => {
    if (e.button) return;
    e.preventDefault();
    dial.focus({ preventScroll: true });
    dial.setPointerCapture(e.pointerId);
    let t = to(value), y = e.clientY, x = e.clientX;
    const move = ev => {
      t += (y - ev.clientY + ev.clientX - x) / (ev.shiftKey ? 1600 : 200);
      y = ev.clientY; x = ev.clientX;
      const v = from(clamp(t, 0, 1));
      set(both && !ev.shiftKey && Math.abs(v) < (max - min) * 0.012 ? 0 : v);
    };
    const end = () => { dial.removeEventListener("pointermove", move); dial.classList.remove("on"); t = clamp(t, 0, 1); };
    dial.classList.add("on");
    dial.addEventListener("pointermove", move);
    dial.addEventListener("lostpointercapture", end, { once: true });
  });
  dial.addEventListener("wheel", e => { e.preventDefault(); nudge((e.deltaY < 0 ? 1 : -1) * (e.shiftKey ? 0.002 : 0.015)); }, { passive: false });
  dial.addEventListener("dblclick", () => set(p.default));
  dial.addEventListener("keydown", e => {
    const step = { ArrowUp: 0.01, ArrowRight: 0.01, ArrowDown: -0.01, ArrowLeft: -0.01, PageUp: 0.1, PageDown: -0.1 }[e.key];
    if (step) nudge(e.shiftKey ? step / 10 : step);
    else if (e.key === "Home") set(min);
    else if (e.key === "End") set(max);
    else return;
    e.preventDefault();
    e.stopPropagation();
  });
  input.addEventListener("focus", () => input.select());
  input.addEventListener("change", () => { const v = read(input.value, unit); if (v === v) set(v); input.blur(); draw(); });
  input.addEventListener("blur", () => { input.value = show(value, unit); });
  draw();
  return h("div", { class: "knob" }, h("span", { class: "name", "aria-hidden": "true" }, p.name), dial, input);
}

const choice = (p, value, change) => h("label", { class: "choice" }, h("span", {}, p.name),
  h("select", { onchange: e => change(+e.target.value) }, p.choices.map(c => h("option", { value: String(c), selected: c === value }, c ? show(c, p.unit) : "Off"))));

// -- the curve of an equalizer -------------------------------------------------

const LOW = 20, HIGH = 20000, TOP = 24;

/** Draws the curve. With `edit`, its points can be dragged. */
function plot(id, s, edit) {
  const narrow = innerWidth < 800, W = narrow ? 400 : 720, H = edit ? narrow ? 260 : 280 : narrow ? 130 : 170, span = edit ? TOP : 18;
  const x = f => Math.log(f / LOW) / Math.log(HIGH / LOW) * W, fx = px => LOW * (HIGH / LOW) ** (px / W);
  const y = db => H / 2 - db / span * (H / 2 - 12), dy = py => (H / 2 - py) / (H / 2 - 12) * span;
  const freqs = Array.from({ length: 361 }, (_, i) => fx(i * W / 360));
  const line = svg("path", { class: "curve" }), area = svg("path", { class: "area" }), one = svg("path", { class: "one" }), dots = svg("g");
  const grid = svg("g", { class: "grid", "aria-hidden": "true" });
  for (const f of narrow ? [50, 200, 1000, 5000] : [50, 100, 200, 500, 1000, 2000, 5000, 10000]) grid.append(svg("path", { d: `M${x(f)} 0V${H}` }), svg("text", { x: x(f) + 4, y: H - 5 }, f >= 1000 ? `${f / 1000}k` : `${f}`));
  for (const db of edit ? [-18, -12, -6, 0, 6, 12, 18] : [-12, 0, 12]) grid.append(svg("path", { d: `M0 ${y(db)}H${W}`, class: db ? "" : "zero" }), svg("text", { x: 4, y: y(db) - 4 }, `${db > 0 ? "+" : ""}${String(db).replace("-", "−")}`));
  const el = svg("svg", { class: `plot ${edit ? "edit" : ""}`, viewBox: `0 0 ${W} ${H}`, role: edit ? "group" : "img", "aria-label": edit ? "Equalizer curve. Each point is a band." : "Equalizer curve" }, grid, area, one, line, dots);
  const at = e => { const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(el.getScreenCTM().inverse()); return [clamp(p.x, 0, W), clamp(p.y, 0, H)]; };
  const flat = b => b.kind === "lowcut" || b.kind === "highcut" || b.kind === "notch";
  const path = v => v.map((db, i) => `${i ? "L" : "M"}${(i * W / 360).toFixed(1)} ${y(clamp(db, -60, 60)).toFixed(1)}`).join("");
  const draw = () => {
    const rate = Math.max(44100, store.player?.stream?.output?.rate || 48000), v = response(filtersOf(id, s), freqs, rate), d = path(v);
    line.setAttribute("d", d);
    area.setAttribute("d", `${d}L${W} ${y(0)}L0 ${y(0)}Z`);
    if (!edit) return;
    const b = s.bands[edit.chosen()];
    one.setAttribute("d", b?.on ? path(response([[b.kind, b.freq, b.gain, b.q]], freqs, rate)) : "");
    s.bands.forEach((b, i) => {
      let dot = dots.children[i];
      if (!dot) dots.append(dot = svg("g", { class: "dot", tabindex: "0", role: "button" }, svg("circle", { r: 22, class: "hit" }), svg("circle", { r: 11 }), svg("text", { y: 4.5, "text-anchor": "middle" })));
      dot.dataset.i = i;
      dot.setAttribute("transform", `translate(${x(b.freq).toFixed(1)} ${y(flat(b) ? 0 : b.gain).toFixed(1)})`);
      dot.setAttribute("class", `dot ${b.on ? "" : "off"} ${i === edit.chosen() ? "on" : ""}`);
      dot.setAttribute("aria-label", `Band ${i + 1}, ${KINDS[b.kind]}, ${show(b.freq, "Hz")}${flat(b) ? "" : `, ${show(b.gain, "dB")}`}`);
      dot.lastChild.textContent = i + 1;
    });
    while (dots.children.length > s.bands.length) dots.lastChild.remove();
  };
  if (edit) {
    el.addEventListener("pointerdown", e => {
      const dot = e.target.closest(".dot");
      if (!dot || e.button) return;
      e.preventDefault();
      const i = +dot.dataset.i, b = s.bands[i], [px, py] = at(e), ox = x(b.freq) - px, oy = y(flat(b) ? 0 : b.gain) - py;
      edit.choose(i);
      dot.focus({ preventScroll: true });
      el.setPointerCapture(e.pointerId);
      const move = ev => {
        const [mx, my] = at(ev);
        b.freq = clamp(fx(mx + ox), LOW, HIGH);
        if (!flat(b)) { const g = clamp(dy(my + oy), -TOP, TOP); b.gain = Math.abs(g) < 0.35 ? 0 : g; }
        edit.moved(i);
      };
      el.addEventListener("pointermove", move);
      el.addEventListener("lostpointercapture", () => el.removeEventListener("pointermove", move), { once: true });
    });
    el.addEventListener("wheel", e => {
      const dot = e.target.closest(".dot");
      if (!dot) return;
      e.preventDefault();
      const b = s.bands[+dot.dataset.i];
      b.q = clamp(b.q * (e.deltaY < 0 ? 1.1 : 1 / 1.1), 0.1, 18);
      edit.choose(+dot.dataset.i);
      edit.moved(+dot.dataset.i);
    }, { passive: false });
    el.addEventListener("dblclick", e => { if (!e.target.closest(".dot")) { const [px, py] = at(e); edit.add(fx(px), clamp(dy(py), -TOP, TOP)); } });
    el.addEventListener("focusin", e => { const dot = e.target.closest(".dot"); if (dot) edit.choose(+dot.dataset.i); });
    el.addEventListener("keydown", e => {
      const dot = e.target.closest(".dot");
      if (!dot) return;
      const i = +dot.dataset.i, b = s.bands[i], fine = e.shiftKey ? 0.2 : 1;
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") b.freq = clamp(b.freq * 2 ** ((e.key === "ArrowRight" ? 1 : -1) * fine / 12), LOW, HIGH);
      else if ((e.key === "ArrowUp" || e.key === "ArrowDown") && !flat(b)) b.gain = clamp(b.gain + (e.key === "ArrowUp" ? 0.5 : -0.5) * fine, -TOP, TOP);
      else if (e.key === "Delete" || e.key === "Backspace") return e.preventDefault(), edit.remove(i);
      else return;
      e.preventDefault();
      e.stopPropagation();
      edit.moved(i);
    });
  }
  draw();
  return Object.assign(el, { redraw: draw });
}

function bandEditor(s, changed) {
  let chosen = 0;
  const limits = spec.parametric.bands, row = h("div", { class: "bandrow" }), tools = h("div", { class: "bands" });
  const P = (name, [min, max], usual, unit, log) => ({ name, min, max, default: usual, unit, log });
  const curve = plot("parametric", s, {
    chosen: () => chosen,
    choose(i) { if (i !== chosen) { chosen = i; all(); } },
    moved() { curve.redraw(); detail(); names(); changed(); },
    add(freq, gain) { add(freq, gain); },
    remove(i) { remove(i); },
  });
  const add = (freq = 1000, gain = 0) => {
    if (s.bands.length >= limits.most) return toast(`There is room for ${limits.most} bands.`);
    chosen = s.bands.push({ kind: "bell", freq, gain, q: 1, on: true }) - 1;
    all(); changed();
  };
  const remove = i => { s.bands.splice(i, 1); chosen = clamp(chosen > i ? chosen - 1 : chosen, 0, Math.max(0, s.bands.length - 1)); all(); changed(); };
  const detail = () => {
    const b = s.bands[chosen];
    if (!b) return fill(row, h("p", { class: "dim" }, "No bands. Double-click the curve, or press Add band."));
    const edited = () => { curve.redraw(); names(); changed(); }, flat = ["lowcut", "highcut", "notch"].includes(b.kind);
    fill(row,
      h("div", { class: "stack" },
        h("label", { class: "choice" }, h("span", {}, "Shape"), h("select", { onchange: e => { b.kind = e.target.value; all(); changed(); } },
          Object.entries(KINDS).map(([v, l]) => h("option", { value: v, selected: v === b.kind }, l)))),
        h("div", { class: "row" }, btn(b.on ? "Mute band" : "Unmute band", () => { b.on = !b.on; all(); changed(); }), iconBtn("close", `Remove band ${chosen + 1}`, () => remove(chosen)))),
      knob(P("Frequency", limits.freq, 1000, "Hz", true), b.freq, v => { b.freq = v; edited(); }),
      !flat && knob(P("Gain", limits.gain, 0, "dB"), b.gain, v => { b.gain = v; edited(); }),
      !b.kind.endsWith("shelf") && knob(P("Width (Q)", limits.q, 1, "", true), b.q, v => { b.q = v; edited(); }),
      knob(spec.parametric.params.output, s.output, v => { s.output = v; changed(); }));
  };
  const tag = (b, i) => `${i + 1}. ${show(b.freq, "Hz")}`;
  const names = () => s.bands.forEach((b, i) => { tools.children[i].textContent = tag(b, i); });
  const all = () => {
    fill(tools, s.bands.map((b, i) => h("button", { type: "button", class: `chip ${b.on ? "" : "off"}`, "aria-pressed": String(i === chosen), onclick: () => { chosen = i; all(); } }, tag(b, i))),
      s.bands.length < limits.most && btn("Add band", () => add(), { ico: "plus" }));
    curve.redraw();
    detail();
  };
  all();
  return [curve, tools, row, h("p", { class: "dim hint" }, "Drag a point to move it. Scroll over it to make it wider or narrower. Double-click the curve to add a band.")];
}

// -- the page ----------------------------------------------------------------

const same = (a, b) => {
  if (typeof a === "number") return Math.abs(a - b) < 1e-6 * Math.max(1, Math.abs(a));
  if (a && typeof a === "object") return !!b && Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(k => same(a[k], b[k]));
  return a === b;
};

function card(e) {
  const about = spec[e.id], body = h("div", { class: "fxbody" }), presets = h("select", { "aria-label": `${about.name} preset` });
  const named = () => ({ ...about.presets, ...own[e.id] });
  const which = () => Object.entries(named()).findLast(([, s]) => same(s, e.set))?.[0];
  const label = () => {
    const now = which() || "", mineToo = Object.keys(own[e.id] || {});
    fill(presets, !now && h("option", { value: "", selected: true }, "Custom"),
      Object.entries(about.groups || { "": Object.keys(about.presets) }).map(([group, names]) => {
        const all = names.map(n => h("option", { value: n, selected: n === now }, n));
        return group ? h("optgroup", { label: group }, all) : all;
      }),
      mineToo.length > 0 && h("optgroup", { label: "Yours" }, mineToo.map(n => h("option", { value: n, selected: n === now }, n))));
  };
  let curve = null, current;
  const told = e.id === "tube" && h("p", { class: "dim hint", "aria-live": "off" });
  const tell = () => {
    if (!told) return;
    const [second, third] = overtones(e.set), pc = v => v < 0.005 ? "almost no" : `${v >= 10 ? v.toFixed(0) : v >= 1 ? v.toFixed(1) : v.toFixed(2)}%`;
    told.textContent = `At a typical level this adds ${pc(second)} second harmonic (warm, even) and ${pc(third)} third (firmer, odd). ${
      Math.max(second, third) > 3.5 ? "That is guitar amp territory." : "That is in the range of hi-fi tube equipment."}`;
  };
  const changed = () => {
    if (!e.on) { e.on = true; light.checked = true; summary(); }
    curve?.redraw();
    tell();
    if (which() !== current) { current = which(); label(); }
    send();
  };
  const draw = () => {
    curve = null;
    current = which();
    label();
    const p = about.params, turn = k => p[k].choices ? choice(p[k], e.set[k], v => { e.set[k] = v; changed(); }) : knob(p[k], e.set[k], v => { e.set[k] = v; changed(); });
    if (e.id === "parametric") return fill(body, bandEditor(e.set, changed));
    const knobs = Object.keys(p).filter(k => !p[k].choices), choices = Object.keys(p).filter(k => p[k].choices);
    if (e.id === "console") curve = plot("console", e.set);
    fill(body, curve, h("div", { class: "knobs" }, knobs.map(turn)), choices.length > 0 && h("div", { class: "choices" }, choices.map(turn)), told);
    tell();
  };
  presets.addEventListener("change", () => {
    const s = named()[presets.value];
    if (s) { e.set = copy(s); draw(); changed(); }
  });
  const more = ev => menu(ev.currentTarget, [
    ["Save as a preset…", async () => {
      const name = await askText("Save as a preset", { label: "Name" });
      if (!name) return;
      try { own = await api("effects/preset", { id: e.id, name, set: e.set }); current = which(); label(); toast("Preset saved"); } catch (err) { toast(err.message, { bad: true }); }
    }],
    own[e.id]?.[which()] && [`Delete “${which()}”`, async () => {
      const name = which();
      if (await confirm("Delete this preset?", `“${name}” is removed for everyone. The sound stays as it is.`, "Delete")) {
        try { own = await api("effects/preset", { id: e.id, name, set: null }); current = which(); label(); } catch (err) { toast(err.message, { bad: true }); }
      }
    }, "danger"],
    ["Reset", () => { e.set = copy(e.id === "parametric" || e.id === "console" ? about.presets.Flat : e.id === "tube" ? about.presets["300B single-ended"] : Object.fromEntries(Object.entries(about.params).map(([k, p]) => [k, p.default]))); draw(); changed(); }],
  ]);
  const unfold = show => { show ? open.add(e.id) : open.delete(e.id); title.setAttribute("aria-expanded", String(show)); body.hidden = settings.hidden = !show; if (show && !body.firstChild) draw(); };
  const light = h("input", { type: "checkbox", role: "switch", "aria-label": about.name, checked: e.on, onchange: () => { e.on = light.checked; if (e.on) unfold(true); summary(); send(); } });
  const title = h("button", { type: "button", class: "fxtitle", onclick: () => unfold(body.hidden) }, h("b", {}, about.name), h("small", {}, about.about));
  const settings = h("div", { class: "fxpreset" }, h("label", { class: "choice" }, h("span", {}, "Preset"), presets), iconBtn("more", "More", more));
  const summary = () => { el.classList.toggle("on", e.on); overview(); };
  const el = h("li", { class: `fx ${e.on ? "on" : ""}`, "data-sort": e.id }, h("div", { class: "fxhead" }, grip(), title, h("label", { class: "toggle" }, light)), settings, body);
  unfold(open.has(e.id));
  return el;
}

function overview() {
  if (!page) return;
  const names = mine.chain.filter(e => e.on).map(e => spec[e.id].name), o = store.player?.output;
  const why = !o ? "Choose an output first." : o.effects ? null
    : o.speaker ? `${o.speaker_name} cannot run effects. Update the desktop app there, or reload the page if it is a browser.`
      : "Effects are not available on this server. Install a C compiler there and run packaging/install-server.sh again.";
  page.master.checked = mine.on;
  page.root.classList.toggle("bypassed", !mine.on);
  fill(page.path, why ? h("span", { class: "bad" }, why) : !mine.on ? "Off. The sound is left exactly as it is." : names.length ? ["Song", ...names, "Output"].flatMap((n, i) => i ? [h("i", { "aria-label": "then" }, "→"), h("span", {}, n)] : h("span", {}, n))
    : "On, but no effect is switched on yet, so the sound is left exactly as it is.");
}

function build() {
  mine.chain.forEach(e => { if (e.on && !page.seen) open.add(e.id); });
  page.seen = true;
  fill(page.list, mine.chain.map(card));
  overview();
}

export async function effectsPage() {
  const d = await api("effects");
  spec = d.effects;
  own = d.own;
  store.effects = d.now;
  mine = copy(d.now);
  const master = h("input", { type: "checkbox", role: "switch", checked: mine.on, onchange: () => { mine.on = master.checked; overview(); send(); } });
  const path = h("p", { class: "fxpath", "aria-live": "polite" }), list = h("ul", { class: "rack" });
  const root = h("div", { class: "effects" }, h("label", { class: "toggle" }, h("span", {}, h("b", {}, "Use effects"),
    h("small", {}, "They change the sound on purpose. With this off, playback is bit-perfect again wherever your output allows it.")), master), path, list);
  page = { root, master, path, list };
  sortable(list, (_, __, ids) => { mine.chain.sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id)); overview(); send(); });
  build();
  return [h("header", { class: "top" }, h("h1", {}, "Effects")), root];
}

on("effects", by => { if (page && by !== me && !busy) { mine = copy(store.effects); build(); } });
on("player", () => { if (page && mine) overview(); });
export const effectNames = () => effectsOn() ? store.effects.chain.filter(e => e.on).map(e => ({ expander: "Expander", compressor: "Compressor", console: "Console EQ", parametric: "Parametric EQ", tube: "Tube" })[e.id]) : [];
