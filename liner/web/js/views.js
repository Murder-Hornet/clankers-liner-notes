// Every page in the main column.
import { versions } from "./serverupdate.js";
import { act, api, current, on, store, setReceiver } from "./api.js";
import { startUpdate, update, updateLabel } from "./update.js";
import { changeSupport, supportButton } from "./support.js";
import { inApp, label, oldApp, playHere, ref } from "./here.js";
import {
  art, askText, btn, confirm, count, dialog, fill, grip, h, icon, iconBtn, khz, long, menu, quality, sortable, time, toast, year,
} from "./ui.js";

const go = path => { location.hash = path; };
const link = (path, text, cls = "") => h("a", { href: `#${path}`, class: cls }, text);
export const artistLink = t => t.artist_id ? link(`/artist/${t.artist_id}`, t.artist, "quiet") : t.artist;

// -- shared pieces ---------------------------------------------------------

export async function addToPlaylist(body, what) {
  const lists = await api("playlists").catch(() => []);
  const add = async p => {
    d.close();
    if (await act(`playlists/${p.id}/add`, body)) toast(`Added ${what} to ${p.name}`);
  };
  const d = dialog("Add to playlist", h("div", { class: "picks" },
    h("button", {
      type: "button", class: "pick", onclick: async () => {
        d.close();
        const name = await askText("New playlist", { label: "Playlist name", action: "Create" });
        if (name && await act("playlists", { name, ...body })) toast(`Created ${name}`);
      },
    }, icon("playlist"), h("b", {}, "New playlist")),
    lists.map(p => h("button", { type: "button", class: "pick", onclick: () => add(p) },
      art(p.covers[0], 160), h("span", {}, h("b", {}, p.name), h("small", {}, count(p.tracks, "song")))))));
}

const queueIt = async (body, next, what) => {
  if (await act("queue/add", { ...body, next })) toast(next ? `${what} plays next` : `Added ${what} to the queue`);
};
/** Choosing a song does what this device is set to: play it, or put it in the queue. */
const choose = (t, play) => pref.click === "play" ? play() : t.missing || queueIt({ tracks: [t.id] }, pref.click === "next", `“${t.title}”`);
/** The end of a song's row: Play next at hand, everything else in the menu. */
const rowEnd = (t, play, extra) => [
  iconBtn("upnext", `Play ${t.title} next`, () => queueIt({ tracks: [t.id] }, true, `“${t.title}”`), "nextup"),
  iconBtn("more", `More for ${t.title}`, e => itemMenu(e.currentTarget, { tracks: [t.id] }, `“${t.title}”`, [pref.click !== "play" && !t.missing && ["Play now", play], ...extra]))];
export const itemMenu = (from, body, what, extra = []) => menu(from, [
  ["Play next", () => queueIt(body, true, what)],
  ["Add to queue", () => queueIt(body, false, what)],
  ["Add to playlist…", () => addToPlaylist(body, what)],
  ...extra,
]);

export function albumCard(a, { sub, line } = {}) {
  return h("article", { class: a.versions > 1 ? "card stacked" : "card" },
    h("a", { href: `#/album/${a.id}`, class: "cover", "aria-label": `${a.title} by ${a.artist}` }, art(a.cover, 320), a.versions > 1 && h("span", { class: "copies" }, count(a.versions, "version"))),
    h("button", {
      type: "button", class: "playbtn", "aria-label": `Play ${a.title}`, onclick: () => act("play", { album: a.id }),
    }, icon("play")),
    link(`/album/${a.id}`, a.title, "t"),
    h("div", { class: "s" }, sub ?? [link(`/artist/${a.artist_id}`, a.artist, "quiet"), a.date && ` · ${year(a.date)}`, a.codecs === "DSD" && ` · ${albumQuality(a)}`]), line?.(a) && h("div", { class: "s did", title: line(a) }, line(a)));
}
export const grid = (items, opts) => h("div", { class: "grid" }, items.map(a => albumCard(a, opts)));
const shelf = (title, items, opts) => items.length > 0 && h("section", {},
  h("h2", {}, title), h("div", { class: "grid shelf" }, items.map(a => albumCard(a, opts))));

// -- tiles or a list -------------------------------------------------------

const asList = page => localStorage.getItem(`view-${page}`) === "list"; // remembered on this device
function viewSwitch(page, redraw) {
  const buttons = [["tiles", "Tiles", false], ["list", "List", true]].map(([ico, label, list]) =>
    h("button", {
      type: "button", class: "ib", title: label, "aria-label": label, "aria-pressed": String(asList(page) === list),
      onclick: () => {
        if (asList(page) === list) return;
        localStorage.setItem(`view-${page}`, list ? "list" : "tiles");
        buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(!!i === list)));
        redraw();
      },
    }, icon(ico)));
  return h("div", { class: "switch", role: "group", "aria-label": "View" }, buttons);
}

const albumQuality = a => {
  const codecs = (a.codecs || "").split(",");
  if (codecs.length > 1) return "Mixed";
  return codecs[0] === "MP3" ? "MP3" : quality({ codec: codecs[0], bits: a.bits, rate: a.rate });
};

// Columns: sort key, heading, class, cell, whether the first click sorts downwards.
const ALBUM_COLUMNS = [
  ["title", "Album", "name", a => [link(`/album/${a.id}`, a.title, "t"), a.versions > 1 && h("span", { class: "copies" }, count(a.versions, "version")), h("span", { class: "under" }, link(`/artist/${a.artist_id}`, a.artist, "quiet"))]],
  ["artist", "Artist", "who", a => link(`/artist/${a.artist_id}`, a.artist, "quiet")],
  ["year", "Year", "year", a => year(a.date), true],
  ["duration", "Length", "len", a => time(a.duration), true],
  ["tracks", "Songs", "num", a => a.tracks, true],
  ["genre", "Genre", "genre", a => a.genre],
  ["quality", "Quality", "qual", albumQuality, true],
];
// One cover per album, all rows on the same scale, so the strips also compare like a bar chart.
const stack = a => h("span", { class: "strip" }, h("span", { class: "sr" }, count(a.albums, "album")),
  a.records.map(r => h("a", { href: `#/album/${r.id}`, title: r.title, "aria-label": r.title, tabindex: "-1" }, art(r.cover, 160))));
const ARTIST_COLUMNS = [
  ["name", "Artist", "name", a => link(`/artist/${a.id}`, a.name, "t")],
  ["albums", "Albums", "stack", stack, true],
  ["tracks", "Songs", "num wide", a => a.tracks, true],
  ["duration", "Length", "len total", a => time(a.duration), true],
  ["genre", "Genre", "genre", a => a.genres],
];

// A sortable table. `sort` is [key, "asc" | "desc"] or null for the order given.
function table(columns, items, sort, onsort, row) {
  const heading = ([key, label, , , down]) => {
    const on = sort?.[0] === key;
    return h("button", {
      type: "button", class: on ? `on ${sort[1]}` : "",
      onclick: () => onsort(key, on ? (sort[1] === "asc" ? "desc" : "asc") : down ? "desc" : "asc"),
    }, label);
  };
  const grips = new Map(columns.map(c => [c[0], h("span", {
    class: "colgrip", role: "separator", tabindex: "0", "aria-orientation": "vertical", "aria-label": `Resize ${c[1]}`,
    title: "Drag to resize, double-click to reset", "data-col": c[0],
  })]));
  const by = columns.find(c => c[2] === "who"); // phones show the artist under the album, so its heading moves there too
  const body = h("tbody", {}, items.map(row));
  const el = h("div", { class: "list" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { class: "pic" }, h("span", { class: "sr" }, "Cover")),
      columns.map(c => h("th", { class: c[2], scope: "col", "aria-sort": sort?.[0] === c[0] ? (sort[1] === "asc" ? "ascending" : "descending") : null },
        heading(c), c[2] === "name" && by && h("span", { class: "under" }, heading(by)), grips.get(c[0]))),
      h("th", { class: "act" }, h("span", { class: "sr" }, "More")))), body));
  el.add = more => body.append(...more.map(row));
  el.classList.add("sized");
  resizable(el, columns, grips);
  return el;
}

