import { api, on, store } from "./api.js";
import { initPlayer } from "./player.js";
import { fill, h, icon } from "./ui.js";
import * as views from "./views.js";

const main = document.getElementById("main");
const routes = [
  [/^\/$/, views.home], [/^\/albums$/, views.albums], [/^\/album\/(?<id>\d+)$/, views.album],
  [/^\/artists$/, views.artists], [/^\/artist\/(?<id>\d+)$/, views.artist], [/^\/songs$/, views.songs],
  [/^\/playlists$/, views.playlists], [/^\/playlist\/(?<id>\d+)$/, views.playlist],
  [/^\/(?:person|studio)\/(?<id>\d+)$/, views.maker],
  [/^\/search$/, views.search], [/^\/settings$/, views.settings],
];
const scrolls = new Map();
let seq = 0, here = null;

async function render({ keep } = {}) {
  const url = location.hash.slice(1) || "/", [path, query] = url.split("?");
  const mine = ++seq;
  if (here && here !== url) scrolls.set(here, main.scrollTop);
  let body;
  const r = routes.find(([re]) => re.test(path));
  try {
    body = r ? await r[1](path.match(r[0]).groups || {}, new URLSearchParams(query))
      : h("p", { class: "empty" }, "That page does not exist.");
  } catch (e) {
    body = h("div", { class: "empty" }, h("p", {}, e.message), h("button", { type: "button", class: "btn", onclick: () => render() }, "Try again"));
  }
  if (mine !== seq) return;
  const top = keep ? main.scrollTop : back ? scrolls.get(url) || 0 : 0;
  fill(main, ...[body].flat(Infinity).filter(Boolean));
  main.scrollTop = top;
  back = false;
  here = url;
  views.markPlaying();
  const section = "/" + path.split("/")[1].replace(/^(album|artist|playlist)$/, "$1s");
  document.querySelectorAll("#nav a:not(.brand), #tabs a").forEach(a => {
    const at = a.getAttribute("href").slice(1);
    if (at === section || at === path) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
}
let back = false;
addEventListener("popstate", () => { back = true; setTimeout(() => { back = false; }, 300); });
addEventListener("hashchange", () => render());

const item = (href, name, label) => h("a", { href: `#${href}` }, icon(name), h("span", {}, label));
const lists = h("div", { class: "lists" });
document.getElementById("nav").append(
  h("a", { href: "#/", class: "brand", "aria-label": "Clanker's Liner Notes home" }, h("img", { src: "/icon.svg", alt: "", width: 26, height: 26 }), h("span", {}, "Clanker's Liner Notes")),
  item("/search", "search", "Search"), item("/", "home", "Home"), item("/albums", "albums", "Albums"),
  item("/artists", "artists", "Artists"), item("/songs", "songs", "Songs"),
  h("div", { class: "navhead" }, item("/playlists", "playlist", "Playlists")), lists,
  h("span", { class: "grow" }), item("/settings", "gear", "Settings"));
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
on("playlists", () => { drawLists(); if (/^#\/playlist/.test(location.hash)) render({ keep: true }); });
on("online", () => document.body.classList.toggle("offline", !store.online));

// Refresh the visible page when its data changes behind it.
let wasRunning = false, timer;
const soon = ms => { clearTimeout(timer); timer = setTimeout(() => render({ keep: true }), ms); };
on("scan", () => {
  const running = store.scan.running;
  if (wasRunning && !running && !/^#\/(settings|search)/.test(location.hash)) soon(100);
  wasRunning = running;
});
on("enriched", e => { if (location.hash === `#/${e.kind}/${e.id}`) soon(300);
  views.refreshRelated(e); });
