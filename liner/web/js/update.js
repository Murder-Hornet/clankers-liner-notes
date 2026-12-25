// Reminds people that their desktop app is older than the one this server offers. Only the part
// that is installed counts: these pages come from the server and are always current.
import { inApp } from "./here.js";
import { on, store } from "./api.js";
import { btn, dialog, h, iconBtn } from "./ui.js";

const WEEK = 7 * 864e5;
const roomy = matchMedia("(min-width: 1000px)");
let known = !!window.desktopApp, box = null, state = null;

const newer = (a, b) => {
  const x = a.split(".").map(Number), y = b.split(".").map(Number);
  for (let i = 0; i < 3; i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0);
  return false;
};

/** What to update to, or null. `build` identifies the code of the app, whatever its version is called. */
export function update() {
  const offer = store.hello?.desktop, mine = window.desktopApp;
  if (!inApp || !offer || !known) return null;
  if (!mine) return { to: offer.version }; // from before the app said which version it is
  return mine.build && mine.build !== offer.build && newer(offer.version, mine.version) ? { from: mine.version, to: offer.version } : null;
}

/** Apps from 1.17 on can do it themselves: fetch, ask for the password, install, start again. */
const able = () => !!window.desktopApp?.updates && !!window.webkit?.messageHandlers?.desktop;
export const updateLabel = () => able() ? "Update now" : "How to update";

export function startUpdate() {
  if (!able()) return showUpdate();
  if (state && state.phase !== "failed" && state.phase !== "cancelled") return;
  state = { phase: "download" };
  draw();
  window.webkit.messageHandlers.desktop.postMessage("update");
}

const PHASES = { download: "Downloading the update…", install: "Enter your password in the window that opens. The update is then installed.",
  restart: "Done. The app is starting again…", cancelled: "Cancelled. Nothing was changed." };

export function showUpdate() {
  const u = update();
  if (!u) return;
  const command = `sudo apt install ~/Downloads/liner-desktop_${u.to}_all.deb`;
  const code = h("code", { class: "command", tabindex: "0" }, command);
  const copy = btn("Copy command", () => {
    getSelection().selectAllChildren(code);
    copy.textContent = document.execCommand("copy") ? "Copied" : "Press Ctrl+C";
  });
  dialog("Update the desktop app", h("ol", { class: "steps" },
    h("li", {}, h("p", {}, `Download version ${u.to} from your server.`), h("a", { class: "btn main", href: "/download/liner-desktop.deb" }, "Download")),
    h("li", {}, h("p", {}, "Run this in a terminal. If your browser saves files somewhere else, change the folder."), code, copy),
    h("li", {}, h("p", {}, "Open the app again from your applications. It switches to the new version by itself."))));
}

function draw() {
  box?.remove();
  box = null;
  const u = update(), put = JSON.parse(localStorage.getItem("update-later") || "{}");
  if (!u || (!state && put.version === u.to && Date.now() - put.at < WEEK)) return;
  const busy = state && PHASES[state.phase] && state.phase !== "cancelled";
  box = h("div", { class: "update", role: "status" },
    h("b", {}, busy ? "Updating" : state?.phase === "failed" ? "The update did not work" : "Update available"),
    h("small", {}, state ? PHASES[state.phase] || state.message : u.from ? `This app is ${u.from}. Version ${u.to} is ready.` : `Version ${u.to} of this app is ready.`),
    !busy && btn(state ? "Try again" : updateLabel(), startUpdate),
    state?.phase === "failed" && btn("Do it by hand", showUpdate),
    !busy && iconBtn("close", "Remind me in a week", () => {
      state = null;
      localStorage.setItem("update-later", JSON.stringify({ version: u.to, at: Date.now() }));
      draw();
    }));
  if (roomy.matches) document.querySelector("#nav > .grow").after(box); else document.body.append(box);
}

if (inApp) {
  on("online", draw);
  roomy.addEventListener("change", draw);
  addEventListener("desktopupdate", e => { state = e.detail; draw(); });
  addEventListener("desktopapp", () => { known = true; draw(); });
  // Older apps never introduce themselves.
  const wait = () => setTimeout(() => { known = true; draw(); }, 4000);
  if (document.readyState === "complete") wait(); else addEventListener("load", wait);
}
