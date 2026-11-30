// One game on screen: the board with its cards, both players' panels, the
// referee bar, the evaluation graph, the commentary and the moves. The live
// screen and the replay share it. The page draws what the server sent (FEN,
// moves, lines, comments); it never computes chess rules.
import { KO, familyName, pawns, bigNumber, esc, styleTag, score } from "./ko.js";
import { Board } from "./board.js";
import { Graph } from "./graph.js";

const EVENT_KINDS = new Set(["blunder", "sacrifice", "reversal", "brilliancy", "dream", "budget_crisis",
  "plan_change", "upset", "giant_kill", "rival_meet", "succession"]);
const MAX_COMMENTS = 50;

export function sideToMove(game, ply) {
  const fen = ply > 0 ? game.moves[ply - 1].fen : game.header.opening.fen;
  return ((fen || "").split(" ")[1] || "w");
}

export function playerLine(player, elo) {
  if (!player) return "";
  const awakened = player.awakened ? ` <span class="pill awake" data-testid="awakened">${KO.awakened} ${player.stage}</span>` : "";
  return `<span class="name">${esc(player.name)}</span> <span class="muted">${esc(familyName(player.family))} · ` +
    `${esc(styleTag(player.personality))}${elo !== undefined ? ` · Elo ${elo}` : ""}</span>${awakened}`;
}

function recentHtml(list) {
  if (!list || !list.length) return `<span class="muted">${KO.pre.noRecent}</span>`;
  return list.map((r) => `<span class="rc rc-${r}">${KO.recentLetter[r]}</span>`).join("");
}

export class GameView {
  constructor(root, { replay = false, onPick = null } = {}) {
    this.root = root;
    this.replay = replay;
    this.onPick = onPick;
    this.game = null;
    this.ply = 0;
    this.think = [];
    this.previewTimer = null;
    this.flashTimer = null;
    root.innerHTML = `
      <section class="gv" data-testid="game-view">
        <div class="panel gv-info">
          <div class="row"><strong class="gv-title" data-testid="game-title"></strong>
            <span class="pill subtle gv-phase" data-testid="game-phase"></span></div>
          <div class="gv-reason muted" data-testid="reason"></div>
          <div class="gv-result" data-testid="game-result"></div>
          <div class="muted gv-opening"></div>
          <div class="gv-tools row"></div>
        </div>
        <div class="gv-left">
          <div class="gv-player" data-slot="top"></div>
          <div class="boardbox panel">
            <div class="gv-board"></div>
            <div class="gv-overlay" hidden data-testid="card"></div>
            <div class="gv-flash" hidden data-testid="flash"></div>
          </div>
          <div class="gv-player" data-slot="bottom"></div>
          <div class="evalbar" title="${KO.referee}"><div class="gv-evalfill" style="width:50%"></div></div>
          <div class="row muted gv-evaltext" data-testid="eval"></div>
          <div class="gv-graph"></div>
          <div class="muted small-note">${KO.graphLegend}</div>
        </div>
        <div class="gv-right">
          <div class="panel"><h2>${KO.comments}</h2><ol class="gv-comments" data-testid="comments"></ol></div>
          <div class="panel"><h2>${KO.moves}</h2><div class="moves gv-moves" data-testid="moves"></div></div>
          <div class="gv-extra"></div>
        </div>
      </section>`;
    this.$ = (sel) => root.querySelector(sel);
    this.board = new Board(this.$(".gv-board"));
    this.graph = new Graph(this.$(".gv-graph"), (ply) => this.pick(ply));
    this.$(".gv-moves").addEventListener("click", (ev) => {
      const el = ev.target.closest("[data-ply]");
      if (el) this.pick(Number(el.dataset.ply));
    });
    this.$(".gv-comments").addEventListener("click", (ev) => {
      const el = ev.target.closest("[data-ply]");
      if (el && this.replay) this.pick(Number(el.dataset.ply));
    });
  }

  get tools() { return this.$(".gv-tools"); }
  get extra() { return this.$(".gv-extra"); }

  pick(ply) {
    if (!this.game) return;
    if (this.onPick) { this.onPick(Math.min(ply, this.game.moves.length)); return; }
    this.preview(ply);
  }