// Short columns get just the room they need; names share the rest and wrap when even that is not enough.
// Dragged widths are kept per page, on this device.
const SHORT = { year: 54, len: 88, "len song": 78, "len total": 96, num: 68, "num wide": 78, qual: 112 };
const SHARE = { name: 340, who: 210, alb: 260, stack: 460, genre: 110 };
const widthsKey = () => `widths-${location.hash.slice(2).split(/[/?]/)[0] || "home"}`;
function resizable(el, columns, grips) {
  const heads = columns.map(c => ({ key: c[0], short: c[2] in SHORT, usual: SHORT[c[2]] || SHARE[c[2]], th: grips.get(c[0]).parentElement }));
  const saved = () => { try { return JSON.parse(localStorage.getItem(widthsKey())) || {}; } catch { return {}; } };
  const seen = () => heads.filter(x => x.th.offsetWidth);
  const page = widthsKey();
  const show = widths => {
    const now = seen(), room = el.clientWidth - [...el.querySelectorAll("th:is(.pic, .act)")].reduce((n, th) => n + th.offsetWidth, 0), want = x => widths[x.key] || x.usual;
    const total = short => now.reduce((s, x) => s + (x.short === short ? want(x) : 0), 0);
    const tight = Math.min(1, room * .7 / total(true)), rest = (room - total(true) * tight) / total(false);
    now.forEach(x => x.th.style.setProperty("--w", `${(want(x) * (x.short ? tight : rest)).toFixed(1)}px`));
    const last = now.at(-1);
    heads.forEach(x => { grips.get(x.key).hidden = x === last; });
  };
  el.fit = () => { if (el.clientWidth && widthsKey() === page) show(saved()); };
  new ResizeObserver(el.fit).observe(el);
  const others = () => document.querySelectorAll(".list").forEach(x => x.fit?.());
  // Moving an edge takes from the column on its other side, so the table never outgrows the page.
  const begin = key => {
    const now = seen(), i = now.findIndex(x => x.key === key), next = now[i + 1];
    if (!next) return null;
    const px = Object.fromEntries(now.map(x => [x.key, x.th.getBoundingClientRect().width])), a = px[key], b = px[next.key];
    return by => {
      const d = Math.min(Math.max(by, Math.min(0, 40 - a)), Math.max(0, b - 40));
      px[key] = a + d;
      px[next.key] = b - d;
      show(px);
      return () => {
        const old = saved(), names = now.filter(x => !x.short);
        const was = names.reduce((s, x) => s + (old[x.key] || x.usual), 0), is = names.reduce((s, x) => s + px[x.key], 0);
        now.forEach(x => { old[x.key] = Math.round(px[x.key] * (x.short ? 1 : was / is) * 10) / 10; });
        localStorage.setItem(page, JSON.stringify(old));
        others();
      };
    };
  };
  for (const [key, grip] of grips) {
    grip.addEventListener("click", e => e.stopPropagation());
    grip.addEventListener("dblclick", () => { localStorage.removeItem(page); others(); });
    grip.addEventListener("keydown", e => {
      const step = { ArrowLeft: -16, ArrowRight: 16 }[e.key];
      if (!step) return;
      e.preventDefault();
      begin(key)?.(step)();
    });
    grip.addEventListener("pointerdown", e => {
      const move = e.button === 0 && begin(key), from = e.clientX;
      if (!move) return;
      e.preventDefault();
      grip.setPointerCapture(e.pointerId);
      let done = null;
      grip.classList.add("on");
      grip.onpointermove = m => { done = move(m.clientX - from); };
      grip.onpointerup = grip.onpointercancel = () => {
        grip.classList.remove("on");
        grip.onpointermove = grip.onpointerup = grip.onpointercancel = null;
        done?.();
      };
    });
  }
}
const tableRow = (columns, { path, pic, name, body, extra }) => a => h("tr", {
  onclick: e => { if (!e.target.closest("a, button")) go(path(a)); },
}, h("td", { class: "pic" }, pic(a), h("button", { type: "button", class: "ib playnow", "aria-label": `Play ${name(a)}`, title: "Play", onclick: () => act("play", { ...body(a), shuffle: false }) }, icon("play"))),
  columns.map(c => h("td", { class: c[2] }, c[3](a))),
  h("td", { class: "act" }, iconBtn("more", `More for ${name(a)}`, e => itemMenu(e.currentTarget, body(a), name(a), [
    ["Play now", () => act("play", { ...body(a), shuffle: false })], ...(extra?.(a) || [])]))));

const albumRow = tableRow(ALBUM_COLUMNS, {
  path: a => `/album/${a.id}`, pic: a => art(a.cover, 160), name: a => a.title, body: a => ({ album: a.id }),
  extra: a => [["Go to artist", () => go(`/artist/${a.artist_id}`)]],
});
const artistRow = tableRow(ARTIST_COLUMNS, {
  path: a => `/artist/${a.id}`, pic: a => art(a.image, 160, "round"), name: a => a.name, body: a => ({ artist: a.id }),
});

// Sorts what is already loaded, by the same rules the server uses: blanks last, then by name.
const words = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const VALUE = {
  title: a => a.title_sort, artist: a => a.artist_sort, name: a => a.sort, year: a => a.date, added: a => a.added_at,
  quality: a => (a.rate || 0) * 100 + (a.bits || 0), genre: a => a.genre ?? a.genres,
};
function sorted(items, [key, dir]) {
  const value = VALUE[key] || (a => a[key]), sign = dir === "desc" ? -1 : 1;
  const compare = (x, y) => typeof x === "number" && typeof y === "number" ? x - y : words.compare(x, y);
  const blank = x => x == null || x === "";
  return [...items].sort((a, b) => {
    const x = value(a), y = value(b);
    if (blank(x) || blank(y)) return blank(x) - blank(y);
    return sign * compare(x, y) || (key === "artist" ? compare(a.date || "9999", b.date || "9999") : 0)
      || compare(a.title_sort ?? a.sort, b.title_sort ?? b.sort);
  });
}
// A table that re-sorts itself in place. A third click on a heading brings back the original order, if it had one.
function sortableTable(columns, items, row, sort = null) {
  const usual = sort, box = h("div");
  const draw = focus => {
    fill(box, table(columns, sort ? sorted(items, sort) : items, sort, (key, dir) => {
      const first = columns.find(c => c[0] === key)[4] ? "desc" : "asc";
      sort = !usual && sort?.[0] === key && dir === first ? null : [key, dir];
      draw(key);
    }, row));
    if (focus) [...box.querySelectorAll("th button")].find(b => b.offsetWidth && b.textContent === columns.find(c => c[0] === focus)[1])?.focus({ preventScroll: true });
  };
  draw();
  return box;
}

// Track rows. `play(i)` starts the list at row i.
export function trackList(tracks, { play, number, cover, album = true, artist = true, extra, sort, more } = {}) {
  const list = h("div", { class: `tracks ${cover ? "covers" : ""}` });
  const row = (t, i) => {
    const el = h("div", {
      class: `track ${t.missing ? "missing" : ""}`, "data-id": t.id, "data-sort": sort ? t.item_id : null,
      onclick: e => { if (!e.target.closest("a, button.ib")) choose(t, () => play(i)); },
    },
    sort && grip(),
    cover ? art(t.cover, 160) : h("span", { class: "n" }, number ? t.track ?? "" : i + 1),
    h("div", { class: "main" },
      h("button", { type: "button", class: "t", disabled: !!t.missing }, t.title),
      h("div", { class: "s" }, t.missing ? "File missing · " : null, artist && artistLink(t))),
    album && h("div", { class: "al" }, t.album_id && link(`/album/${t.album_id}`, t.album, "quiet")),
    h("span", { class: "q" }, quality(t)), h("span", { class: "d" }, time(t.duration)),
    h("span", { class: "end" }, rowEnd(t, () => play(i), [
      t.album_id && album && ["Go to album", () => go(`/album/${t.album_id}`)],
      t.artist_id && ["Go to artist", () => go(`/artist/${t.artist_id}`)],
      ...(extra ? extra(t, i) : []),
    ])));
    return el;
  };
  list.append(...tracks.map(row));
  list.addRows = (rows, from) => list.append(...rows.map((t, i) => row(t, from + i)));
  if (more) list.more = more;
  markPlaying(list);
  return list;
}
export function markPlaying(root = document) {
  const id = String(current()?.id ?? "");
  root.querySelectorAll(".track, .song").forEach(r => r.classList.toggle("on", r.dataset.id === id));
}

const playFrom = tracks => i => {
  // Start at the tapped song; keep the queue a sensible size on huge lists.
  const from = Math.max(0, i - 100), part = tracks.slice(from, from + 600).filter(t => !t.missing);
  const start = part.findIndex(t => t === tracks[i]);
  if (start >= 0) act("play", { tracks: part.map(t => t.id), start, shuffle: false });
};

const actions = (body, what, extra) => h("div", { class: "row actions" },
  btn("Play", () => act("play", { ...body, shuffle: false }), { ico: "play", cls: "main" }),
  btn("Shuffle", () => act("play", { ...body, shuffle: true }), { ico: "shuffle" }),
  iconBtn("upnext", "Play next", () => queueIt(body, true, what)), iconBtn("queue", "Add to queue", () => queueIt(body, false, what)),
  iconBtn("more", "More", e => itemMenu(e.currentTarget, body, what, extra)));

function prose(text, url, label = "Wikipedia") {
  if (!text) return null;
  const paras = text.split(/\n+/).filter(Boolean);
  const box = h("div", { class: "prose clamp" }, paras.map(p => h("p", {}, p)));
  const more = h("button", {
    type: "button", class: "textbtn", onclick: () => { more.textContent = box.classList.toggle("clamp") ? "Read more" : "Show less"; },
  }, "Read more");
  return h("div", {}, box, h("div", { class: "row small" }, text.length > 420 && more,
    h("a", { href: url, target: "_blank", rel: "noreferrer" }, `From ${label}`), h("span", { class: "dim" }, "CC BY-SA 4.0")));
}

function pager(el, load, size) {
  let offset = size, busy = false;
  const mark = h("div", { class: "mark" });
  const io = new IntersectionObserver(async ([e]) => {
    if (!e.isIntersecting || busy) return;
    busy = true;
    const rows = await load(offset).catch(() => null);
    busy = false;
    if (!rows) return;
    offset += rows.length;
    if (rows.length < size) { io.disconnect(); mark.remove(); } else { io.unobserve(mark); io.observe(mark); }
  }, { rootMargin: "800px" });
  io.observe(mark);
  return [el, mark];
}

