// "Support this artist": straight to where the money reaches them. The server finds the links.
import { act, api, on } from "./api.js";
import { btn, dialog, fill, h, icon } from "./ui.js";

const WHAT = { own: "The link you set", patronage: "Back their work directly", store: "Merch and music from the artist", bandcamp: "Buy music and merch",
  crowdfunding: "Fund their projects", site: "News, tours and more" };
const known = new Map();
const load = (id, again) => {
  if (again || !known.has(id)) known.set(id, api(`artists/${id}/support`).catch(() => { known.delete(id); return null; }));
  return known.get(id);
};
const out = (x, cls, ...inside) => h("a", { class: cls, href: x.url, target: "_blank", rel: "noopener noreferrer", title: x.host }, inside);
const face = () => [icon("heart"), h("span", {}, "Support this artist")];

function choose(s) {
  const d = dialog(`Support ${s.name}`, h("div", { class: "picks" }, s.links.map(x => out(x, "pick", icon(x.kind === "site" ? "links" : "heart"),
    h("span", {}, h("b", {}, x.name), h("small", {}, `${WHAT[x.kind]} · ${x.host}`)))),
  h("p", { class: "row" }, h("button", { type: "button", class: "textbtn", onclick: () => { d.close(); changeSupport(s.id); } }, "Change support link"))));
}

/** Empty until links are known, and again when there are none. */
export function supportButton(id) {
  const box = h("div", { class: "support", "data-support": id });
  draw(box, id);
  return box;
}
async function draw(box, id, again) {
  const s = await load(id, again);
  if (!s?.links.length) known.delete(id); // may still be looked up, so ask again next time
  fill(box, ...(!s?.links.length ? [] : [s.links.length === 1 ? out(s.links[0], "btn", face()) : h("button", { type: "button", class: "btn", onclick: () => choose(s) }, face())]));
}
on("enriched", e => {
  if (e.kind !== "support") return;
  known.delete(e.id);
  document.querySelectorAll(`[data-support="${e.id}"]`).forEach(box => draw(box, e.id));
});

export async function changeSupport(id) {
  const s = await load(id, true);
  if (!s) return;
  const input = h("input", { type: "text", inputmode: "url", value: s.own || "", maxlength: "400", "aria-label": "Web address", placeholder: "https://www.patreon.com/…" });
  const save = async url => { if (await act(`artists/${id}/support`, { url })) d.close(); };
  const d = dialog(`Support link for ${s.name}`, h("form", { class: "askform", onsubmit: e => { e.preventDefault(); if (input.value.trim()) save(input.value.trim()); } },
    h("p", { class: "dim" }, "This link comes first on the button, ahead of the ones found online."), input,
    h("div", { class: "row end" }, s.own && btn("Remove my link", () => save("")), h("button", { class: "btn main", type: "submit" }, "Save"))));
  input.focus();
}
