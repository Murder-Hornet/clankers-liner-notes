// Server connection and the one shared copy of player state.
import { toast } from "./ui.js";

export async function api(path, body) {
  let r;
  try {
    r = await fetch(`/api/${path}`, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  } catch {
    throw new Error("The server is not responding.");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `The server answered ${r.status}.`);
  return data;
}

// For user actions: failures are shown, not thrown.
export async function act(path, body = {}) {
  try {
    return await api(path, body);
  } catch (e) {
    toast(e.message, { bad: true });
    return null;
  }
}

export const store = { player: null, scan: null, receiver: null, effects: null, hello: null, update: null, online: false, at: 0 };
const listeners = {};
export const on = (name, fn) => (listeners[name] ||= []).push(fn);
export const fire = (name, data) => (listeners[name] || []).forEach(fn => fn(data));

export const current = () => store.player?.queue?.[store.player.index] || null;
export const position = () => {
  const p = store.player;
  if (!p) return 0;
  const t = p.state === "playing" && p.stream ? p.position + (performance.now() - store.at) / 1000 : p.position;
  return Math.min(t, current()?.duration || t);
};

export function setPlayer(p) {
  const before = current()?.qid;
  store.player = { ...store.player, ...p };
  store.at = performance.now();
  fire("player", { trackChanged: before !== current()?.qid, queueChanged: "queue" in p });
}

export function setReceiver(r) { store.receiver = r; fire("receiver"); }

let retry = 500;
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws${location.pathname === "/display" ? "?view=display" : ""}`);
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.hello) {
      if (store.hello && store.hello.version !== m.hello.version) location.reload();
      store.hello = m.hello;
      store.update = m.update;
      store.online = true;
      retry = 500;
      fire("online");
    }
    if (m.update && !m.hello) { store.update = m.update; fire("update"); }
    if (m.scan) { store.scan = m.scan; fire("scan"); }
    if (m.player) setPlayer(m.player);
    if ("receiver" in m) setReceiver(m.receiver);
    if (m.effects) { store.effects = m.effects; fire("effects", m.effects_by); }
    if (m.display) { store.display = m.display; fire("display"); }
    if (m.playlists) fire("playlists");
    if (m.stacks) fire("stacks");
    if (m.enriched) fire("enriched", m.enriched);
  };
  ws.onclose = () => {
    if (store.online) { store.online = false; fire("online"); }
    setTimeout(connect, retry);
    retry = Math.min(8000, retry * 2);
  };
}
// Phones suspend background tabs; reconnect promptly on return.
document.addEventListener("visibilitychange", () => { if (!document.hidden) retry = 500; });
connect();