const chips = (options, value, onpick) => h("div", { class: "chips", role: "group" }, options.map(([v, label]) =>
  h("button", { type: "button", class: "chip", "aria-pressed": String(v === value), onclick: () => onpick(v) }, label)));

// -- pages -----------------------------------------------------------------

export async function home() {
  const d = await api("home");
  if (!d.counts.tracks) return welcome();
  const box = h("div");
  const draw = () => fill(box, [["Played recently", d.recent], ["Added recently", d.added], ["From the shelves", d.random]].map(([title, items]) =>
    !asList("home") ? shelf(title, items)
      : items.length > 0 && h("section", {}, h("h2", {}, title), sortableTable(ALBUM_COLUMNS, items, albumRow))));
  draw();
  return [
    h("header", { class: "top" }, h("h1", {}, "Home"), h("div", { class: "row" },
      btn(h("span", {}, "Shuffle", h("span", { class: "long" }, " everything")), () => act("play", { library: true, shuffle: true }), { ico: "shuffle" }), viewSwitch("home", draw))),
    box,
  ];
}

function welcome() {
  const busy = store.scan?.running;
  return h("div", { class: "welcome" }, h("h1", {}, busy ? "Reading your music" : "Where is your music?"),
    h("p", {}, busy ? "Albums appear here as soon as they are indexed."
      : "Choose the folder on this server that holds your FLAC, WAV, AIFF or MP3 files. Clanker's Liner Notes only reads them; it never changes them."),
    !busy && btn("Choose folder", () => pickFolder(), { cls: "main", ico: "folder" }));
}

export async function albums(_, query) {
  const [f, genres] = await Promise.all([api("tracks/facets"), api("genres")]), SIZE = 120, box = h("div");
  const ui = filtering({
    page: "albums", query, columns: ALBUM_COLUMNS, usualSort: "artist", facets: f, genres: genres.map(x => x.name).sort((a, b) => a.localeCompare(b)),
    lengths: ALBUM_LENGTHS, hint: "Album or artist", find: "Find albums", onchange: load,
  });
  let seq = 0;
  async function load(focus) {
    const mine = ++seq, params = new URLSearchParams({ sort: "artist", ...ui.wanted() }), list = asList("albums");
    let rows, total;
    try {
      [rows, total] = await Promise.all([api(`albums?${params}&limit=${SIZE}`), api(`albums/total?${params}`)]);
    } catch (e) {
      if (mine === seq) fill(box, h("p", { class: "empty" }, e.message));
      return;
    }
    if (mine !== seq) return;
    ui.bar.classList.toggle("tiles", !list);
    ui.found(`${count(total.albums, "album")}${total.albums ? `, ${long(total.seconds)}` : ""}`);
    const g = list ? table(ALBUM_COLUMNS, rows, ui.sort(), (key, dir) => ui.set({ sort: key, dir }, key), albumRow) : grid(rows);
    fill(box, !rows.length ? h("p", { class: "empty" }, ui.active() ? "No albums match these filters." : "No albums here yet.")
      : rows.length < SIZE ? g : pager(g, async o => {
        const next = await api(`albums?${params}&limit=${SIZE}&offset=${o}`);
        if (list) g.add(next); else g.append(...next.map(a => albumCard(a)));
        return next;
      }, SIZE));
    refocus(box, ALBUM_COLUMNS, focus);
  }
  await load();
  return [h("header", { class: "top" }, h("h1", {}, "Albums"), h("div", { class: "row" }, viewSwitch("albums", () => load()))), ui.bar, ui.line, box];
}

/** The copies of an album in the library: pick one to see and play it. */
function versionPicker(a) {
  if (!a.versions.length) return null;
  const pick = v => {
    if (v.id === a.id) return;
    history.replaceState(history.state, "", `#/album/${v.id}`); // so Back still leads to where you came from
    dispatchEvent(new Event("swappage"));
  };
  return h("section", { class: "versions" }, h("h2", {}, `${a.versions.length} versions`),
    h("div", { role: "radiogroup", "aria-label": "Version of this album" }, a.versions.map(v => h("button", {
      type: "button", role: "radio", class: "version", "aria-checked": String(v.id === a.id), onclick: () => pick(v),
    }, art(v.cover, 160), h("span", {},
      h("b", {}, `${albumQuality(v)}${v.channels > 2 ? " surround" : ""}`, v.id === v.stack && h("small", { class: "main" }, "Shown first")),
      h("small", {}, [year(v.released), count(v.tracks, "song"), long(v.duration)].filter(Boolean).join(" · ")),
      h("small", { class: "dim folder" }, v.dir))))));
}
const versionMenu = a => [
  a.versions.length > 0 && a.stack !== a.id && ["Show this version first", async () => { if (await act(`albums/${a.id}/prefer`)) toast("This version now stands for the album"); }],
  a.versions.length > 0 && ["Show as a separate album", async () => { if (await act(`albums/${a.id}/apart`, { on: true })) toast("Now an album of its own"); }],
  a.apart && ["Stack with other versions", async () => { if (await act(`albums/${a.id}/apart`, { on: false })) toast("Stacked with its other versions, if there are any"); }]];

export async function album({ id }) {
  const a = await api(`albums/${id}`);
  const discs = new Set(a.tracks.map(t => t.disc || 1));
  const total = a.tracks.reduce((s, t) => s + (t.duration || 0), 0);
  const kinds = [...new Set(a.tracks.map(quality))];
  const play = playFrom(a.tracks), lists = [];
  let at = 0;
  for (const disc of discs) {
    const part = a.tracks.filter(t => (t.disc || 1) === disc), base = at;
    at += part.length;
    lists.push(discs.size > 1 && h("h3", { class: "disc" }, `Disc ${disc}`),
      trackList(part, { number: true, album: false, artist: a.artist === "Various Artists" || part.some(t => t.artist !== a.artist), play: i => play(base + i) }));
  }
  return [
    h("header", { class: "hero", style: { "--tint": a.color || "transparent" } }, art(a.cover, 640, "big", `Cover of ${a.title}`),
      h("div", {}, h("h1", {}, a.title), h("p", { class: "by" }, artistLink(a)),
        h("p", { class: "meta" }, [year(a.released), a.kind, a.genre, a.label].filter(Boolean).join(" · ")),
        h("p", { class: "meta" }, `${count(a.tracks.length, "song")}, ${long(total)} · ${kinds.length < 3 ? kinds.join(", ") : "Mixed formats"}`),
        a.enrich_state === "nomatch" && h("p", { class: "row nomatch" }, h("span", { class: "dim" }, "Not found online."), h("button", { type: "button", class: "textbtn", onclick: () => identify(a) }, "Identify album")),
        actions({ album: a.id }, a.title, [
          ...versionMenu(a),
          ["Identify album…", () => identify(a)],
          ["Look up online again", async () => { if (await act("refresh", { kind: "album", id: a.id })) toast("Looking it up"); }]]), a.artist !== "Various Artists" && supportButton(a.artist_id))),
    versionPicker(a),
    lists,
    a.about && h("section", {}, h("h2", {}, "About this album"), prose(a.about, a.about_url)),
    whoMadeIt(a),
    a.story.length > 0 && h("section", {}, h("h2", {}, "The story behind it"), a.story.map(s =>
      h("details", { class: "story" }, h("summary", {}, s.title), h("div", { class: "prose" }, s.text.split("\n").map(p => h("p", {}, p))))),
      h("p", { class: "row small" }, h("a", { href: a.about_url, target: "_blank", rel: "noreferrer" }, "From Wikipedia"), h("span", { class: "dim" }, "CC BY-SA 4.0"))),
    relatedTo("album", a.id),
    shelf(`More by ${a.artist}`, a.more, { sub: undefined }),
  ];
}

// -- people, studios and connections -----------------------------------------

const GROUPS = [["studio", "Studios"], ["producer", "Produced by"], ["engineer", "Engineering"], ["performer", "Musicians"],
  ["arranger", "Arrangements"], ["art", "Artwork and more"]];
const makerPath = (kind, id) => `/${kind === "studio" ? "studio" : "person"}/${id}`;
const spaced = s => (s || "").replaceAll(",", ", ").replace(/ {2,}/g, " ");

function whoMadeIt(a) {
  if (!a.credits.length && !a.recorded) return null;
  const from = new Set(a.credits.map(c => c.source));
  if (a.recorded) from.add("Wikipedia");
  const group = ([kind, label]) => {
    const xs = a.credits.filter(c => c.kind === kind);
    if (!xs.length) return null;
    const one = c => h("div", {}, h("dt", {}, c.known ? link(makerPath(kind, c.id), c.person, "maker") : c.person),
      h("dd", {}, kind === "studio" ? [c.role !== "recorded at" && h("span", {}, spaced(c.role).replaceAll(" at", "")), c.note && h("span", {}, c.note)].filter(Boolean).slice(0, 2).flatMap((x, i) => i ? [" · ", x] : [x]) : spaced(c.role)),
      c.others > 0 && h("dd", { class: "also" }, link(makerPath(kind, c.id), `On ${count(c.others, "more album")} here`)));
    const first = xs.slice(0, 18), rest = xs.slice(18), dl = h("dl", { class: "credits" }, first.map(one));
    const more = rest.length > 0 && h("button", { type: "button", class: "textbtn", onclick: () => { dl.append(...rest.map(one)); more.remove(); } }, `Show ${rest.length} more`);
    return h("div", { class: "crew" }, h("h3", {}, label), dl, more);
  };
  return h("section", {}, h("h2", {}, "Who made it"), a.recorded && h("p", { class: "recorded" }, `Recorded ${/^((early|mid|late)[- ])?([a-z]+ )?\d{4}$/i.test(a.recorded) ? "in " : ""}${a.recorded.replace(/^(Early|Mid|Late)/, x => x.toLowerCase())}`),
    GROUPS.map(group), h("p", { class: "dim small from" }, `Credits from ${[...from].join(" and ")}.`));
}

