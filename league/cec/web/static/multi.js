// The multi-board screen: one small board per match of the round (the game
// on air or next), with both players, the match score, the game number,
// the phase, the referee bar and the kind of the last commentary line.
// The director's match has a frame. A board opens the game's live screen.
import { KO, esc, pawns, score } from "./ko.js";
import { Board } from "./board.js";

function matchOf(gid) {
  return (gid || "").replace(/\/g\d+$/, "");
}

export class MultiScreen {
  constructor(root, net, shared) {
    this.root = root;
    this.net = net;
    this.shared = shared;
    this.cells = new Map();
    this.focus = shared.focus ? shared.focus.gid : null;
    root.innerHTML = `<section data-testid="multi-screen"><div class="row"><h2>${KO.multi.title}</h2>
      <span class="muted" id="multi-round"></span></div><div class="multi" id="multi"></div></section>`;
    this.grid = root.querySelector("#multi");
    net.subscribe(["multi"]);
  }

  leave() { this.net.unsubscribe(["multi"]); }

  onMessage(msg) {
    if (msg.type === "multi") { this.last = msg; this.renderAll(msg); }
    else if (msg.type === "players" && this.last) this.renderAll(this.snapshotNow());
    else if (msg.type === "board") this.onBoard(msg);
    else if (msg.type === "phase") this.onPhase(msg);
    else if (msg.type === "focus") { this.focus = msg.gid; this.markFocus(); }
  }

  snapshotNow() {
    return Object.assign({}, this.last, { boards: [...this.cells.values()].map((s) => s.entry), focus: this.focus });
  }

  players() {
    const map = {};
    for (const p of this.shared.players || []) map[p.key] = p;
    return map;
  }

  renderAll(msg) {
    this.grid.innerHTML = "";
    this.cells.clear();
    if (msg.focus) this.focus = msg.focus;
    this.root.querySelector("#multi-round").textContent = msg.round ? `${msg.round}라운드` : "";
    if (!msg.boards.length) {
      this.grid.innerHTML = `<p class="muted">${KO.multi.empty}</p>`;
      return;
    }
    for (const entry of msg.boards) this.addCell(entry);
    this.markFocus();
  }

  addCell(entry) {
    const players = this.players();
    const cell = document.createElement("a");
    cell.className = "cell panel";
    cell.dataset.testid = "multi-cell";
    cell.dataset.match = entry.match;
    const [a, b] = entry.players;
    cell.innerHTML = `<div class="cell-head"><span>${KO.boardShort(entry.division, entry.board)}</span>
        <span class="muted c-game"></span></div>
      <div class="cell-names"><span>${esc((players[a] || {}).name || a)}</span>
        <strong class="c-score"></strong><span>${esc((players[b] || {}).name || b)}</span></div>
      <div class="c-board"></div>
      <div class="evalbar thin"><div class="c-eval" style="width:50%"></div></div>
      <div class="cell-foot"><span class="c-phase"></span><span class="c-comment tag"></span></div>`;
    this.grid.appendChild(cell);
    const board = new Board(cell.querySelector(".c-board"), { coords: false });
    const state = { entry, board, cell };
    this.cells.set(entry.match, state);
    this.fill(state);
  }

  fill(state) {
    const { entry, board, cell } = state;
    const players = this.players();
    cell.href = entry.gid ? `#/live/${entry.gid}` : "#/multi";
    cell.dataset.gid = entry.gid || "";
    cell.querySelector(".c-game").textContent = KO.gameNo(entry.game_no);
    cell.querySelector(".c-score").textContent = `${score(entry.score[0])} : ${score(entry.score[1])}`;
    const white = (players[entry.white] || {}).name || entry.white;
    cell.title = `${KO.gameNo(entry.game_no)}: ${white} (백)`;
    let phase = KO.gamePhase[entry.phase] || entry.phase;
    if (entry.phase === "live") phase = KO.plies(entry.ply);
    cell.querySelector(".c-phase").textContent = phase;
    cell.querySelector(".c-phase").dataset.phase = entry.phase;
    const tag = cell.querySelector(".c-comment");
    tag.textContent = entry.comment ? (KO.commentKind[entry.comment] || entry.comment) : "";
    tag.hidden = !entry.comment;
    let cp = entry.ref_cp ?? 0;
    if (entry.ref_mate !== null && entry.ref_mate !== undefined) cp = entry.ref_mate > 0 ? 600 : -600;
    cp = Math.max(-600, Math.min(600, cp));
    cell.querySelector(".c-eval").style.width = `${50 + cp / 12}%`;
    cell.querySelector(".evalbar").title = `${KO.referee} ${pawns(entry.ref_cp, entry.ref_mate)}`;
    board.set(entry.fen, entry.last, !!entry.check, false);
  }

  onBoard(msg) {
    const state = this.cells.get(matchOf(msg.gid));
    if (!state || state.entry.gid !== msg.gid) return;
    Object.assign(state.entry, { ply: msg.ply, fen: msg.fen, last: msg.uci, check: msg.check, ref_cp: msg.ref_cp,
      ref_mate: msg.ref_mate });
    if (msg.comment) state.entry.comment = msg.comment;
    this.fill(state);
  }

  onPhase(msg) {
    const state = this.cells.get(matchOf(msg.gid));
    if (!state) return;
    const h = msg.header;
    if (state.entry.gid !== msg.gid) {
      // The match's next game came on: a fresh board from its opening.
      Object.assign(state.entry, { gid: msg.gid, game_no: h.game_no, white: h.white.key, black: h.black.key,
        fen: h.opening.fen, last: null, check: false, ply: 0, ref_cp: null, ref_mate: null, comment: null });
    }
    state.entry.phase = msg.phase;
    if (h.result && msg.phase === "postgame") {
      const points = { "1-0": [1, 0], "0-1": [0, 1] }[h.result.result] || [0.5, 0.5];
      const [first] = state.entry.players;
      const firstIsWhite = h.white.key === first;
      state.entry.score = [state.entry.score[0] + (firstIsWhite ? points[0] : points[1]),
        state.entry.score[1] + (firstIsWhite ? points[1] : points[0])];
    }
    this.fill(state);
  }

  markFocus() {
    for (const [key, state] of this.cells) {
      state.cell.classList.toggle("focus", !!this.focus && matchOf(this.focus) === key);
    }
  }
}
