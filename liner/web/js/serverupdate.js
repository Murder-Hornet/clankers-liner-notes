// The server's own version: a reminder in the side bar, and the part of Settings about versions.
import { act, on, store } from "./api.js";
import { inApp } from "./here.js";
import { btn, confirm, fill, h, iconBtn, toast } from "./ui.js";
import { startUpdate, update as appUpdate, updateLabel } from "./update.js";

const WEEK = 7 * 864e5;
const roomy = matchMedia("(min-width: 1000px)");
const PHASES = { checking: "Asking GitHub…", downloading: "Downloading the new version…", installing: "Installing. The server restarts in a moment, and this page comes back by itself." };
let box = null, section = null;

async function install() {
  const u = store.update;
  if (await confirm(`Update the server to ${u.latest}?`, "The music stops, and the server is away for up to a few minutes. If the new version does not start, the present one is put back. Your library, playlists and settings stay as they are.", "Update")) act("update/install");
}

const later = () => JSON.parse(localStorage.getItem("server-update-later") || "{}");

function draw() {
  box?.remove();
  box = null;
  const u = store.update;
  if (!u) return;
  const busy = u.phase && u.phase !== "checking", put = later();
  if (!busy && !u.error && (!u.available || (put.version === u.latest && Date.now() - put.at < WEEK))) return;
  if (u.error && !u.available) return;
  box = h("div", { class: "update server", role: "status" },
    h("b", {}, busy ? "Updating the server" : u.error ? "The server update did not work" : "Server update available"),
    h("small", {}, busy ? PHASES[u.phase] : u.error || `The server runs ${u.version}. Version ${u.latest} is on GitHub.`),
    !busy && (u.obstacle ? h("a", { class: "btn", href: "#/settings" }, "Details") : btn(u.error ? "Try again" : "Update server", install)),
    !busy && iconBtn("close", "Remind me in a week", () => { localStorage.setItem("server-update-later", JSON.stringify({ version: u.latest, at: Date.now() })); store.update = { ...u, error: null }; draw(); }));
  if (roomy.matches) document.querySelector("#nav > .grow").after(box); else document.body.append(box);
}

const when = t => {
  const d = new Date(t * 1000), today = d.toDateString() === new Date().toDateString();
  return `${today ? "today" : d.toLocaleDateString([], { day: "numeric", month: "short" })} at ${d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
};

function told() {  // once, after the server came back
  const r = store.update?.result;
  if (!r || sessionStorage.getItem("update-told") === String(r.at) || Date.now() / 1000 - r.at > 3600) return;
  sessionStorage.setItem("update-told", String(r.at));
  toast(r.ok ? `The server was updated to ${r.version}` : `Version ${r.version} did not start on this server, so the previous version was put back.`, { bad: !r.ok, ms: 9000 });
}

/** Why there is nothing to install, also when the numbers differ. */
function current(mine) {
  const offer = store.hello?.desktop?.version || store.hello?.version;
  if (!offer || mine === offer) return "Up to date. Same version as the server.";
  return window.desktopApp.build === store.hello?.desktop?.build
    ? "Up to date. Only the server has changed since this version, so there is nothing to install here."
    : "Newer than the app your server offers, so there is nothing to install here.";
}

export function versions(toggle, players) {
  const root = h("section", { class: "versions-info" });
  const line = (name, version, note, ...more) => h("div", { class: "line" }, h("span", { class: "grow" }, h("b", {}, name), h("small", { class: "dim" }, note)), h("span", { class: "v" }, version), more);
  const show = () => {
    const u = store.update || {}, mine = window.desktopApp?.version, app = appUpdate(), busy = !!u.phase;
    fill(root, h("h2", {}, "Versions and updates"),
      line("Server", u.version || store.hello?.version || "", `On ${store.hello?.name || "this server"}. ${busy ? PHASES[u.phase] : u.available ? `Version ${u.latest} is available.` : u.checked ? `Up to date, as of ${when(u.checked)}.` : "Not checked yet."}`),
      u.error && h("p", { class: "bad", role: "status" }, u.error),
      u.available && u.obstacle && h("p", { class: "dim" }, u.obstacle),
      h("div", { class: "row" },
        u.available && !u.obstacle && btn(`Update server to ${u.latest}`, install, { cls: "main" }),
        btn("Check for server updates", async () => {
          const r = await act("update/check");
          if (r) toast(r.available ? `Version ${r.latest} is available` : `The server is up to date (${r.version})`);
        })),
      toggle("Look for server updates once a day", "Asks GitHub which version is the newest. Nothing about you or your music is sent.", u.daily !== false, v => act("update/daily", { on: v })),
      inApp && line("Desktop app on this computer", mine || "Older than 1.14", app ? `Version ${app.to} is available from your server.` : mine ? current(mine) : "Checking…"),
      inApp && app && h("div", { class: "row" }, btn(updateLabel(), startUpdate)),
      !inApp && h("p", { class: "dim" }, "You are using a browser, which always shows the version of the server. In the desktop app, its own version appears here."),
      players.map(p => line(`Player: ${p.name}`, p.version || "Older than 1.21", p.version === (store.hello?.version) ? "Same version as the server." : "Differs from the server. To update it, run the install command under Other devices on it again.")));
    for (const b of root.querySelectorAll(".row .btn")) b.disabled = busy;
  };
  section = { root, show };
  show();
  return root;
}

const changed = () => { draw(); told(); if (section?.root.isConnected) section.show(); };
on("update", changed);
on("online", changed);
addEventListener("desktopapp", changed);
roomy.addEventListener("change", draw);
