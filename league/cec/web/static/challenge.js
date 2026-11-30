// The challenge (#/challenge): the user plays a league player. The page
// never computes chess rules: it picks from the server's legal list, and the
// server checks the move again. No evaluation and no engine line is shown.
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
    root.innerHTML = `<section class="panel" data-testid="challenge-screen"><h2>${C.title}</h2>
      <div id="ch-setup"></div>
      <div id="ch-game" hidden>
        <div class="ch-grid">
          <div><div class="row ch-head"><strong id="ch-names"></strong></div>
            <div class="boardbox panel"><div id="ch-board"></div></div>
            <div id="ch-promo" class="row" hidden data-testid="ch-promo"></div></div>
          <div class="ch-side">
            <p id="ch-status" data-testid="ch-status"></p>
            <div class="row" id="ch-actions"></div>
            <div class="moves" id="ch-moves" data-testid="ch-moves"></div>
          </div>
        </div>
      </div></section>`;
    this.board = new Board(root.querySelector("#ch-board"), { label: C.title });
    this.board.svg.addEventListener("click", (ev) => this.click(ev));
    window.__cecState.challenge = null;
    this.poll();
  }

  leave() {
    this.gone = true;
    clearTimeout(this.timer);
  }

  onMessage(msg) {
    if (msg.type === "players" && (!this.state || !this.state.id)) this.renderSetup();
  }

  async poll() {
    if (this.gone) return;
    try {
      const response = await fetch(`/api/challenge?token=${encodeURIComponent(this.token || "")}`, { cache: "no-store" });
      this.state = await response.json();
      this.render();
    } catch (e) { /* next time */ }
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
      if (out && out.token) {
        this.token = out.token;
        try { sessionStorage.setItem("cec-challenge", out.token); } catch (e) { /* ignore */ }
        clearTimeout(this.timer);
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
    if (this.board.fen !== s.fen) {
      this.selected = null;
      this.board.selected = null;
      this.board.marks = [];
      this.board.set(s.fen, last, s.check, true);
    }
    const you = KO.challenge[mine === "w" ? "white" : "black"];
    this.root.querySelector("#ch-names").textContent = `${you}: 나 · ${mine === "w" ? C.black : C.white}: ${opponent.name}`;
    let status = "";
    if (s.outcome) {
      status = `${C.over}: ${C.result[s.outcome]} (${C.ending[s.termination] || s.termination || ""})`;
    } else if (!s.owner) {
      status = `${C.busy} ${C.viewer}`;
    } else if (s.turn === "user") {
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

  click(ev) {
    const s = this.state;
    if (!s || !s.owner || s.turn !== "user" || this.sending) return;
    const square = this.board.squareAt(ev.clientX, ev.clientY);
    if (!square) return;
    const legal = s.legal || [];
    if (this.selected) {
      const options = legal.filter((m) => m.slice(0, 2) === this.selected && m.slice(2, 4) === square);
      if (options.length === 1) { this.send(options[0]); return; }
      if (options.length > 1) { this.choosePromotion(options); return; }
    }
    const from = legal.filter((m) => m.slice(0, 2) === square);
    this.selected = from.length ? square : null;
    this.board.selected = this.selected;
    this.board.marks = [...new Set(from.map((m) => m.slice(2, 4)))];
    this.board.draw();
  }

  choosePromotion(options) {
    const box = this.root.querySelector("#ch-promo");
    const names = { q: "퀸", r: "룩", b: "비숍", n: "나이트" };
    box.innerHTML = `${C.promote} ` + options.map((m) => `<button data-move="${m}">${names[m[4]] || m[4]}</button>`).join("");
    box.hidden = false;
    box.querySelectorAll("button").forEach((b) => { b.onclick = () => { box.hidden = true; this.send(b.dataset.move); }; });
  }

  async send(uci) {
    this.sending = true;
    this.selected = null;
    this.board.selected = null;
    this.board.marks = [];
    this.board.draw();
    const out = await this.post("move", { token: this.token, uci });
    this.sending = false;
    if (out && out.type === "error") this.root.querySelector("#ch-status").textContent = out.text || C.error;
    clearTimeout(this.timer);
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
