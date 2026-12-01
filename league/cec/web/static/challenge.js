// The challenge (#/challenge): the user plays a league player. The page
// never computes chess rules: it picks from the server's legal list, and the
// server checks the move again. No evaluation and no engine line is shown.
//
// Moving: tap a piece, then a square (tap-tap), or drag the piece (pointer
// events: the mouse on a PC, a finger on a phone). While the user may move,
// the board takes touches itself (touch-action: none), so dragging a piece
// does not scroll the page; other screens and the engine's turn scroll as
// usual. A drop on a square the legal list does not allow, or off the
// board, puts the piece back.
import { KO, esc, familyName, styleTag } from "./ko.js";
import { Board } from "./board.js";

const C = KO.challenge;
const POLL_MS = 700;

export class ChallengeScreen {
  constructor(root, net, shared) {
    this.root = root;
    this.net = net;
    this.shared = shared;
    this.token = null;
    try { this.token = sessionStorage.getItem("cec-challenge"); } catch (e) { this.token = null; }
    this.state = null;
    this.selected = null;
    this.promotion = null;
    this.timer = null;
    this.gone = false;
    this.sending = false;
    this.drag = null;
    this.noteTimer = null;
    this.pollSeq = 0;
    this.gameId = null;
    root.innerHTML = `<section class="panel" data-testid="challenge-screen"><h2>${C.title}</h2>
      <div id="ch-setup"></div>
      <div id="ch-game" hidden>
        <div class="ch-grid">
          <div><div class="row ch-head"><strong id="ch-names"></strong></div>
            <div class="boardbox panel ch-boardbox"><div id="ch-board"></div>
              <div id="ch-promo" class="row" role="group" hidden data-testid="ch-promo"></div>
              <p id="ch-note" class="warnish" aria-live="polite" data-testid="ch-note"></p></div></div>
          <div class="ch-side">
            <p id="ch-status" data-testid="ch-status"></p>
            <div class="row" id="ch-actions"></div>
            <div class="moves" id="ch-moves" data-testid="ch-moves"></div>
          </div>
        </div>
      </div></section>`;
    this.board = new Board(root.querySelector("#ch-board"), { label: C.title });
    const svg = this.board.svg;
    svg.addEventListener("pointerdown", (ev) => this.down(ev));
    svg.addEventListener("pointermove", (ev) => this.over(ev));
    svg.addEventListener("pointerup", (ev) => this.up(ev));
    svg.addEventListener("pointercancel", (ev) => this.cancel(ev));
    svg.addEventListener("lostpointercapture", (ev) => this.cancel(ev));
    svg.addEventListener("contextmenu", (ev) => { if (this.canPlay()) ev.preventDefault(); });
    window.__cecState.challenge = null;
    this.poll();
  }

  leave() {
    this.gone = true;
    clearTimeout(this.timer);
    clearTimeout(this.noteTimer);
  }

  onMessage(msg) {
    if (msg.type === "players" && (!this.state || !this.state.id)) this.renderSetup();
  }

  async poll() {
    // One poll at a time: a newer call (after a move) makes an older answer
    // still on its way stale, so it neither draws nor schedules.
    if (this.gone) return;
    clearTimeout(this.timer);
    const seq = ++this.pollSeq;
    try {
      const response = await fetch(`/api/challenge?token=${encodeURIComponent(this.token || "")}`, { cache: "no-store" });
      const state = await response.json();
      if (seq !== this.pollSeq || this.gone) return;
      this.state = state;
      this.render();
    } catch (e) { /* next time */ }
    if (seq !== this.pollSeq || this.gone) return;
    this.timer = setTimeout(() => this.poll(), POLL_MS);
  }