const sleeves = (albums, total, detail) => h("div", { class: "sleeves" }, albums.map(x => h("a", { class: "sleeve", href: `#/album/${x.id}` }, art(x.cover, 160),
  h("span", {}, h("b", {}, x.title), h("small", {}, detail(x))))), total > albums.length && h("span", { class: "dim" }, `and ${total - albums.length} more`));

function relatedRows(r) {
  const covers = new Map();
  for (const s of r.songs) covers.set(s.mine, [...(covers.get(s.mine) || []), s]);
  const HERE = { studio: "", producer: "producer", engineer: "engineer" };
  return [
    ...r.members.map(m => h("div", { class: "rel" },
      h("div", {}, link(`/artist/${m.artist_id}`, m.artist, "maker"), h("small", {}, `through ${m.via.slice(0, 4).map(v => v.person).join(", ")}${m.via.length > 4 ? ` and ${m.via.length - 4} more` : ""}`)),
      sleeves(m.albums.slice(0, 8), m.albums.length, x => year(x.date)))),
    ...r.people.map(p => h("div", { class: "rel" },
      h("div", {}, link(makerPath(p.kind, p.id), p.name, "maker"), h("small", {}, spaced(p.here) || HERE[p.kind])),
      sleeves(p.albums, p.total, x => p.kind === "studio" ? x.artist : `${x.artist} · ${spaced(x.role)}`))),
    ...[...covers].map(([title, xs]) => h("div", { class: "rel" },
      h("div", {}, h("b", {}, `“${title}”`), h("small", {}, "also recorded by")),
      sleeves(xs.slice(0, 8).map(s => ({ id: s.album_id, cover: s.cover, title: s.artist, sub: s.album })), xs.length, x => x.sub))),
  ];
}
let relatedNow = null;
function relatedTo(kind, id) {
  const box = h("section", { class: "related", hidden: true });
  const load = async () => {
    const r = await api(`${kind}s/${id}/connections`).catch(() => null);
    if (!r) return;
    const rows = relatedRows(r), all = box.dataset.all;
    box.hidden = !rows.length && !r.elsewhere.length;
    const list = h("div", {}, all ? rows : rows.slice(0, 8));
    const more = !all && rows.length > 8 && h("button", { type: "button", class: "textbtn", onclick: () => { box.dataset.all = "1"; list.append(...rows.slice(8)); more.remove(); } }, `Show ${rows.length - 8} more`);
    fill(box, h("h2", {}, "Connections in your library"), !rows.length && h("p", { class: "dim" }, "Nothing you own shares its people, studios or songs yet."), list, more,
      r.elsewhere.length > 0 && h("details", { class: "story" }, h("summary", {}, "Related bands you don’t have"),
        h("ul", { class: "plain wide" }, r.elsewhere.map(e => h("li", {}, h("b", {}, e.artist), h("small", {}, e.via.join(", ")))))));
  };
  relatedNow = { box, load };
  load();
  return box;
}
let relatedTimer;
/** New credits arrived: other albums may now connect to the open page. */
export function refreshRelated() {
  clearTimeout(relatedTimer);
  relatedTimer = setTimeout(() => { if (relatedNow?.box.isConnected) relatedNow.load(); }, 4000);
}

export async function maker({ id }) {
  const w = await api(`who/${id}`), studio = w.kind === "studio";
  const did = {};
  for (const a of w.albums) for (const d of a.did) (did[d.kind] ||= []).push({ ...a, role: d.role });
  const life = studio ? [w.begin && `opened ${year(w.begin)}`, w.end && `closed ${year(w.end)}`] : [w.begin && `born ${year(w.begin)}`, w.end && `died ${year(w.end)}`];
  const label = { studio: "Made here", producer: "Produced", engineer: "Engineered", performer: "Played on", arranger: "Arranged", art: "Artwork and more" };
  return [
    h("header", { class: "hero" }, w.image && art(w.image, 640, studio ? "big photo" : "big round", ""),
      h("div", {}, studio && h("p", { class: "meta" }, "Studio or venue"), h("h1", {}, w.name), w.note && h("p", { class: "by" }, w.note[0].toUpperCase() + w.note.slice(1)),
        h("p", { class: "meta" }, [w.area, ...life, count(w.albums.length, "album") + " here"].filter(Boolean).join(" · ")),
        w.artist && h("p", {}, link(`/artist/${w.artist.id}`, `See ${w.artist.name} as an artist`, "maker")))),
    w.pending && h("p", { class: "dim" }, `Looking up more about ${studio ? "this place" : "them"}…`),
    w.about && h("section", {}, h("h2", {}, studio ? "History" : "Biography"), prose(w.about, w.about_url)),
    GROUPS.map(([kind]) => did[kind] && h("section", {}, h("h2", {}, label[kind]),
      grid(did[kind], { sub: null, line: a => studio ? null : spaced(a.role) }))),
    w.bands.length > 0 && h("section", {}, h("h2", {}, "Played in"), h("div", { class: "members" }, w.bands.map(who))),
    !w.about && !w.pending && h("p", { class: "dim" }, `No article about ${studio ? "this place" : "them"} was found, so only the credits are shown.`),
  ];
}

function identify(a) {
  const input = h("input", { type: "search", placeholder: "Artist and album", "aria-label": "Search MusicBrainz", spellcheck: "false" });
  const list = h("div", { class: "picks", "aria-live": "polite" });
  const d = dialog("Identify album", h("div", {},
    h("p", { class: "dim" }, `Releases whose track count and lengths fit these ${a.tracks.length} songs. Your choice changes the names shown in Clanker's Liner Notes, never the files.`),
    h("form", { class: "row", onsubmit: e => { e.preventDefault(); find(); } }, input, h("button", { class: "btn", type: "submit" }, "Search")), list), { wide: true });
  let seq = 0;
  async function find() {
    const mine = ++seq;
    fill(list, h("p", { class: "empty" }, "Comparing with MusicBrainz… this can take a moment."));
    let r;
    try { r = await api(`albums/${a.id}/candidates?q=${encodeURIComponent(input.value.trim())}`); } catch (e) { r = { error: e.message }; }
    if (mine !== seq) return;
    if (r.error) return fill(list, h("p", { class: "empty" }, r.error));
    if (!r.candidates.length) return fill(list, h("p", { class: "empty" }, "Nothing fits. Try searching with the artist and album name."));
    fill(list, r.candidates.map(c => {
      const fit = c.error == null ? "Different number of songs" : c.exact ? "Exact disc match"
        : `Lengths differ by ${c.error < 0.05 ? "0" : c.error.toFixed(1)} s on average`;
      return h("button", {
        type: "button", class: "pick", onclick: async () => {
          if (await act(`albums/${a.id}/identify`, { release: c.release })) { d.close(); toast("Updating the album"); }
        },
      }, h("span", { class: "grow" }, h("b", {}, c.title), h("small", {}, [c.artist, year(c.date), c.format].filter(Boolean).join(" · ")),
        h("small", { class: "fit" }, fit, !c.whole && c.error != null && ", part of a larger set")), c.release === r.current && icon("check"));
    }));
  }
  find();
}

export async function artists() {
  const list = await api("artists");
  const letter = a => { const c = (a.sort[0] || "#").toUpperCase(); return /\p{L}/u.test(c) ? c : "#"; };
  const groups = Map.groupBy ? Map.groupBy(list, letter) : list.reduce((m, a) => m.set(letter(a), [...(m.get(letter(a)) || []), a]), new Map());
  const tiles = () => [...groups].map(([l, xs]) => h("section", { class: "letter" }, h("h2", {}, l),
      h("div", { class: "people" }, xs.map(a => h("a", { href: `#/artist/${a.id}`, class: "person" }, art(a.image, 160, "round"),
        h("span", {}, h("b", {}, a.name), h("small", {}, count(a.albums, "album"))))))));
  const box = h("div");
  box.style.setProperty("--most", Math.max(1, ...list.map(a => a.albums - 1)));
  const draw = () => fill(box, !list.length ? h("p", { class: "empty" }, "No artists here yet.")
    : asList("artists") ? sortableTable(ARTIST_COLUMNS, list, artistRow, ["name", "asc"]) : tiles());
  draw();
  return [h("header", { class: "top" }, h("h1", {}, "Artists"), viewSwitch("artists", draw)), box];
}

const span = m => [year(m.begin), year(m.end)].some(Boolean) ? `${year(m.begin) || "?"}–${year(m.end)}` : "";
const who = m => h("div", { class: "member" },
  m.artist_id ? link(`/artist/${m.artist_id}`, m.name) : h("b", {}, m.name),
  h("small", {}, [m.roles, span(m)].filter(Boolean).join(" · ")));