  // Live: show an earlier position for a moment.
  preview(ply) {
    const game = this.game;
    if (!game || ply < 0 || ply > game.moves.length) return;
    const move = ply > 0 ? game.moves[ply - 1] : null;
    this.board.set(move ? move.fen : game.header.opening.fen, move ? move.move : null, false, false);
    clearTimeout(this.previewTimer);
    this.previewTimer = setTimeout(() => { this.previewTimer = null; this.render(); }, 3000);
  }

  setGame(game) {
    this.game = game;
    this.ply = game.moves.length;
    this.think = [];
    const next = (game.lines || {})[String(this.ply + 1)];
    if (next && !this.replay) this.think = next.slice();
    this.render({ fresh: true });
  }

  clear(text) {
    this.game = null;
    this.$(".gv-title").textContent = text || "";
    for (const sel of [".gv-phase", ".gv-result", ".gv-opening", ".gv-reason", ".gv-evaltext"]) this.$(sel).textContent = "";
    this.$(".gv-comments").innerHTML = "";
    this.$(".gv-moves").innerHTML = "";
    this.$("[data-slot=top]").innerHTML = "";
    this.$("[data-slot=bottom]").innerHTML = "";
    this.board.set(null, null, false, false);
    this.graph.draw([], 0, [], null);
    this.setCard(null);
  }

  // -- live updates --

  addMove(msg) {
    const game = this.game;
    if (!game || msg.ply !== game.moves.length + 1) return false;
    game.moves.push({
      ply: msg.ply, side: msg.side, move: msg.uci, san: msg.san, fen: msg.fen, ref_cp: msg.ref.cp,
      ref_mate: msg.ref.mate, ref_best: msg.ref.best, best_short: msg.best_short, score_cp: msg.own.cp,
      score_mate: msg.own.mate, white_cp: msg.wcp, black_cp: msg.bcp, depth: msg.depth, nodes: msg.nodes,
      pv: msg.pv, pv_short: msg.pv_short, remaining: msg.remaining, book: msg.book, realnodes: msg.realnodes,
      loss_cp: msg.loss, info: msg.info || {},
    });
    game.lines[String(msg.ply)] = msg.lines || [];
    this.ply = game.moves.length;
    this.think = [];
    clearTimeout(this.previewTimer);
    this.previewTimer = null;
    this.render({ animate: true });
    return true;
  }

  addThink(msg) {
    if (!this.game || msg.ply !== this.game.moves.length + 1) return;
    this.think[msg.line] = { depth: msg.depth, score_cp: msg.cp, score_mate: msg.mate, nodes: msg.nodes, pv: msg.pv,
      pv_short: msg.pv_short };
    this.renderPlayers();
  }

  addComment(msg) {
    if (!this.game) return;
    this.game.comments.push({ kind: msg.kind, ply: msg.ply, side: msg.side, text: msg.text, level: msg.level });
    this.renderComments();
    this.renderGraph();
    this.flash(msg.text, msg.level);
  }

  flash(text, level) {
    const el = this.$(".gv-flash");
    if (!this.$(".gv-overlay").hidden) return;  // a card is up: the list has the line
    el.textContent = text;
    el.className = `gv-flash${level === "big" ? " big" : ""}`;
    el.hidden = false;
    clearTimeout(this.flashTimer);
    this.flashTimer = setTimeout(() => { el.hidden = true; }, 4500);
  }

  setPhase(msg) {
    if (!this.game) return;
    this.game.header = msg.header;
    this.game.phase = msg.phase;
    this.game.card = msg.card;
    this.render();
  }

  // -- drawing --