  async post(action, body) {
    try {
      const response = await fetch(`/api/challenge/${action}`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      return await response.json();
    } catch (e) {
      return { type: "error", code: "network" };
    }
  }

  players() {
    const map = {};
    for (const p of this.shared.players || []) map[p.key] = p;
    return map;
  }

  render() {
    const s = this.state || {};
    const shown = s.id && (s.active || s.owner);
    window.__cecState.challenge = shown ? { id: s.id, owner: s.owner, turn: s.turn, plies: (s.moves || []).length,
      outcome: s.outcome, legal: (s.legal || []).length } : null;
    const setup = this.root.querySelector("#ch-setup");
    const game = this.root.querySelector("#ch-game");
    if (!shown) {
      // No challenge, or a finished one of another screen: a new one.
      game.hidden = true;
      setup.hidden = false;
      if (!setup.dataset.ready) this.renderSetup();
      return;
    }
    setup.hidden = true;
    setup.dataset.ready = "";
    game.hidden = false;
    this.renderGame(s);
  }

  renderSetup() {
    const setup = this.root.querySelector("#ch-setup");
    const players = (this.shared.players || []).slice().sort((a, b) => a.division - b.division || a.name.localeCompare(b.name));
    if (!players.length) { setup.innerHTML = `<p class="muted">${KO.loading || ""}</p>`; return; }
    const busy = this.state && this.state.active && !this.state.owner;
    setup.dataset.ready = "1";
    setup.innerHTML = `<p>${C.intro}</p>
      ${busy ? `<p class="warn" data-testid="ch-busy">${C.busy}</p>` : ""}
      <div class="row"><label>${C.opponent} <select id="ch-player" data-testid="ch-player">${players.map((p) =>
        `<option value="${esc(p.key)}">${esc(p.name)} (${esc(familyName(p.family))}, ${esc(styleTag(p.personality))})</option>`).join("")}</select></label></div>
      <div class="row" role="group" aria-label="${C.colour}" style="margin-top:8px">${C.colour}
        ${[["w", C.white], ["b", C.black], ["random", C.random]].map(([v, t], i) =>
          `<button type="button" data-colour="${v}" data-testid="ch-colour-${v}" aria-pressed="${i === 2}"${i === 2 ? ' class="on"' : ""}>${t}</button>`).join("")}</div>
      <p style="margin-top:10px"><button class="primary" id="ch-start" data-testid="ch-start"${busy ? " disabled" : ""}>${C.start}</button></p>
      <p id="ch-error" class="warn"></p>`;
    setup.querySelectorAll("button[data-colour]").forEach((b) => {
      b.onclick = () => setup.querySelectorAll("button[data-colour]").forEach((x) => {
        x.classList.toggle("on", x === b);
        x.setAttribute("aria-pressed", String(x === b));
      });
    });
    setup.querySelector("#ch-start").onclick = async () => {
      const player = setup.querySelector("#ch-player").value;
      const colour = setup.querySelector("button[data-colour].on").dataset.colour;
      const out = await this.post("start", { player, color: colour });
      if (this.gone) return;
      if (out && out.token) {
        this.token = out.token;
        try { sessionStorage.setItem("cec-challenge", out.token); } catch (e) { /* ignore */ }
        this.poll();
      } else {
        setup.querySelector("#ch-error").textContent = (out && out.text) || C.error;
      }
    };
  }

  renderGame(s) {
    const players = this.players();
    const opponent = players[s.player] || { name: s.player };
    const mine = s.user_color;
    this.board.setFlipped(mine === "b");
    const last = s.moves.length ? s.moves[s.moves.length - 1] : null;
    if (s.id !== this.gameId) {
      // Another challenge (a new one, or the watched one of another screen).
      this.gameId = s.id;
      this.sending = false;
      this.board.placed = null;
    }
    if (this.board.fen !== s.fen) {
      // The server took the move (a poll may come before the POST's answer).
      this.sending = false;
      this.drag = null;
      this.selected = null;
      this.board.selected = null;
      this.board.marks = [];
      this.root.querySelector("#ch-promo").hidden = true;
      // A dropped piece is already on its square: no slide from the start square.
      const dropped = this.board.placed && last && last.slice(0, 4) === this.board.placed.from + this.board.placed.to;
      this.board.set(s.fen, last, s.check, !dropped);
      this.trace();
    }
    if (s.outcome && (this.selected || this.drag || this.sending)) {
      // Ended on the server's side (or from another tab): nothing to finish here.
      this.sending = false;
      this.drag = null;
      this.hidePromotion();
      this.select(null);
    }
    this.board.svg.classList.toggle("play", Boolean(s.owner && s.turn === "user" && !s.outcome));
    const you = KO.challenge[mine === "w" ? "white" : "black"];
    this.root.querySelector("#ch-names").textContent = `${you}: 나 · ${mine === "w" ? C.black : C.white}: ${opponent.name}`;
    let status = "";
    if (s.outcome) {
      status = `${C.over}: ${C.result[s.outcome]} (${C.ending[s.termination] || s.termination || ""})`;
    } else if (!s.owner) {
      status = `${C.busy} ${C.viewer}`;
    } else if (s.turn === "user" && !this.sending) {
      status = C.yourMove;
    } else {
      status = C.thinking(opponent.name);
    }
    this.root.querySelector("#ch-status").textContent = status;
    const actions = this.root.querySelector("#ch-actions");
    const key = `${s.id}|${s.outcome}|${s.owner}`;
    if (actions.dataset.key !== key) {
      actions.dataset.key = key;
      if (s.outcome && s.owner) {
        actions.innerHTML = `<button id="ch-pgn" data-testid="ch-pgn">${C.pgn}</button>
          <button id="ch-again" class="primary" data-testid="ch-again">${C.again}</button>`;
        actions.querySelector("#ch-pgn").onclick = () => this.download(s, opponent);
        actions.querySelector("#ch-again").onclick = () => {
          this.token = null;
          try { sessionStorage.removeItem("cec-challenge"); } catch (e) { /* ignore */ }
          this.state = { active: false };
          this.render();
        };
      } else if (s.owner) {
        actions.innerHTML = `<button id="ch-resign" data-testid="ch-resign">${C.resign}</button>`;
        actions.querySelector("#ch-resign").onclick = async () => {
          if (!window.confirm(C.confirmResign)) return;
          await this.post("resign", { token: this.token });
        };
      } else {
        actions.innerHTML = "";
      }
    }
    const moves = this.root.querySelector("#ch-moves");
    const text = s.san.map((m, i) => (i % 2 === 0 ? `${i / 2 + 1}. ` : "") + m).join(" ");
    if (moves.textContent !== text) moves.textContent = text;
  }

  canPlay() {
    const s = this.state;
    return Boolean(s && s.owner && s.turn === "user" && !s.outcome && !this.sending);
  }

  targets(from) {
    return (this.state.legal || []).filter((m) => m.slice(0, 2) === from);
  }

  select(square) {
    this.selected = square;
    this.board.selected = square;
    this.board.marks = square ? [...new Set(this.targets(square).map((m) => m.slice(2, 4)))] : [];
    this.board.draw();
    this.trace();
  }

  down(ev) {
    // (A new press replaces a drag whose release never came.)
    if (!ev.isPrimary || ev.button > 0 || !this.canPlay()) return;
    const square = this.board.squareAt(ev.clientX, ev.clientY);
    if (!square) return;
    ev.preventDefault();
    this.hidePromotion();
    if (this.selected && this.selected !== square) {
      // The second tap of tap-tap.
      const options = this.targets(this.selected).filter((m) => m.slice(2, 4) === square);
      if (options.length) { this.play(options, false); return; }
    }
    if (!this.targets(square).length) { this.select(null); return; }
    const again = this.selected === square;
    this.select(square);
    this.drag = { id: ev.pointerId, from: square, x: ev.clientX, y: ev.clientY, moved: false, again,
      touch: ev.pointerType !== "mouse" };
    try { this.board.svg.setPointerCapture(ev.pointerId); } catch (e) { /* the pointer is gone */ }
  }

  over(ev) {
    const d = this.drag;
    if (!d || ev.pointerId !== d.id) return;
    if (!d.moved) {
      // A finger shakes a little on a tap: a drag starts past a few pixels.
      if (Math.hypot(ev.clientX - d.x, ev.clientY - d.y) < (d.touch ? 8 : 4)) return;
      if (!this.board.lift(d.from, d.touch)) { this.drag = null; return; }
      d.moved = true;
    }
    ev.preventDefault();
    d.over = this.board.follow(ev.clientX, ev.clientY);
    this.trace();
  }

  up(ev) {
    const d = this.drag;
    if (!d || ev.pointerId !== d.id) return;
    this.drag = null;
    if (!d.moved) {
      // A tap: a second tap on the picked piece puts it down.
      if (d.again) this.select(null);
      return;
    }
    if (!this.canPlay()) {
      // The game moved on under the drag (it ended, or another tab moved).
      this.select(null);
      return;
    }
    const to = this.board.squareAt(ev.clientX, ev.clientY);
    const options = to ? this.targets(d.from).filter((m) => m.slice(2, 4) === to) : [];
    if (options.length) { this.play(options, true); return; }
    // Not a legal square, or off the board: the piece goes back.
    if (!to) { this.select(null); return; }
    this.select(d.from);
    if (to !== d.from) this.note(C.illegalDrop);
  }

  cancel(ev) {
    const d = this.drag;
    if (!d || ev.pointerId !== d.id) return;
    this.drag = null;
    if (d.moved) this.select(d.from);
  }

  play(options, dropped) {
    if (dropped) this.board.placed = { from: options[0].slice(0, 2), to: options[0].slice(2, 4) };
    if (options.length > 1) { this.choosePromotion(options, dropped); return; }
    this.send(options[0]);
  }

  choosePromotion(options, dropped) {
    const box = this.root.querySelector("#ch-promo");
    const names = { q: "퀸", r: "룩", b: "비숍", n: "나이트" };
    box.setAttribute("aria-label", C.promote);
    box.innerHTML = `<span class="ch-promo-title">${C.promote}</span>` + options.map((m) =>
      `<button data-move="${m}" data-testid="ch-promo-${m[4]}">${names[m[4]] || m[4]}</button>`).join("") +
      `<button data-cancel="1" data-testid="ch-promo-cancel">${C.cancel}</button>`;
    box.hidden = false;
    if (dropped) { this.board.marks = []; this.board.draw(); }
    box.querySelectorAll("button[data-move]").forEach((b) => { b.onclick = () => { box.hidden = true; this.send(b.dataset.move); }; });
    box.querySelector("button[data-cancel]").onclick = () => { this.hidePromotion(); this.select(null); };
    box.querySelector("button").focus({ preventScroll: true });
    this.trace();
  }

  hidePromotion() {
    const box = this.root.querySelector("#ch-promo");
    if (box.hidden) return;
    box.hidden = true;
    if (this.board.placed && !this.sending) { this.board.placed = null; this.board.draw(); }
  }

  note(text) {
    const el = this.root.querySelector("#ch-note");
    el.textContent = text;
    clearTimeout(this.noteTimer);
    this.noteTimer = setTimeout(() => { el.textContent = ""; }, 2500);
  }

  trace() {
    // For the browser checks (10.1): what the board shows, no chess rules.
    window.__cecState.challengeUi = { selected: this.selected, dragging: Boolean(this.board.lifted),
      over: (this.drag && this.drag.over) || null, targets: this.board.marks.length,
      placed: this.board.placed, promo: !this.root.querySelector("#ch-promo").hidden };
  }

  async send(uci) {
    this.sending = true;
    this.selected = null;
    this.board.selected = null;
    this.board.marks = [];
    this.board.draw();
    this.trace();
    const opponent = this.players()[this.state.player] || { name: this.state.player };
    this.root.querySelector("#ch-status").textContent = C.thinking(opponent.name);
    const out = await this.post("move", { token: this.token, uci });
    if (this.gone) return;
    if (out && out.type === "error") {
      // Refused: the piece goes back and the reason shows on the board (the
      // status line is rewritten by the next poll).
      this.sending = false;
      this.board.placed = null;
      this.board.draw();
      this.note(out.text || C.error);
    }
    // Taken: still "sending" until a poll shows the server's new position,
    // so a press on the old position (its legal list) is not sent.
    this.poll();
  }

  download(s, opponent) {
    // The PGN from the server's SAN list (no rules here).
    const white = s.user_color === "w" ? "나" : opponent.name;
    const black = s.user_color === "w" ? opponent.name : "나";
    const result = s.result || "*";
    const moves = s.san.map((m, i) => (i % 2 === 0 ? `${i / 2 + 1}. ` : "") + m).join(" ");
    const text = `[Event "체스 엔진 챔피언십 도전"]\n[Site "로컬"]\n[White "${white}"]\n[Black "${black}"]\n` +
      `[Result "${result}"]\n[Termination "${s.termination || ""}"]\n\n${moves} ${result}\n`;
    const blob = new Blob([text], { type: "application/x-chess-pgn" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `challenge-${s.id}.pgn`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }
}
