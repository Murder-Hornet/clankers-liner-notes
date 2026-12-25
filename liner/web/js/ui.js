// Small DOM toolkit: element builder, icons, menus, dialogs, toasts, dragging.

export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "html") el.innerHTML = v; // only ever called with our own icons
    else if (k === "style" && typeof v === "object") {
      for (const [p, x] of Object.entries(v)) el.style.setProperty(p, x);
    } else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list" && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(Infinity).filter(k => k != null && k !== false));
  return el;
}

// Replace an element's content; accepts the same nested, optional children as h().
export const fill = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false));

const P = {
  play: '<path d="M7 4.5v15l12.5-7.5z" fill="currentColor" stroke="none"/>',
  pause: '<path d="M7 5h3.6v14H7zM13.4 5H17v14h-3.6z" fill="currentColor" stroke="none"/>',
  next: '<path d="M5 5v14l10-7z" fill="currentColor" stroke="none"/><path d="M18 5v14"/>',
  prev: '<path d="M19 5v14L9 12z" fill="currentColor" stroke="none"/><path d="M6 5v14"/>',
  shuffle: '<path d="M3 7h3.5c5 0 6 10 11 10H21M3 17h3.5c1.8 0 3-1.3 4-3M13.5 10c1-1.7 2.2-3 4-3H21M18.5 4.5 21 7l-2.5 2.5M18.5 14.5 21 17l-2.5 2.5"/>',
  repeat: '<path d="M4 11V9.5A2.5 2.5 0 0 1 6.5 7H20M17 4l3 3-3 3M20 13v1.5a2.5 2.5 0 0 1-2.5 2.5H4M7 20l-3-3 3-3"/>',
  repeat1: '<path d="M4 11V9.5A2.5 2.5 0 0 1 6.5 7H20M17 4l3 3-3 3M20 13v1.5a2.5 2.5 0 0 1-2.5 2.5H4M7 20l-3-3 3-3M12.5 14v-4l-1.2.7"/>',
  queue: '<path d="M4 6h16M4 11h16M4 16h9M17 14.5v5l4-2.5z"/>',
  links: '<circle cx="6" cy="6.5" r="2.5"/><circle cx="18" cy="9" r="2.5"/><circle cx="9" cy="18" r="2.5"/><path d="m8.4 7 7.1 1.5M6.6 9l1.8 6.6M16.2 10.8l-5.3 5.5"/>',
  speaker: '<rect x="6" y="3" width="12" height="18" rx="2"/><circle cx="12" cy="14" r="3.2"/><path d="M12 7h.01"/>',
  tiles: '<rect x="4" y="4" width="6.5" height="6.5" rx="1"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1"/>',
  list: '<path d="M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01"/>',
  home: '<path d="M4 11 12 4l8 7v8.5h-5.5V14h-5v5.5H4z"/>',
  albums: '<rect x="4" y="4" width="16" height="16" rx="1.5"/><circle cx="12" cy="12" r="4.5"/><path d="M12 12h.01"/>',
  artists: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
  songs: '<path d="M9 18V5.5L19 4v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/>',
  playlist: '<path d="M4 6h12M4 11h12M4 16h7M17 12v8M13 16h8"/>',
  search: '<circle cx="10.5" cy="10.5" r="6"/><path d="m15 15 5 5"/>',
  gear: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  upnext: '<path d="M4 11h16M4 16h16M4 21h10M4 3l5 2.75L4 8.500z"/>',
  more: '<path d="M5.5 12h.01M12 12h.01M18.5 12h.01" stroke-width="2.8"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  down: '<path d="m6 9.5 6 6 6-6"/>',
  back: '<path d="M14.5 6 8.5 12l6 6"/>',
  grip: '<path d="M5 9h14M5 15h14"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  folder: '<path d="M3.5 6.5h6l2 2.5h9v10h-17z"/>',
  volume: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5zM15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11"/>',
  muted: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5zM16 9.5l5 5M21 9.5l-5 5"/>',
  minus: '<path d="M6 12h12"/>',
  plus: '<path d="M6 12h12M12 6v12"/>',
  effects: '<circle cx="12" cy="13" r="6"/><path d="m12 13-2.700-2.700M4.500 19.500l.8-.7M19.500 19.500l-.8-.7M12 3.500v1M3 11.500h1M21 11.500h-1"/>',
  heart: '<path d="M12 19.5S4.500 15 4.500 9.500A3.900 3.900 0 0 1 12 8a3.900 3.900 0 0 1 7.500 1.500C19.500 15 12 19.500 12 19.500z"/>',
  download: '<path d="M12 4v11M7.5 11 12 15.5 16.5 11M5 20h14"/>',
};
export const icon = name => h("span", {
  class: "i", "aria-hidden": "true",
  html: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${P[name]}</svg>`,
});

export const iconBtn = (name, label, onclick, cls = "") =>
  h("button", { type: "button", class: `ib ${cls}`, "aria-label": label, title: label, onclick }, icon(name));

/** What was sent to another computer or phone, if the music plays there. */
export const sentAs = i => i.sent === "opus" || i.sent === "mp3" ? `${i.sent === "mp3" ? "MP3" : "Opus"} ${i.kbps || ""}`.trim() : null;

export const btn = (label, onclick, { ico, cls = "" } = {}) =>
  h("button", { type: "button", class: `btn ${cls}`, onclick }, ico && icon(ico), label);

export const art = (key, size = 320, cls = "", alt = "") => key
  ? h("img", { class: `art ${cls}`, src: `/art/${key}?s=${size}`, alt, loading: "lazy", decoding: "async" })
  : h("span", { class: `art none ${cls}`, "aria-hidden": "true" }, icon("albums"));

export const time = s => {
  s = Math.max(0, Math.floor(s || 0));
  const m = Math.floor(s / 60), hh = Math.floor(m / 60);
  const p = n => String(n).padStart(2, "0");
  return hh ? `${hh}:${p(m % 60)}:${p(s % 60)}` : `${m}:${p(s % 60)}`;
};
export const long = s => {
  const m = Math.round(s / 60), d = Math.floor(m / 1440);
  if (m < 60) return `${m} min`;
  return d ? `${d} d ${Math.floor(m / 60) % 24} hr` : `${Math.floor(m / 60)} hr ${m % 60} min`;
};
export const count = (n, one, many = one + "s") => `${n.toLocaleString()} ${n === 1 ? one : many}`;
export const year = d => (d || "").slice(0, 4);
export const khz = r => `${+(r / 1000).toFixed(1)} kHz`;

export const dsd = rate => `DSD${64 * Math.max(1, Math.round(rate / 2822400))}`;
export function quality(t) {
  if (t.codec === "MP3") return `MP3 ${Math.round((t.bitrate || 0) / 1000)}k`;
  if (t.codec === "DSD") return dsd(t.rate);
  return `${t.codec} ${t.bits ? `${t.bits}/` : ""}${+(t.rate / 1000).toFixed(1)}`;
}

// -- toasts ---------------------------------------------------------------

export function toast(text, { action, onaction, bad, ms = 4000 } = {}) {
  const el = h("div", { class: `toast ${bad ? "bad" : ""}` }, h("span", {}, text),
    action && h("button", { type: "button", onclick: () => { el.remove(); onaction(); } }, action));
  const box = document.getElementById("toasts");
  while (box.children.length > 2) box.firstChild.remove();
  box.append(el);
  setTimeout(() => el.remove(), ms);
  return el;
}

// -- menus ----------------------------------------------------------------

let openMenu = null;
export function closeMenu(refocus) {
  if (!openMenu) return;
  const { el, from } = openMenu;
  openMenu = null;
  el.remove();
  if (refocus && from.isConnected) from.focus();
}
export function menu(from, items) {
  closeMenu();
  const el = h("div", { class: "menu", role: "menu" }, items.filter(Boolean).map(([label, fn, cls]) =>
    h("button", { type: "button", role: "menuitem", class: cls || "", onclick: () => { closeMenu(true); fn(); } }, label)));
  (from.closest("dialog") || document.body).append(el);
  openMenu = { el, from };
  const r = from.getBoundingClientRect(), w = el.offsetWidth, ht = el.offsetHeight;
  el.style.left = `${Math.max(8, Math.min(r.right - w, innerWidth - w - 8))}px`;
  el.style.top = `${r.bottom + ht + 8 > innerHeight ? Math.max(8, r.top - ht - 4) : r.bottom + 4}px`;
  el.firstChild?.focus({ preventScroll: true });
  el.addEventListener("keydown", e => {
    const all = [...el.children], i = all.indexOf(document.activeElement);
    if (e.key === "ArrowDown") all[(i + 1) % all.length].focus();
    else if (e.key === "ArrowUp") all[(i - 1 + all.length) % all.length].focus();
    else if (e.key === "Escape") closeMenu(true);
    else if (e.key === "Tab") return closeMenu(true);
    else return;
    e.preventDefault();
    e.stopPropagation();
  });
}
addEventListener("pointerdown", e => { if (openMenu && !openMenu.el.contains(e.target)) closeMenu(); }, true);
addEventListener("scroll", () => closeMenu(), true);
addEventListener("resize", () => closeMenu());

// -- dialogs --------------------------------------------------------------

export function dialog(title, body, { wide, onclose } = {}) {
  const d = h("dialog", { class: wide ? "wide" : "", "aria-label": title },
    h("header", {}, h("h2", {}, title), iconBtn("close", "Close", () => d.close())),
    h("div", { class: "dbody" }, body));
  d.addEventListener("click", e => { if (e.target === d) d.close(); });
  d.addEventListener("close", () => { d.remove(); onclose?.(); });
  document.body.append(d);
  d.showModal();
  return d;
}

export function askText(title, { label, value = "", action = "Save" }) {
  return new Promise(done => {
    let result = null;
    const input = h("input", { type: "text", value, maxlength: "200", "aria-label": label, placeholder: label });
    const d = dialog(title, h("form", {
      class: "askform", onsubmit: e => { e.preventDefault(); if (input.value.trim()) { result = input.value.trim(); d.close(); } },
    }, input, h("button", { class: "btn main", type: "submit" }, action)), { onclose: () => done(result) });
    input.focus();
    input.select();
  });
}

export function confirm(title, text, action) {
  return new Promise(done => {
    let ok = false;
    const d = dialog(title, h("div", { class: "askform" }, h("p", {}, text),
      h("div", { class: "row end" }, btn("Cancel", () => d.close()),
        btn(action, () => { ok = true; d.close(); }, { cls: "danger" }))), { onclose: () => done(ok) });
  });
}

// -- drag to reorder (mouse, touch and keyboard) ---------------------------

export function sortable(list, onmove) {
  const rows = () => [...list.children].filter(x => x.dataset.sort);
  list.addEventListener("pointerdown", e => {
    const grip = e.target.closest(".grip");
    if (!grip || e.button || list.dataset.busy) return;
    e.preventDefault();
    const row = grip.closest("[data-sort]"), start = rows().indexOf(row);
    row.classList.add("drag");
    document.body.classList.add("dragging");
    list.dataset.busy = "1";
    const scroller = list.closest(".scroll") || document.getElementById("main");
    // Listening on the window and not capturing the pointer: Firefox drops a capture
    // as soon as the row moves to another place in the page.
    const watch = new AbortController(), on = (type, f, capture) => addEventListener(type, f, { signal: watch.signal, capture });
    const end = () => {
      watch.abort();
      row.classList.remove("drag");
      document.body.classList.remove("dragging");
      delete list.dataset.busy;
      // Letting go over a row must not count as clicking it.
      const stop = ev => { ev.stopPropagation(); ev.preventDefault(); };
      addEventListener("click", stop, { capture: true, once: true });
      setTimeout(() => removeEventListener("click", stop, true), 50);
      const to = rows().indexOf(row);
      if (to !== start && list.isConnected) onmove(row.dataset.sort, to, rows().map(r => r.dataset.sort));
    };
    on("pointermove", ev => {
      if (ev.pointerId !== e.pointerId) return;
      if (ev.pointerType === "mouse" && !ev.buttons) return end(); // let go outside the window
      const box = scroller.getBoundingClientRect();
      if (ev.clientY < box.top + 50) scroller.scrollBy(0, -12);
      if (ev.clientY > box.bottom - 50) scroller.scrollBy(0, 12);
      const over = rows().find(r => {
        const b = r.getBoundingClientRect();
        return r !== row && ev.clientY > b.top && ev.clientY < b.bottom;
      });
      if (!over) return;
      const b = over.getBoundingClientRect(), before = ev.clientY < b.top + b.height / 2;
      if ((before ? over.previousElementSibling : over.nextElementSibling) === row) return;
      if (before) over.before(row); else over.after(row);
    });
    on("pointerup", ev => { if (ev.pointerId === e.pointerId) end(); });
    on("pointercancel", ev => { if (ev.pointerId === e.pointerId) end(); });
  });
  list.addEventListener("keydown", e => {
    const grip = e.target.closest(".grip");
    if (!grip || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    e.preventDefault();
    const row = grip.closest("[data-sort]"), all = rows(), to = all.indexOf(row) + (e.key === "ArrowUp" ? -1 : 1);
    if (to < 0 || to >= all.length) return;
    if (e.key === "ArrowUp") all[to].before(row); else all[to].after(row);
    grip.focus();
    onmove(row.dataset.sort, to, rows().map(r => r.dataset.sort));
  });
}
export const grip = () => h("button", {
  type: "button", class: "ib grip", "aria-label": "Reorder: drag, or use the up and down arrow keys", title: "Drag to reorder",
}, icon("grip"));