export async function artist({ id }) {
  const a = await api(`artists/${id}`);
  const facts = [a.area, a.begin && (a.kind === "Person" ? `born ${year(a.begin)}` : `${year(a.begin)}–${year(a.end)}`), a.genres].filter(Boolean);
  return [
    h("header", { class: "hero" }, art(a.image || a.albums[0]?.cover, 640, "big round", ""),
      h("div", {}, h("h1", {}, a.name), h("p", { class: "meta" }, facts.join(" · ")),
        actions({ artist: a.id }, a.name, [
          ["Change support link…", () => changeSupport(a.id)],
          ["Look up online again", async () => { if (await act("refresh", { kind: "artist", id: a.id })) toast("Looking it up"); }]]), supportButton(a.id))),
    a.top.length > 0 && h("section", {}, h("h2", {}, "Most played here"), trackList(a.top, { cover: true, artist: false, play: playFrom(a.top) })),
    a.albums.length > 0 && h("section", {}, h("h2", {}, "Albums"), grid(a.albums, {})),
    a.appears_on.length > 0 && h("section", {}, h("h2", {}, "Appears on"), grid(a.appears_on)),
    a.bio && h("section", {}, h("h2", {}, "Biography"), prose(a.bio, a.bio_url)),
    a.members.length > 0 && h("section", {}, h("h2", {}, "Members"), h("div", { class: "members" }, a.members.map(who))),
    a.bands.length > 0 && h("section", {}, h("h2", {}, "Played in"), h("div", { class: "members" }, a.bands.map(who))),
    relatedTo("artist", a.id),
  ];
}

const SONG_COLUMNS = [
  ["title", "Title", "name", t => [h("button", { type: "button", class: "t" }, t.title), h("span", { class: "under" }, artistLink(t))]],
  ["artist", "Artist", "who", artistLink],
  ["album", "Album", "alb", t => t.album_id && link(`/album/${t.album_id}`, t.album, "quiet")],
  ["year", "Year", "year", t => year(t.date), true],
  ["duration", "Length", "len song", t => time(t.duration), true],
  ["genre", "Genre", "genre", t => t.genre],
  ["quality", "Format", "qual", quality, true],
];
const LENGTHS = [["-180", "Under 3 min"], ["180-300", "3 to 5 min"], ["300-600", "5 to 10 min"], ["600-", "Over 10 min"]];
const ALBUM_LENGTHS = [["-1800", "Under 30 min"], ["1800-2700", "30 to 45 min"], ["2700-3600", "45 to 60 min"], ["3600-", "Over an hour"]];
const QUALITIES = [["hires", "Better than CD"], ["cd", "CD quality"], ["lossy", "Lossy (MP3)"]];
const FILTERS = ["q", "format", "quality", "genre", "from", "to", "length"];

/** The filter controls of the Songs and Albums pages. The page's address holds the
 *  choices, so they survive going away and coming back. */
function filtering({ page, query, columns, usualSort, facets: f, genres, lengths, hint, find, onchange }) {
  const state = Object.fromEntries([...query].filter(([k, v]) => v && (FILTERS.includes(k) || k === "sort" || k === "dir")));
  const usual = key => key === "added" || columns.find(c => c[0] === key)?.[4] ? "desc" : "asc";
  const sort = () => [state.sort || usualSort, state.dir || usual(state.sort || usualSort)];
  // What the server understands: a length range becomes two limits.
  const wanted = () => {
    const { length, ...rest } = state, [longer, shorter] = (length || "-").split("-");
    return Object.fromEntries(Object.entries({ ...rest, longer, shorter }).filter(([, v]) => v));
  };
  const active = () => FILTERS.filter(k => state[k]).length;
  function set(change, focus) {
    for (const [k, v] of Object.entries(change)) if (v) state[k] = v; else delete state[k];
    history.replaceState(history.state, "", `#/${page}?${new URLSearchParams(state)}`);
    order.value = sort()[0];
    return onchange(focus);
  }
  const pick = (key, label, options) => h("select", { "aria-label": label, "data-key": key, onchange: e => set({ [key]: e.target.value }) },
    h("option", { value: "" }, label), options.map(([v, l]) => h("option", { value: v, selected: v === state[key] }, l)));
  let typing;
  const later = change => { clearTimeout(typing); typing = setTimeout(() => bar.isConnected && set(change), 300); };
  const yearBox = (key, label, hint) => h("input", {
    type: "text", inputmode: "numeric", maxlength: "4", class: "yr", "aria-label": label, placeholder: String(hint ?? ""), value: state[key] || "", "data-key": key,
    oninput: e => { const v = e.target.value.replace(/\D/g, ""); if (v !== e.target.value) e.target.value = v; if (!v || v.length === 4) later({ [key]: v }); },
  });
  const order = h("select", { class: "order", "aria-label": "Sort by", onchange: e => set({ sort: e.target.value, dir: null }) },
    [...columns, ["added", "Newest here"]].map(([key, label]) => h("option", { value: key, selected: key === sort()[0] }, `Sort: ${label}`)));
  const clear = h("button", {
    type: "button", class: "textbtn", onclick: () => {
      clearTimeout(typing);
      bar.querySelectorAll("[data-key]").forEach(x => { x.value = ""; });
      set(Object.fromEntries(FILTERS.map(k => [k, null])));
    },
  }, "Clear filters");
  const more = h("button", {
    type: "button", class: "btn morefilters", "aria-expanded": "false",
    onclick: () => more.setAttribute("aria-expanded", String(bar.classList.toggle("open"))),
  }, icon("gear"), h("span", {}, "Filters"));
  const bar = h("div", { class: "filters" },
    h("input", { type: "search", placeholder: hint, "aria-label": find, "data-key": "q", value: state.q || "", spellcheck: "false", oninput: e => later({ q: e.target.value.trim() }) }),
    more,
    pick("format", "Any format", f.formats.map(x => [x, x])), pick("quality", "Any quality", QUALITIES),
    pick("length", "Any length", lengths), pick("genre", "Any genre", genres.map(x => [x, x])),
    h("span", { class: "years", role: "group", "aria-label": "Years" }, h("span", { class: "dim" }, "Years"), yearBox("from", "From year", f.first), "–", yearBox("to", "To year", f.last)),
    order);
  const summary = h("span", { class: "dim", "aria-live": "polite" });
  const found = text => {
    fill(summary, text);
    clear.hidden = !active();
    more.lastChild.textContent = active() ? `Filters (${active()})` : "Filters";
  };
  return { bar, line: h("div", { class: "row found" }, summary, clear), found, wanted, active, sort, set };
}

/** Return keyboard focus to a list heading after the list was redrawn. */
const refocus = (box, columns, key) => key && [...box.querySelectorAll("th button")]
  .find(b => b.offsetWidth && b.textContent === columns.find(c => c[0] === key)[1])?.focus({ preventScroll: true });

export async function songs(_, query) {
  const f = await api("tracks/facets"), SIZE = 200, box = h("div");
  const ui = filtering({
    page: "songs", query, columns: SONG_COLUMNS, usualSort: "title", facets: f, genres: f.genres, lengths: LENGTHS,
    hint: "Title, artist or album", find: "Find songs", onchange: load,
  });
  let seq = 0;
  async function load(focus) {
    const mine = ++seq, params = new URLSearchParams(ui.wanted());
    let tracks, total;
    try {
      [tracks, total] = await Promise.all([api(`tracks?${params}&limit=${SIZE}`), api(`tracks/total?${params}`)]);
    } catch (e) {
      if (mine === seq) fill(box, h("p", { class: "empty" }, e.message));
      return;
    }
    if (mine !== seq) return;
    const play = t => playFrom(tracks)(tracks.indexOf(t));
    const row = t => h("tr", { class: "song", "data-id": t.id, onclick: e => { if (!e.target.closest("a, .ib")) choose(t, () => play(t)); } },
      h("td", { class: "pic" }, art(t.cover, 160)), SONG_COLUMNS.map(c => h("td", { class: c[2] }, c[3](t))),
      h("td", { class: "act" }, h("span", { class: "end" }, rowEnd(t, () => play(t), [
        t.album_id && ["Go to album", () => go(`/album/${t.album_id}`)], t.artist_id && ["Go to artist", () => go(`/artist/${t.artist_id}`)]]))));
    const list = table(SONG_COLUMNS, tracks, ui.sort(), (key, dir) => ui.set({ sort: key, dir }, key), row);
    list.classList.add("songs");
    ui.found(`${count(total.tracks, "song")}${total.tracks ? `, ${long(total.seconds)}` : ""}`);
    playAll.forEach(b => { b.disabled = !total.tracks; });
    fill(box, !tracks.length ? h("p", { class: "empty" }, ui.active() ? "No songs match these filters." : "No songs here yet.")
      : tracks.length < SIZE ? list : pager(list, async o => {
        const rows = await api(`tracks?${params}&limit=${SIZE}&offset=${o}`);
        tracks.push(...rows);
        list.add(rows);
        markPlaying(list);
        return rows;
      }, SIZE));
    markPlaying(box);
    refocus(box, SONG_COLUMNS, focus);
  }
  const all = shuffle => () => act("play", { songs: ui.wanted(), shuffle });
  const playAll = [btn("Play", all(false), { ico: "play", cls: "main" }), btn("Shuffle", all(true), { ico: "shuffle" })];
  await load();
  return [h("header", { class: "top" }, h("h1", {}, "Songs"), h("div", { class: "row" }, playAll)), ui.bar, ui.line, box];
}

