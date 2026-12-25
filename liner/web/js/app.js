import { api, on, store } from "./api.js";
import { initPlayer } from "./player.js";
import { fill, h, icon } from "./ui.js";
import * as views from "./views.js";
import { effectsPage } from "./rack.js";

const main = document.getElementById("main");
const routes = [
  [/^\/$/, views.home], [/^\/albums$/, views.albums], [/^\/album\/(?<id>\d+)$/, views.album],
  [/^\/artists$/, views.artists], [/^\/artist\/(?<id>\d+)$/, views.artist], [/^\/songs$/, views.songs],
  [/^\/playlists$/, views.playlists], [/^\/playlist\/(?<id>\d+)$/, views.playlist],
  [/^\/(?:person|studio)\/(?<id>\d+)$/, views.maker],
  [/^\/search$/, views.search], [/^\/settings$/, views.settings], [/^\/effects$/, effectsPage],
];

// Every page visited gets a number, kept in the browser's history. The pages behind this one are
// put aside whole, so going back shows them as they were: sorting, loaded rows and position.
const KEPT = 8, kept = new Map();
let seq = 0, at = null, shown = null;

function putAside() {
  if (!shown) return;
  kept.delete(shown.n);
  kept.set(shown.n, { ...shown, nodes: [...main.childNodes], top: main.scrollTop, focus: main.contains(document.activeElement) && document.activeElement });
  [...kept.values()].slice(0, -KEPT).forEach(k => { k.nodes = null; });
}
/** Kept pages whose contents have changed are fetched again when returned to. */
const outdated = (test = () => true) => kept.forEach(k => { if (test(k.url)) k.nodes = null; });

function backButton() {
  const { n, from } = history.state;
  if (!n) return;
  const label = from ? `Back to ${from}` : "Back", head = main.querySelector(":scope > .top");
  const b = h("button", { type: "button", class: head ? "ib" : "backto", "aria-label": label, title: label, onclick: () => history.back() },
    icon("back"), !head && h("span", {}, from || "Back"));
  if (head) head.prepend(h("div", { class: "titled" }, b, head.querySelector("h1"))); else main.prepend(b);
}

async function render({ keep } = {}) {
  const mine = ++seq;
  let { n } = history.state || {};
  if (n == null) { // a page not visited before: whatever was ahead of it is gone
    n = at == null ? 0 : at + 1;
    kept.forEach((_, k) => { if (k >= n) kept.delete(k); });
    history.replaceState({ ...history.state, n, from: shown?.n === n - 1 ? main.querySelector("h1")?.textContent : null }, "");
  }
  at = n;
  if (!keep && shown?.n === n) return;
  const url = location.hash.slice(1) || "/", [path, query] = url.split("?"), old = keep ? null : kept.get(n);
  if (old?.nodes) {
    putAside();
    main.replaceChildren(...old.nodes);
    main.scrollTop = old.top;
    if (old.focus) old.focus.focus({ preventScroll: true });
    kept.delete(n);
  } else {
    let body;
    const r = routes.find(([re]) => re.test(path));
    try {
      body = r ? await r[1](path.match(r[0]).groups || {}, new URLSearchParams(query))
        : h("p", { class: "empty" }, "That page does not exist.");
    } catch (e) {
      body = h("div", { class: "empty" }, h("p", {}, e.message), h("button", { type: "button", class: "btn", onclick: () => render({ keep: true }) }, "Try again"));
    }
    if (mine !== seq) return;
    const top = keep ? main.scrollTop : old?.top || 0;
    if (!keep) putAside();
    fill(main, ...[body].flat(Infinity).filter(Boolean));
    backButton();
    main.scrollTop = top;
  }
  shown = { n, url };
  views.markPlaying();
  const section = "/" + path.split("/")[1].replace(/^(album|artist|playlist)$/, "$1s");
  document.querySelectorAll("#nav a:not(.brand), #tabs a").forEach(a => {
    const to = a.getAttribute("href").slice(1);
    if (to === section || to === path) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
}
addEventListener("hashchange", () => render());

const item = (href, name, label) => h("a", { href: `#${href}` }, icon(name), h("span", {}, label));
const lists = h("div", { class: "lists" });
document.getElementById("nav").append(
  h("a", { href: "#/", class: "brand", "aria-label": "Clanker's Liner Notes home" }, h("img", { src: "/icon.svg", alt: "", width: 26, height: 26 }), h("span", {}, "Clanker's Liner Notes")),
  item("/search", "search", "Search"), item("/", "home", "Home"), item("/albums", "albums", "Albums"),
  item("/artists", "artists", "Artists"), item("/songs", "songs", "Songs"),
  h("div", { class: "navhead" }, item("/playlists", "playlist", "Playlists")), lists,
  h("span", { class: "grow" }), item("/effects", "effects", "Effects"), item("/settings", "gear", "Settings"));
document.getElementById("tabs").append(
  item("/", "home", "Home"), item("/albums", "albums", "Albums"), item("/artists", "artists", "Artists"),
  item("/playlists", "playlist", "Playlists"), item("/search", "search", "Search"), item("/settings", "gear", "Settings"));

async function drawLists() {
  const all = await api("playlists").catch(() => []);
  fill(lists, ...all.map(p => h("a", { href: `#/playlist/${p.id}` }, p.name)));
}

initPlayer();
render();
drawLists();
on("playlists", () => { drawLists(); outdated(url => url.startsWith("/playlist")); if (/^#\/playlist/.test(location.hash)) render({ keep: true }); });
on("online", () => document.body.classList.toggle("offline", !store.online));

// Refresh the visible page when its data changes behind it.
let wasRunning = false, timer;
const soon = ms => { clearTimeout(timer); timer = setTimeout(() => render({ keep: true }), ms); };
on("scan", () => {
  const running = store.scan.running;
  if (wasRunning && !running) outdated();
  if (wasRunning && !running && !/^#\/(settings|search)/.test(location.hash)) soon(100);
  wasRunning = running;
});
// Another version of the album on screen, or a change to how versions are shown.
addEventListener("swappage", () => render({ keep: true }));
on("stacks", () => { outdated(url => !url.startsWith("/settings")); if (!/^#\/(settings|search|effects)/.test(location.hash)) soon(50); });
on("enriched", e => { outdated(url => url === `/${e.kind}/${e.id}`); if (location.hash === `#/${e.kind}/${e.id}`) soon(300);
  views.refreshRelated(e); });