  render({ fresh = false, animate = false } = {}) {
    const game = this.game;
    if (!game) return;
    const h = game.header;
    const ply = this.ply;
    const last = ply > 0 ? game.moves[ply - 1] : null;
    if (!this.previewTimer) {
      const check = !!(last && last.san && /[+#]$/.test(last.san));
      this.board.set(last ? last.fen : h.opening.fen, last ? last.move : null, check, animate && !fresh);
    }
    this.$(".gv-title").textContent =
      `${KO.board(h.division, h.board, h.game_no)} · ${h.white.name} ${KO.versus} ${h.black.name}`;
    const phase = this.$(".gv-phase");
    phase.textContent = KO.gamePhase[game.phase] || game.phase;
    phase.dataset.phase = game.phase;
    const r = h.result;
    this.$(".gv-result").innerHTML = r
      ? `<strong>${esc(KO.result[r.result] || r.result)}</strong> · ${esc(KO.termination[r.termination] || r.termination)}` +
        (r.elo_change !== null && r.elo_change !== undefined ? ` · <span class="muted">${KO.post.eloChange} ${r.elo_change > 0 ? "+" : ""}${r.elo_change}</span>` : "")
      : "";
    this.$(".gv-opening").textContent =
      `${KO.opening} ${h.opening.id} · ${KO.openingScore} ${pawns(h.opening.ref_cp)}`;
    const cp = last ? last.ref_cp : h.start_ref_cp;
    const mate = last ? last.ref_mate : null;
    let fill = cp ?? 0;
    if (mate !== null && mate !== undefined) fill = mate > 0 ? 600 : -600;
    fill = Math.max(-600, Math.min(600, fill));
    this.$(".gv-evalfill").style.width = `${50 + fill / 12}%`;
    const best = last && last.best_short ? ` · ${KO.refereeBest} <span data-pv="1">${esc(last.best_short)}</span>` : "";
    this.$(".gv-evaltext").innerHTML = `${KO.referee} ${pawns(cp, mate)}${best}`;
    this.renderMoves();
    this.renderComments();
    this.renderGraph();
    this.renderPlayers();
    this.setCard(game.card && (game.phase === "pregame" || game.phase === "postgame") ? game.card : null);
  }

  renderGraph() {
    const game = this.game;
    if (!game) return;
    const marks = (game.comments || []).filter((c) => EVENT_KINDS.has(c.kind) && c.ply > 0)
      .map((c) => ({ ply: c.ply, kind: c.kind }));
    this.graph.draw(game.moves, game.header.start_ref_cp, marks, this.ply);
  }

  renderMoves() {
    const game = this.game;
    const box = this.$(".gv-moves");
    const parts = [];
    for (const m of game.moves) {
      const number = m.side === "w" ? `${Math.ceil(m.ply / 2)}. ` : (m.ply === 1 ? "1… " : "");
      parts.push(`<button class="mv${m.ply === this.ply ? " on" : ""}" data-ply="${m.ply}">${number}${esc(m.san || m.move)}</button>`);
    }
    box.innerHTML = parts.join("");
    if (!this.replay) box.scrollTop = box.scrollHeight;
    else {
      const on = box.querySelector(".mv.on");
      if (on) box.scrollTop = Math.max(0, on.offsetTop - box.offsetTop - 60);
    }
  }

  renderComments() {
    const game = this.game;
    const list = this.$(".gv-comments");
    const items = (game.comments || []).slice(-MAX_COMMENTS).reverse();
    if (!items.length) { list.innerHTML = `<li class="muted">${KO.noComments}</li>`; return; }
    list.innerHTML = items.map((c) => {
      // No "15." in front of a line that starts with "15수째" itself.
      const numbered = /^\d+수째/.test(c.text || "");
      const at = c.ply > 0 && !numbered ? `<span class="muted">${Math.ceil(c.ply / 2)}${c.side === "b" ? "…" : "."}</span> ` : "";
      const current = this.replay && c.ply === this.ply ? " on" : "";
      return `<li class="cm ${c.level === "big" ? "big" : ""}${current}" data-ply="${c.ply}" data-kind="${c.kind}">` +
        `<span class="tag">${esc(KO.commentKind[c.kind] || c.kind)}</span> ${at}${esc(c.text)}</li>`;
    }).join("");
  }

  renderPlayers() {
    const game = this.game;
    if (!game) return;
    const flipped = this.board.flipped;
    this.$("[data-slot=top]").innerHTML = this.playerHtml(flipped ? "w" : "b");
    this.$("[data-slot=bottom]").innerHTML = this.playerHtml(flipped ? "b" : "w");
  }

  playerHtml(side) {
    const game = this.game;
    const h = game.header;
    const player = side === "w" ? h.white : h.black;
    const budget = side === "w" ? h.budgets.white : h.budgets.black;
    const shown = game.moves.slice(0, this.ply);
    const own = shown.filter((m) => m.side === side);
    const last = own[own.length - 1];
    const live = game.phase === "live" || this.replay;
    const moving = live && this.ply < (this.replay ? game.moves.length : Infinity) && sideToMove(game, this.ply) === side
      && game.phase !== "postgame" && game.phase !== "pregame";
    let remaining = last ? last.remaining : budget.base;
    let reading = "";
    const think = moving ? this.think.filter(Boolean) : [];
    if (think.length) {
      const line = think[think.length - 1];
      remaining = Math.max(0, remaining - (line.nodes || 0));
      reading = `<div class="reading" data-testid="reading-${side}"><strong>${KO.reading}</strong> ${KO.depth} ${line.depth ?? "-"} · ` +
        `${KO.nodes} ${bigNumber(line.nodes)} · ${pawns(line.score_cp, line.score_mate)}</div>` +
        `<div class="pv" data-pv="1" title="${KO.shortNotation}">${esc(line.pv_short || line.pv || "")}</div>`;
    }
    const pct = budget.base ? Math.max(0, Math.min(100, (remaining / budget.base) * 100)) : 0;
    let lastLine = "";
    if (last) {
      const info = last.info || {};
      const marks = [];
      if (last.book) marks.push(KO.book);
      if (info.tilt && info.tilt !== "0") marks.push(KO.tilt);
      if (info.style === "pick") marks.push(KO.picked(info.best || "", info.bestcp ? pawns(Number(info.bestcp)) : ""));
      lastLine = `<div class="muted">${KO.lastMove} <strong>${esc(last.san || last.move)}</strong> · ${KO.depth} ${last.depth ?? "-"} · ` +
        `${KO.nodes} ${bigNumber(last.book ? last.realnodes : last.nodes)} · ${pawns(last.score_cp, last.score_mate)}` +
        `${marks.length ? " · " + esc(marks.join(", ")) : ""}</div>` +
        (reading ? "" : `<div class="pv" data-pv="1" title="${KO.shortNotation}">${esc(last.pv_short || last.pv || "")}</div>`);
      if (info.plan) {
        const target = info.plantarget && info.plantarget !== "-" ? info.plantarget.replace(/^(sq|file|wing):/, "") : "";
        const bits = [KO.plan[info.plan] || info.plan];
        if (target) bits.push(target);
        if (info.planage) bits.push(KO.planAge(Number(info.planage) + 1));
        if (info.planfit === "1") bits.push(KO.planFits);
        if (info.plancheck === "overruled") bits.push(KO.planOverruled);
        lastLine += `<div class="plan" data-testid="plan-${side}">${esc(bits.join(" · "))}</div>`;
      }
      const fam = [];
      if (info.hroot) fam.push(KO.rootCandidates(info.hsel, info.hroot));
      if (info.evalnodes && last.nodes) fam.push(KO.evalSort(Math.round((Number(info.evalnodes) / last.nodes) * 100)));
      if (info.playouts) fam.push(KO.playouts(bigNumber(info.playouts), info.treenodes ? bigNumber(info.treenodes) : ""));
      if (fam.length) lastLine += `<div class="muted">${esc(fam.join(" · "))}</div>`;
    }
    return `<div class="player${moving ? " tomove" : ""}" data-testid="player-${side}">
      <div class="pl-head"><span class="side-dot ${side}"></span>${playerLine(player, h.elo[side === "w" ? "white" : "black"])}</div>
      <div class="gauge" title="${KO.budget}"><div style="width:${pct.toFixed(1)}%"></div>
        <span class="tick" style="left:20%"></span><span class="tick" style="left:10%"></span></div>
      <div class="muted" data-testid="budget-${side}">${KO.budget} ${bigNumber(remaining)} · ${KO.budgetStart(bigNumber(budget.base), bigNumber(budget.inc))}</div>
      ${reading}${lastLine}</div>`;
  }

  // -- cards --

  setCard(card, html = null) {
    const el = this.$(".gv-overlay");
    const content = html || (card ? this.cardHtml(card) : "");
    if (!content) { el.hidden = true; el.innerHTML = ""; el.dataset.kind = ""; return; }
    el.innerHTML = content;
    el.dataset.kind = card ? card.kind : (el.dataset.kind || "");
    el.hidden = false;
    el.querySelectorAll("[data-goto]").forEach((b) => {
      b.onclick = () => this.preview(Number(b.dataset.goto));
    });
  }

  cardHtml(card) {
    const h = this.game.header;
    if (card.kind === "pregame") {
      const w = h.white, b = h.black;
      const h2h = card.h2h.games ? KO.pre.h2hText(card.h2h.games, score(card.h2h.white), score(card.h2h.black)) : KO.pre.firstMeeting;
      const first = card.first_game
        ? `<div>${KO.pre.firstGame}: ${esc(KO.result[card.first_game.result] || card.first_game.result)} ` +
          `(${esc(KO.termination[card.first_game.termination] || card.first_game.termination)})</div>` : "";
      const stakes = card.stakes ? `<div class="warnish">${KO.pre.stakes}: ${card.stakes.map((s) => KO.stakes[s] || s).join(", ")}</div>` : "";
      return `<div class="card-box" data-card="pregame"><h3>${KO.pre.title} · ${KO.gameNo(h.game_no)}</h3>
        ${card.rival ? `<div class="rival">${KO.pre.rival}</div>` : ""}
        <div class="vs"><div>${playerLine(w, h.elo.white)}<div>${recentHtml(card.recent.white)}</div></div>
          <div class="vs-mid">${KO.versus}</div>
          <div>${playerLine(b, h.elo.black)}<div>${recentHtml(card.recent.black)}</div></div></div>
        <div>${KO.pre.expected}: <strong>${card.expected[0]}% : ${card.expected[1]}%</strong></div>
        <div>${KO.pre.h2h}: ${h2h}</div>
        <div>${KO.opening} ${esc(h.opening.id)} · ${KO.openingScore} ${pawns(h.opening.ref_cp)}</div>
        <div class="muted">${KO.pre.budgets}: ${bigNumber(h.budgets.white.base)}+${bigNumber(h.budgets.white.inc)} / ` +
        `${bigNumber(h.budgets.black.base)}+${bigNumber(h.budgets.black.inc)}</div>${first}${stakes}</div>`;
    }
    if (card.kind === "postgame") {
      const r = h.result || {};
      const moves = card.decisive.length
        ? `<ol class="decisive">${card.decisive.map((d) => `<li><button class="link" data-goto="${d.ply}">` +
          `${Math.ceil(d.ply / 2)}${d.side === "w" ? "." : "…"} ${esc(d.san)}</button> ` +
          `<span class="muted">${esc(KO.post.kind[d.kind] || d.kind)} · ${pawns(d.before, d.before_mate)} → ${pawns(d.after, d.after_mate)}</span></li>`).join("")}</ol>`
        : `<p class="muted">${KO.post.noDecisive}</p>`;
      const change = card.elo_change;
      const players = card.match.players;
      const name = (key) => (key === h.white.key ? h.white.name : key === h.black.key ? h.black.name : key);
      return `<div class="card-box" data-card="postgame"><h3>${KO.post.title}</h3>
        <div class="big">${esc(KO.result[r.result] || r.result || "")}</div>
        <div>${esc(KO.termination[r.termination] || r.termination || "")}</div>
        <div>${KO.post.accuracy} <span class="muted">(${KO.post.accuracyNote})</span>:
          ${esc(h.white.name)} ${KO.post.accuracyText(card.accuracy.white)} · ${esc(h.black.name)} ${KO.post.accuracyText(card.accuracy.black)}</div>
        <div>${KO.post.decisive}</div>${moves}
        ${change !== null && change !== undefined ? `<div>${KO.post.eloChange}: ${esc(h.white.name)} ${change > 0 ? "+" : ""}${change} · ${esc(h.black.name)} ${change > 0 ? "" : "+"}${(-change).toFixed(1)}</div>` : ""}
        <div>${KO.matchScore}: ${esc(name(players[0]))} ${score(card.match.score[0])} : ${score(card.match.score[1])} ${esc(name(players[1]))}</div></div>`;
    }
    return "";
  }
}