const mosaic = (covers, cls = "") => covers.length >= 4
  ? h("span", { class: `art mosaic ${cls}` }, covers.map(c => art(c, 320))) : art(covers[0], 640, cls);

export async function newPlaylist() {
  const name = await askText("New playlist", { label: "Playlist name", action: "Create" });
  const r = name && await act("playlists", { name });
  if (r) go(`/playlist/${r.id}`);
}

export async function playlists() {
  const list = await api("playlists");
  return [h("header", { class: "top" }, h("h1", {}, "Playlists"), btn("New playlist", newPlaylist, { ico: "playlist" })),
    list.length ? h("div", { class: "grid" }, list.map(p => h("article", { class: "card" },
      h("a", { href: `#/playlist/${p.id}`, class: "cover", "aria-label": p.name }, mosaic(p.covers)),
      p.tracks > 0 && h("button", { type: "button", class: "playbtn", "aria-label": `Play ${p.name}`, onclick: () => act("play", { playlist: p.id }) }, icon("play")),
      link(`/playlist/${p.id}`, p.name, "t"), h("div", { class: "s" }, count(p.tracks, "song")))))
      : h("p", { class: "empty" }, "Make a playlist here, or use “Add to playlist” in the menu beside any song or album.")];
}

export async function playlist({ id }) {
  const p = await api(`playlists/${id}`);
  const covers = [...new Set(p.tracks.map(t => t.cover).filter(Boolean))].slice(0, 4);
  const save = items => act(`playlists/${id}/items`, { items: items.map(Number) });
  const list = trackList(p.tracks, {
    cover: true, sort: true, play: i => playFrom(p.tracks)(i),
    extra: t => [["Remove from playlist", () => save(p.tracks.filter(x => x !== t).map(x => x.item_id))]],
  });
  sortable(list, (_, __, order) => save(order));
  return [
    h("header", { class: "hero" }, mosaic(covers, "big"), h("div", {}, h("h1", {}, p.name),
      h("p", { class: "meta" }, `${count(p.tracks.length, "song")}, ${long(p.tracks.reduce((s, t) => s + t.duration, 0))}`),
      h("div", { class: "row actions" },
        p.tracks.length > 0 && [btn("Play", () => act("play", { playlist: p.id, shuffle: false }), { ico: "play", cls: "main" }),
          btn("Shuffle", () => act("play", { playlist: p.id, shuffle: true }), { ico: "shuffle" })],
        iconBtn("more", "More", e => menu(e.currentTarget, [
          p.tracks.length && ["Play next", () => queueIt({ playlist: p.id }, true, p.name)],
          p.tracks.length && ["Add to queue", () => queueIt({ playlist: p.id }, false, p.name)],
          ["Rename…", async () => {
            const name = await askText("Rename playlist", { label: "Playlist name", value: p.name });
            if (name) act(`playlists/${id}/rename`, { name });
          }],
          ["Delete…", async () => {
            if (await confirm("Delete playlist?", `“${p.name}” will be removed. The songs stay in your library.`, "Delete")
              && await act(`playlists/${id}/delete`)) go("/playlists");
          }, "danger"]]))))),
    p.tracks.length ? list : h("p", { class: "empty" }, "Nothing here yet. Use “Add to playlist” in the menu beside any song or album."),
  ];
}

export async function search(_, q) {
  const box = h("div", {});
  const input = h("input", { type: "search", placeholder: "Artists, albums, songs", "aria-label": "Search your library", value: q.get("q") || "", autocomplete: "off", spellcheck: "false" });
  let seq = 0, timer;
  const run = async () => {
    const text = input.value.trim(), mine = ++seq;
    history.replaceState(history.state, "", `#/search?q=${encodeURIComponent(text)}`);
    if (!text) return fill(box, h("p", { class: "empty" }, "Search by name, or combine words: “nirvana unplugged”."));
    const r = await api(`search?q=${encodeURIComponent(text)}`).catch(e => ({ error: e.message }));
    if (mine !== seq) return;
    if (r.error) return fill(box, h("p", { class: "empty" }, r.error));
    const none = !r.artists.length && !r.albums.length && !r.tracks.length;
    fill(box, ...[
      none && h("p", { class: "empty" }, `Nothing in your library matches “${text}”.`),
      r.artists.length > 0 && h("section", {}, h("h2", {}, "Artists"), h("div", { class: "people" }, r.artists.map(a =>
        h("a", { href: `#/artist/${a.id}`, class: "person" }, art(a.image, 160, "round"), h("b", {}, a.name))))),
      shelf("Albums", r.albums),
      r.tracks.length > 0 && h("section", {}, h("h2", {}, "Songs"), trackList(r.tracks, { cover: true, play: playFrom(r.tracks) })),
    ].filter(Boolean));
  };
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(run, 120); });
  await run();
  setTimeout(() => input.focus({ preventScroll: true }));
  return [h("header", { class: "top searchbox" }, icon("search"), input), box];
}

// -- settings --------------------------------------------------------------

export const pref = {
  get card() { return localStorage.getItem("card") !== "off"; },
  set card(v) { localStorage.setItem("card", v ? "on" : "off"); },
  get click() { const v = localStorage.getItem("click"); return v === "queue" || v === "next" ? v : "play"; }, // what choosing a song does
  set click(v) { localStorage.setItem("click", v); },
};

export const toggle = (label, note, value, onchange) => h("label", { class: "toggle" },
  h("span", {}, h("b", {}, label), note && h("small", {}, note)),
  h("input", { type: "checkbox", role: "switch", checked: value, onchange: e => onchange(e.target.checked) }));

function moveSection(d) {
  const note = h("p", { class: "dim", "aria-live": "polite" });
  const input = h("input", { type: "file", accept: ".zip,application/zip", hidden: true, onchange: async () => {
    const file = input.files[0];
    if (!file) return;
    note.textContent = "Importing. This can take a few minutes…";
    pick.disabled = true;
    let r;
    try {
      const got = await fetch("/api/metadata/import", { method: "POST", headers: { "Content-Type": "application/zip" }, body: file });
      r = await got.json();
    } catch { r = { error: "The import did not finish. Check the connection and try again." }; }
    pick.disabled = false;
    input.value = "";
    note.textContent = r.error || (!r.albums && !r.artists ? "Nothing new: none of the albums still to be looked up here are in that file."
      : `Filled in ${count(r.albums, "album")} and ${count(r.artists, "artist")}.${r.left ? ` ${count(r.left, "album")} here ${r.left === 1 ? "is" : "are"} not in that file and will be looked up online.` : ""}`);
  } });
  const pick = btn("Import…", () => input.click());
  return h("section", {}, h("h2", {}, "Move to another server"),
    h("p", {}, "Take the covers, credits, studios, stories and biographies found so far to another server, so it need not look them up again. There, add your music and let the scan finish, then import the file."),
    h("div", { class: "row" }, h("a", { class: "btn", href: "/api/metadata/export", download: "" }, "Export"), pick, input), note,
    d.enrich.done < d.enrich.total && h("p", { class: "dim" }, `${d.enrich.done.toLocaleString()} of ${d.enrich.total.toLocaleString()} albums and artists have been looked up so far. The export holds only those.`));
}

function contactForm(value) {
  const input = h("input", { type: "text", value, maxlength: "200", placeholder: "Email or web address", "aria-label": "Contact for Wikipedia and MusicBrainz", spellcheck: "false", autocomplete: "off" });
  return h("form", { class: "contact", onsubmit: async e => {
    e.preventDefault();
    if (await act("library/settings", { contact: input.value })) toast(input.value.trim() ? "Contact saved" : "Contact removed");
  } }, h("b", {}, "Contact for faster lookups (optional)"),
  h("small", { class: "dim" }, "Wikipedia answers 20 times as many requests from programs that say how to reach their owner. What you enter is sent with every request to Wikipedia, Wikidata, MusicBrainz and the Cover Art Archive, and anyone who can open these settings can see it. Leave it empty to stay anonymous."),
  h("div", { class: "row" }, input, h("button", { class: "btn", type: "submit" }, "Save")));
}

