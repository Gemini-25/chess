// The page shell: router, top bar, notices, connection and the shared state.
import { KO, esc } from "./ko.js";
import { Net } from "./net.js";
import { LiveScreen } from "./live.js";
import { MultiScreen } from "./multi.js";
import { StandingsScreen } from "./standings.js";
import { ReplayScreen } from "./replay.js";
import { ControlScreen } from "./control.js";
import { ConnectScreen } from "./connect.js";
import { PlayerScreen } from "./player.js";
import { ChallengeScreen } from "./challenge.js";

const SCREENS = {
  live: LiveScreen, multi: MultiScreen, standings: StandingsScreen, replay: ReplayScreen,
  player: PlayerScreen, challenge: ChallengeScreen, control: ControlScreen, connect: ConnectScreen,
};
const shared = { state: null, focus: null, hello: null, transport: "ws", players: [], source: null };
window.__cecState = { screen: null, gid: null, phase: null, card: null, transport: "ws", clock: null };
if (new URLSearchParams(location.search).get("trace") === "1") window.__cecTrace = [];

let current = null;
const net = new Net(dispatch, (status) => {
  shared.transport = status;
  window.__cecState.transport = status;
  document.getElementById("transport").textContent = KO.connection[status] || status;
});

function dispatch(msg) {
  if (msg.type === "hello") shared.hello = msg;
  if (msg.type === "state") { shared.state = msg; renderTop(); }
  if (msg.type === "focus") shared.focus = msg;
  if (msg.type === "notice" && !msg.snapshot) toast(msg);
  if (current && current.onMessage) current.onMessage(msg);
}

function renderTop() {
  const s = shared.state;
  if (!s) return;
  const round = s.round || {};
  document.getElementById("round-label").textContent = round.label
    ? `${round.label} / ${round.count}` : (s.source || "");
  const clock = document.getElementById("clock");
  clock.textContent = KO.clock[s.clock] || s.clock;
  clock.dataset.clock = s.clock;
  document.getElementById("mode").textContent = KO.mode[s.mode] || s.mode;
  window.__cecState.clock = s.clock;
  window.__cecState.roundIndex = round.index;
}

function renderTabs(active) {
  const nav = document.getElementById("tabs");
  nav.innerHTML = "";
  for (const key of Object.keys(SCREENS)) {
    const a = document.createElement("a");
    a.href = `#/${key}`;
    a.textContent = KO.tabs[key];
    a.dataset.testid = `tab-${key}`;
    if (key === active) a.className = "on";
    nav.appendChild(a);
  }
}

function route() {
  const hash = location.hash.replace(/^#\/?/, "");
  const [head, ...rest] = hash.split("/");
  const [name, query] = (head || "live").split("?");
  const key = SCREENS[name] ? name : "live";
  const args = rest.length ? rest : (query ? [`?${query}`] : []);
  // An answer still on its way to the old screen must not write into the
  // new one (they share <main>): screens check `gone` after each await.
  if (current) {
    current.gone = true;
    if (current.leave) current.leave();
  }
  const main = document.getElementById("screen");
  main.innerHTML = "";
  window.__cecState.screen = key;
  window.__cecState.gid = null;
  window.__cecState.card = null;
  current = new SCREENS[key](main, net, shared, args);
  renderTabs(key);
  window.scrollTo(0, 0);
}

// -- notices --

function toast(msg) {
  // A commentary line of the game the live screen shows is already there.
  if (msg.kind === "comment" && window.__cecState.screen === "live" && msg.gid === window.__cecState.gid) return;
  const box = document.getElementById("toasts");
  const el = document.createElement(msg.gid ? "a" : "div");
  el.className = "toast";
  el.dataset.testid = "notice";
  if (msg.gid) el.href = msg.kind === "highlight" ? `#/replay/${msg.gid}?ply=${msg.ply || 0}` : `#/live/${msg.gid}`;
  el.textContent = msg.text;
  box.prepend(el);
  while (box.children.length > 3) box.lastChild.remove();
  setTimeout(() => el.remove(), 6000);
}

// -- the QR panel and the phone note --

async function qrPanel() {
  // Until the first phone came in, a small panel with the phone address
  // and its QR code sits in a corner of the PC screen.
  try {
    if (!["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)) return;
    let closed = false;
    try { closed = sessionStorage.getItem("cec-qr-closed") === "1"; } catch (e) { closed = false; }
    if (closed) return;
    const info = await (await fetch("/api/connect")).json();
    const panel = document.getElementById("qr-panel");
    if (info.phones > 0 || !info.addresses.length) {
      panel.hidden = true;
      document.body.classList.remove("qr-open");
      return;
    }
    const card = document.querySelector("[data-testid=start-card]");
    const onConnect = window.__cecState.screen === "connect";
    if ((card && !card.hidden) || onConnect || window.innerWidth < 900) {
      panel.hidden = true;
      document.body.classList.remove("qr-open");
      setTimeout(qrPanel, 3000);
      return;
    }
    panel.innerHTML = `<div>${KO.qrPanel}</div><img alt="QR" src="/api/qr.svg?addr=0">` +
      `<div class="pv">${esc(info.addresses[0])}</div><button id="qr-close">${KO.close}</button>`;
    panel.hidden = false;
    document.body.classList.add("qr-open");
    document.getElementById("qr-close").onclick = () => {
      panel.hidden = true;
      document.body.classList.remove("qr-open");
      try { sessionStorage.setItem("cec-qr-closed", "1"); } catch (e) { /* ignore */ }
    };
    setTimeout(qrPanel, 10000);
  } catch (e) { /* the panel is optional */ }
}

function phoneNote() {
  if (window.isSecureContext) {
    if (navigator.wakeLock) navigator.wakeLock.request("screen").catch(() => {});
    return;
  }
  let shown = false;
  try { shown = localStorage.getItem("cec-phone-note") === "1"; } catch (e) { shown = false; }
  if (shown) return;
  const note = document.getElementById("note");
  note.innerHTML = `${KO.phoneNote} <button id="note-close">${KO.close}</button>`;
  note.hidden = false;
  // The note sits over the page bottom: the page gets room below, so no
  // button (the replay's 재생) stays under it.
  const room = () => { document.body.style.paddingBottom = note.hidden ? "" : `${note.offsetHeight + 24}px`; };
  room();
  window.addEventListener("resize", room);
  document.getElementById("note-close").onclick = () => {
    note.hidden = true;
    room();
    try { localStorage.setItem("cec-phone-note", "1"); } catch (e) { /* ignore */ }
  };
}

async function loadPlayers() {
  try {
    const data = await (await fetch("/api/players")).json();
    shared.players = data.players || [];
    if (current && current.onMessage) current.onMessage({ type: "players" });
  } catch (e) {
    setTimeout(loadPlayers, 2000);
  }
}

window.addEventListener("hashchange", route);
route();
net.start();
net.subscribe(["notices"]);
loadPlayers();
qrPanel();
phoneNote();