function receiverSection(redraw, auto) {
  const r = store.receiver, out = h("div", {});
  const connect = async host => {
    const got = await act("receiver", { host });
    if (got) { setReceiver(got); toast(`Connected to ${got.name}`); redraw(); }
  };
  if (r) return h("section", { class: "rx" }, h("h2", {}, "Receiver volume"),
    h("div", { class: "line" }, icon("speaker"), h("span", { class: "grow" }, `${r.name} · ${r.host}`),
      iconBtn("close", `Remove ${r.name}`, async () => { if (await act("receiver/forget")) { setReceiver(null); redraw(); } })),
    h("form", { class: "row", onsubmit: async e => {
      e.preventDefault();
      const got = await act("receiver", { limit: +e.target.elements[0].value });
      if (got) { setReceiver(got); toast(`Limit set to ${got.limit} dB`); }
    } }, h("label", { class: "grow" }, h("b", {}, "Loudest level, in dB"), h("small", {}, "Clanker's Liner Notes never turns the receiver up past this. Its own knob and remote still can.")),
      h("input", { type: "number", class: "short", value: String(r.limit), min: "-80.5", max: "16.5", step: "0.5", "aria-label": "Loudest level in dB" }), h("button", { class: "btn", type: "submit" }, "Save")));
  return h("section", { class: "rx" }, h("h2", {}, "Receiver volume"),
    h("p", { class: "dim" }, "Control a Yamaha AV receiver’s own volume over your network. The music is not altered on its way there."),
    h("p", {}, auto ? "Clanker's Liner Notes looks for a receiver whenever it is open, and connects by itself." : "You removed the receiver, so Clanker's Liner Notes is not looking for one."),
    btn(auto ? "Search now" : "Find receiver", async () => {
      fill(out, h("p", { class: "dim" }, "Searching…"));
      const got = await act("receiver/find");
      if (store.receiver) return redraw();
      if (got?.found.length === 1) await connect(got.found[0].host);
      if (store.receiver || !got) return fill(out);
      fill(out, got.found.length ? got.found.map(f => h("button", { type: "button", class: "pick", onclick: () => connect(f.host) }, icon("speaker"),
        h("span", {}, h("b", {}, f.name), h("small", {}, f.host))))
        : h("p", { class: "dim" }, "No Yamaha receiver answered. Check that it is on and connected to this network."));
    }, { ico: "search" }), out,
    h("p", { class: "dim" }, "Or enter its address, shown in the receiver’s network settings:"),
    h("form", { class: "row", onsubmit: e => { e.preventDefault(); connect(e.target.elements[0].value); } },
      h("input", { type: "text", placeholder: "Address, such as 192.168.1.40", "aria-label": "Receiver address", autocapitalize: "off", spellcheck: "false" }),
      h("button", { class: "btn", type: "submit" }, "Connect")));
}

export async function settings() {
  const root = h("div", { class: "settings" });
  const draw = async () => {
    const d = await api("library");
    const s = store.scan || d.scan, c = d.counts;
    const status = s.running ? `${s.phase}${s.total ? `: ${s.done.toLocaleString()} of ${s.total.toLocaleString()}` : ""}`
      : `${count(c.tracks, "song")}, ${count(c.albums, "album")}, ${long(c.seconds)}, ${(c.bytes / 1e9).toFixed(1)} GB`;
    fill(root, 
      h("section", {}, h("h2", {}, "Music folders"),
        d.roots.map(r => h("div", { class: "line" }, icon("folder"), h("span", { class: "grow path" }, r.path),
          iconBtn("close", `Remove ${r.path}`, async () => {
            if (await confirm("Remove this folder?", "Its music disappears from Clanker's Liner Notes. No files are deleted, and adding the folder again brings back your playlists.", "Remove")
              && await act("library/roots/remove", { id: r.id })) draw();
          }))),
        h("p", { class: "dim" }, status),
        s.running && s.total > 0 && h("progress", { max: s.total, value: s.done }),
        h("div", { class: "row" }, btn("Add folder", () => pickFolder(draw), { ico: "folder" }),
          !s.running && d.roots.length > 0 && btn("Scan now", () => act("library/scan"))),
        s.errors?.length > 0 && h("details", {}, h("summary", {}, count(s.errors.length, "file needs attention", "files need attention")),
          h("ul", { class: "errors" }, s.errors.map(e => h("li", {}, h("span", { class: "path" }, e.path), h("small", {}, e.message)))))),
      h("section", {}, h("h2", {}, "Album and artist information"),
        toggle("Look things up online", "Sends artist and album names to MusicBrainz and Wikipedia to fetch covers, credits, studios and biographies. Songs that share a title are also looked up on LRCLIB, to compare their lyrics.",
          d.online, v => act("library/settings", { online: v })),
        d.online && d.enrich.done < d.enrich.total && h("p", { class: "dim" }, `Looked up ${d.enrich.done.toLocaleString()} of ${d.enrich.total.toLocaleString()} albums and artists. This runs slowly on purpose, to respect the limits of MusicBrainz and Wikipedia.`),
        d.online && contactForm(d.contact)),
      moveSection(d),
      receiverSection(draw, d.receiver_auto),
      h("section", {}, h("h2", {}, "Sound"), h("p", { class: "dim" }, "Equalizers, a compressor and tube warmth, for when you want them. They are off unless you turn them on."),
        h("a", { class: "btn", href: "#/effects" }, icon("effects"), "Effects")),
      h("section", {}, h("h2", {}, "On this device"),
        h("label", { class: "toggle" }, h("span", {}, h("b", {}, "When I choose a song"), h("small", {}, "Applies to songs in lists. The Play buttons always play right away.")),
          h("select", { onchange: e => { pref.click = e.target.value; } },
            [["play", "Play it now"], ["queue", "Add it to the queue"], ["next", "Play it next"]].map(([v, l]) => h("option", { value: v, selected: v === pref.click }, l)))),
        toggle("Show connections as they come up", "A small card when the playing song shares a musician with, or is covered by, something else you own.", pref.card, v => { pref.card = v; })),
      h("section", {}, h("h2", {}, "Other devices"),
        h("p", {}, "A spare screen or TV: open ", h("a", { href: "/display", target: "_blank" }, "the now-playing screen"), " in its browser."),
        h("label", { class: "toggle" }, h("span", {}, h("b", {}, "Its background"), h("small", {}, "What moves quietly behind the cover and queue.")),
          h("select", { onchange: e => act("library/settings", { display: e.target.value }) },
            [["still", "Turntable, still"], ["record", "Turntable, spinning"], ["spectrum", "Spectrum"], ["none", "Plain"]].map(([v, l]) => h("option", { value: v, selected: v === d.display }, l)))),
        h("p", {}, "Phones and tablets: open this address, then choose “Add to Home screen”."),
        h("p", {}, h("code", {}, location.hostname === "localhost" ? `http://${store.hello?.name}.local:${location.port}` : location.origin)),
        d.desktop_package && [h("p", {}, "Linux computers: install the desktop app. It finds this server by itself and adds media keys."),
          update() && h("p", {}, `This app ${update().from ? `is version ${update().from}` : "is an older version"}; ${update().to} is available. `, btn(updateLabel(), startUpdate)),
          h("a", { class: "btn", href: "/download/liner-desktop.deb" }, icon("download"), "Download for Linux (.deb)")],
        d.player_package && [h("h3", {}, "A speaker for another room"),
          h("p", {}, "Turn a Raspberry Pi or other small computer with Debian, Ubuntu or Raspberry Pi OS into a player without a screen. Run this on it, and it appears under “Play on” by itself."),
          h("p", {}, h("code", {}, `curl -fO ${/^(localhost|127\.)/.test(location.hostname) ? store.hello?.address : location.origin}/download/liner-player.deb && sudo apt install ./liner-player.deb`))]),
      versions(toggle, d.players || []));
  };
  await draw();
  let last = 0;
  root.onscan = () => { if (root.querySelector(".rx")?.contains(document.activeElement)) return; if (!store.scan.running || Date.now() - last > 900) { last = Date.now(); draw(); } };
  let shown = store.receiver?.host;
  root.onreceiver = () => { if (shown !== store.receiver?.host) { shown = store.receiver?.host; draw(); } };
  return [h("header", { class: "top" }, h("h1", {}, "Settings")), root];
}
on("receiver", () => document.querySelector(".settings")?.onreceiver());
on("scan", () => document.querySelector(".settings")?.onscan());

export async function pickFolder(done) {
  const body = h("div", { class: "browse" });
  const d = dialog("Choose a music folder", body, { wide: true });
  const show = async path => {
    let r;
    try { r = await api(`browse${path ? `?path=${encodeURIComponent(path)}` : ""}`); } catch (e) { return toast(e.message, { bad: true }); }
    fill(body, 
      h("form", { class: "row", onsubmit: e => { e.preventDefault(); show(e.target.elements[0].value); } },
        h("input", { type: "text", value: r.path, "aria-label": "Folder path", spellcheck: "false" })),
      h("div", { class: "dirs scroll" },
        r.parent && h("button", { type: "button", class: "pick", onclick: () => show(r.parent) }, icon("back"), "Up one level"),
        r.dirs.map(n => h("button", { type: "button", class: "pick", onclick: () => show(`${r.path.replace(/\/$/, "")}/${n}`) }, icon("folder"), n)),
        !r.dirs.length && h("p", { class: "empty" }, "No folders inside this one.")),
      h("div", { class: "row end" }, btn("Cancel", () => d.close()), btn("Use this folder", async () => {
        if (await act("library/roots", { path: r.path })) { d.close(); toast("Indexing has started"); done?.(); }
      }, { cls: "main" })));
  };
  show();
}

// -- audio output ----------------------------------------------------------

let roomsChanged = () => {};
on("player", () => roomsChanged());

export async function pickOutput() {
  const body = h("div", {}, h("p", { class: "dim" }, "Checking outputs…"));
  dialog("Play on", body, { wide: true });
  let list = [], sliders = {};
  const roomVolume = (id, value) => {
    const input = h("input", { type: "range", min: "0", max: "100", value, "aria-label": "Volume", style: `--p:${value}%`, oninput: () => {
      input.style.setProperty("--p", `${input.value}%`);
      clearTimeout(input.timer);
      input.timer = setTimeout(() => { input.timer = null; act("player/volume", { percent: +input.value, id }); }, 80);
    } });
    sliders[id] = input;
    return h("div", { class: "volume room" }, icon("volume"), input);
  };
  roomsChanged = () => {  // the volumes can also be changed elsewhere
    for (const r of [...(store.player.rooms || []), { id: store.player.output?.id, volume: store.player.rooms?.length ? null : store.player.volume }]) {
      const el = sliders[r.id];
      if (el?.isConnected && !el.timer && r.volume != null && +el.value !== r.volume) { el.value = r.volume; el.style.setProperty("--p", `${r.volume}%`); }
    }
  };
  const together = async (id, on) => { if (await act("output/room", { id, on })) draw(); };
  const draw = async () => {
    try { list = await api("devices"); } catch (e) { return fill(body, h("p", {}, e.message)); }
    sliders = {};
    const quality = d => h("div", { class: "sub" }, h("label", { class: "toggle choice" },
      h("span", {}, h("b", {}, "Sound quality"), h("small", {}, d.kind === "network" ? "How the music is sent. Lossy needs less data, for weak Wi-Fi." : "How the music travels from the server. Opus is lossy but needs far less data.")),
      h("select", { onchange: e => act("output/prefs", { id: d.id, transport: e.target.value }) },
        (d.id.endsWith("|sonos") ? [["flac", "Lossless (FLAC)"], ["opus-320", "MP3 320 kbit/s"], ["opus-192", "MP3 192 kbit/s"]] : [["flac", "Lossless (FLAC)"], ["opus-320", "Opus 320 kbit/s"], ["opus-192", "Opus 192 kbit/s"], ["opus-128", "Opus 128 kbit/s"], !d.id.endsWith("|browser") && d.kind !== "network" && ["pcm", "Uncompressed"]])
          .filter(Boolean).map(([v, l]) => h("option", { value: v, selected: v === d.transport }, l)))));
    const lead = list.find(d => d.selected), rooms = store.player.rooms || [], playing = d => d.selected || d.room;
    const row = d => {
      const caps = d.caps && d.caps.rates.length ? `up to ${khz(Math.max(...d.caps.rates))}` : "";
      const note = [d.kind !== "shared" ? d.card : null, caps, !d.connected && (d.speaker ? "not connected" : "nothing connected"), d.busy && "in use by another program"].filter(Boolean).join(" · ");
      const volume = rooms.length ? rooms.find(r => r.id === d.id)?.volume : d.selected ? store.player.volume : null;
      // One computer plays on one output at a time, so its other outputs cannot be ticked as well.
      const other = list.some(x => x.id !== d.id && playing(x) && (x.speaker || "") === (d.speaker || ""));
      const tick = d.can_join && (playing(d) || (d.connected && !other && (!lead || lead.can_join)));
      return h("div", { class: `device ${playing(d) ? "on" : ""} ${d.connected ? "" : "off"}` },
        h("div", { class: "line" }, h("label", { class: "tick" }, tick && h("input", { type: "checkbox", checked: playing(d), disabled: playing(d) && rooms.length < 2,
            "aria-label": `Play on ${d.speaker_name ? `${d.speaker_name}, ` : ""}${d.name} as well`, onchange: e => { e.target.disabled = true; together(d.id, e.target.checked); } })),
          h("button", { type: "button", class: "pick", "aria-pressed": String(d.selected), onclick: async () => { if (await act("output", { id: d.id })) draw(); } },
          icon("speaker"), h("span", {}, h("b", {}, d.name), h("small", {}, note))),
          d.kind === "network" && !playing(d) && btn("Forget", async () => { if (await act("network/forget", { ref: d.speaker })) draw(); })),
        volume != null && h("div", { class: "sub" }, roomVolume(d.id, volume)),
        playing(d) && d.speaker && quality(d),
        playing(d) && d.can_volume && h("div", { class: "sub" }, toggle("Volume control", d.has_volume ? "Adjusts the sound card itself; the audio data is not changed. Off: fixed level."
          : "Off: fixed level, bit-perfect, at full output. Turn your amplifier down before you turn this off.", d.volume_control, async v => { await act("output/prefs", { id: d.id, volume_control: v }); draw(); })),
        rooms.length > 1 && playing(d) && !(d.id.endsWith("|sonos") && rooms.every(r => r.kind === "sonos")) && h("div", { class: "sub" }, h("label", { class: "toggle choice" },
          h("span", {}, h("b", {}, "Timing"), h("small", {}, d.kind === "network" ? "If it is ahead of or behind the other rooms. Applies from the next time you press play or skip." : "If this room sounds late, for example because its amplifier or TV adds a delay, let it play earlier.")),
          h("select", { onchange: e => act("output/prefs", { id: d.id, trim_ms: +e.target.value }) }, [...new Set([...(d.kind === "network" ? [-2000, -1500, -1000, -750, -500, -350, 400, 500, 750, 1000, 1500] : []), -200, -100, -50, -30, -20, -10, 0, 10, 20, 30, 50, 80, 100, 150, 200, 300, d.trim_ms])].sort((a, b) => a - b)
            .map(v => h("option", { value: v, selected: v === d.trim_ms }, v ? `${Math.abs(v)} ms ${v > 0 ? "earlier" : "later"}` : "As it is"))))),
        playing(d) && d.kind === "hardware" && h("div", { class: "sub" },
          toggle("Convert songs this output cannot play", "Off: Clanker's Liner Notes tells you instead of altering the audio.", d.allow_conversion,
            v => act("output/prefs", { id: d.id, allow_conversion: v })),
          d.can_dop && toggle("Send DSD unchanged (DoP)", "Only for a DAC that plays DSD. Any other plays it as noise, so turn the volume down before you try. Off: DSD is converted to PCM.", d.dop,
            v => act("output/prefs", { id: d.id, dop: v }))));
    };
    // One group for each computer: the one in front of you, the server, then any others.
    const groups = new Map(), network = list.filter(d => d.kind === "network");
    for (const d of list) if (d.kind !== "network") { const k = d.speaker || ""; groups.has(k) || groups.set(k, []); groups.get(k).push(d); }
    const group = (title, ds) => {
      const direct = ds.filter(d => d.kind === "hardware").sort((a, b) => b.connected - a.connected), shared = ds.filter(d => d.kind === "shared");
      return h("section", { class: "place" }, h("h3", {}, title),
        direct.length > 0 && [h("p", { class: "dim" }, h("b", {}, "Direct. "), "Straight to the hardware at each song’s own sample rate. Other programs cannot use the output while music plays."), direct.map(row)],
        shared.length > 0 && [h("p", { class: "dim" }, h("b", {}, "Shared. "), "Through the desktop’s mixer, alongside other sounds. The mixer may resample."), shared.map(row)],
        !ds.length && h("p", {}, "No sound hardware found."));
    };
    const search = h("form", { class: "row find", onsubmit: async e => {
      e.preventDefault();
      const host = e.target.querySelector("input").value.trim(), go = e.target.querySelector("button");
      go.disabled = true;
      go.lastChild.textContent = "Looking…";
      const r = await act("network/find", host ? { host } : {});
      if (r) toast(r.found.length ? `Found ${r.found.map(f => f.name).join(", ")}` : "No Sonos or Chromecast answered on the server’s network.", { bad: !r.found.length });
      draw();
    } }, h("input", { type: "text", placeholder: "Address (optional)", "aria-label": "Address of a Sonos or Chromecast", spellcheck: "false", autocomplete: "off" }), h("button", { class: "btn", type: "submit" }, icon("search"), "Find speakers"));
    const inUse = ([, ds]) => ds.some(playing), theirs = ([, ds]) => group(ds[0].speaker_name || "Another computer", ds);
    const mine = groups.get(ref), other = [...groups].filter(([k]) => k && k !== ref);
    const web = d => h("div", { class: `device ${d?.selected ? "on" : ""}` },
      h("button", { type: "button", class: "pick", "aria-pressed": String(!!d?.selected), onclick: async () => { if (await playHere()) draw(); } },
        icon("speaker"), h("span", {}, h("b", {}, label), h("small", {}, "Also away from home, over your own VPN")), d?.selected && icon("check")),
      d?.selected && quality(d));
    fill(body,
      h("p", { class: "dim lead" }, "Press an output to play only there. Tick several to play on all of them, each with its own volume."),
      inApp ? mine ? group("This computer", mine) : window.speakerProblem && h("section", { class: "place" }, h("h3", {}, "This computer"), h("p", { class: "dim" }, window.speakerProblem))
        : h("section", { class: "place" }, web(mine?.[0]), oldApp && h("p", { class: "dim" }, "In the desktop app? Quit it completely and open it again to see this computer’s own outputs. It needs version 1.13 or newer.")),
      other.filter(inUse).map(theirs),
      group(`${store.hello?.name || "The server"} (server)`, groups.get("") || []),
      other.filter(o => !inUse(o)).map(theirs),
      h("section", { class: "place" }, h("h3", {}, "Sonos and Chromecast"),
        h("p", { class: "dim" }, "They fetch and decode the music themselves, so this is never bit-perfect and effects do not apply. Several Sonos players stay exactly together. Beside anything else they play roughly in time, which you can hear if the rooms are close."),
        network.map(d => row({ ...d, name: d.speaker_name, card: d.name === d.card ? d.card : `${d.card} ${d.name}` })), search),
      h("p", { class: "dim" }, "To add a room, turn a Raspberry Pi or other small computer into a player: see Settings, under Other devices."));
  };
  draw();
}
