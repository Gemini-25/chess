// The replay: games whose broadcast is over (filter by round, player and
// commentary kind), and one game with the live screen's parts. Arrow keys,
// swipes and buttons move by one ply; a comment or the graph jumps to its
// ply. Autoplay uses the broadcast's pauses and fills the reading line as
// the live screen does; any move picked stops it.
import { KO, esc } from "./ko.js";
import { GameView } from "./gameview.js";

const SPEEDS = [1, 2, 4];

function parseArgs(args) {
  const text = (args || []).join("/");
  const [path, query] = text.split("?");
  return { gid: path ? decodeURIComponent(path) : null, params: new URLSearchParams(query || "") };
}

export class ReplayScreen {
  constructor(root, net, shared, args) {
    this.root = root;
    this.net = net;
    this.shared = shared;
    const { gid, params } = parseArgs(args);
    this.timers = [];
    this.playing = false;
    this.speed = 1;
    this.onKey = (ev) => this.key(ev);
    if (gid) this.openGame(gid, Number(params.get("ply") || "-1"));
    else this.openList(params);
  }

  leave() {
    this.stop();
    document.removeEventListener("keydown", this.onKey);
  }

  onMessage(msg) {
    if (msg.type === "players" && this.listParams) this.openList(this.listParams);
  }

  // -- the list --

  async openList(params) {
    this.listParams = params;
    const filters = { round: params.get("round") || "", player: params.get("player") || "", kind: params.get("kind") || "" };
    const players = this.shared.players || [];
    const rounds = ((this.shared.state || {}).round || {}).count || 0;
    const option = (value, text, current) => `<option value="${esc(value)}"${value === current ? " selected" : ""}>${esc(text)}</option>`;
    const R = KO.replay;
    this.root.innerHTML = `<section data-testid="replay-list"><h2>${R.title}</h2>
      <div class="row filters">
        <label>${R.filterRound} <select id="f-round">${option("", R.all, filters.round)}${
          Array.from({ length: rounds }, (_, i) => option(String(i + 1), `${i + 1}라운드`, filters.round)).join("")}</select></label>
        <label>${R.filterPlayer} <select id="f-player">${option("", R.all, filters.player)}${
          players.map((p) => option(p.key, p.name, filters.player)).join("")}</select></label>
        <label>${R.filterKind} <select id="f-kind">${option("", R.all, filters.kind)}${
          Object.entries(KO.commentKind).map(([k, v]) => option(k, v, filters.kind)).join("")}</select></label>
      </div><div id="r-list" class="list"></div></section>`;
    for (const id of ["f-round", "f-player", "f-kind"]) {
      this.root.querySelector(`#${id}`).onchange = () => {
        const q = new URLSearchParams();
        for (const [key, el] of [["round", "f-round"], ["player", "f-player"], ["kind", "f-kind"]]) {
          const value = this.root.querySelector(`#${el}`).value;
          if (value) q.set(key, value);
        }
        location.hash = `#/replay${q.toString() ? "?" + q.toString() : ""}`;
      };
    }
    let data = { games: [] };
    try {
      const q = new URLSearchParams(filters);
      data = await (await fetch(`/api/games?${q.toString()}`)).json();
    } catch (e) { /* keep empty */ }
    if (this.gone || this.listParams !== params) return;
    const names = {};
    for (const p of players) names[p.key] = p.name;
    const box = this.root.querySelector("#r-list");
    if (!data.games.length) { box.innerHTML = `<p class="muted">${R.empty}</p>`; return; }
    box.innerHTML = data.games.map((g) => `<a class="item panel" data-testid="replay-item" href="#/replay/${g.gid}">
      <div><strong>${g.round}라운드 · ${KO.board(g.division, g.board, g.game_no)}</strong></div>
      <div>${esc(names[g.white] || g.white)} ${KO.versus} ${esc(names[g.black] || g.black)} ·
        <strong>${KO.resultShort[g.result] || g.result}</strong> <span class="muted">${esc(KO.termination[g.termination] || g.termination)} · ${R.plyOf(g.plies)}</span></div>
      <div class="tags">${g.kinds.filter((k) => !["game_start", "result", "book_end"].includes(k))
        .map((k) => `<span class="tag">${esc(KO.commentKind[k] || k)}</span>`).join("")}</div></a>`).join("");
  }

  // -- one game --

  async openGame(gid, ply) {
    this.root.innerHTML = `<div class="row"><a class="button" href="#/replay" data-testid="replay-back">${KO.replay.back}</a></div>
      <div id="r-game"></div>`;
    this.view = new GameView(this.root.querySelector("#r-game"), { replay: true, onPick: (p) => { this.stop(); this.go(p); } });
    const R = KO.replay;
    this.view.extra.innerHTML = `<div class="panel controls" data-testid="replay-controls">
      <div class="row">
        <button data-act="first" title="${R.first}" aria-label="${R.first}">⏮</button>
        <button data-act="prev" title="${R.prev}" aria-label="${R.prev}">◀</button>
        <button data-act="play" class="primary" data-testid="replay-play">${R.play}</button>
        <button data-act="next" title="${R.next}" aria-label="${R.next}">▶</button>
        <button data-act="last" title="${R.last}" aria-label="${R.last}">⏭</button>
      </div>
      <div class="row"><span>${R.speed}</span>${SPEEDS.map((s) => `<button data-speed="${s}" class="${s === 1 ? "on" : ""}">${s}배</button>`).join("")}
        <span class="muted" id="r-ply" data-testid="replay-ply"></span></div></div>`;
    this.view.extra.addEventListener("click", (ev) => {
      const b = ev.target.closest("button");
      if (!b) return;
      if (b.dataset.speed) {
        this.speed = Number(b.dataset.speed);
        this.view.extra.querySelectorAll("[data-speed]").forEach((x) => x.classList.toggle("on", x === b));
        if (this.playing) { this.stop(); this.play(); }
        return;
      }
      const act = b.dataset.act;
      if (act === "play") { if (this.playing) this.stop(); else this.play(); return; }
      this.stop();
      const n = this.view.game ? this.view.game.moves.length : 0;
      const to = { first: 0, prev: this.view.ply - 1, next: this.view.ply + 1, last: n }[act];
      this.go(to);
    });
    document.addEventListener("keydown", this.onKey);
    this.swipe(this.view.$(".boardbox"));
    let response;
    try {
      response = await fetch(`/api/game?gid=${encodeURIComponent(gid)}`);
    } catch (e) { response = null; }
    if (this.gone) return;
    if (!response || !response.ok) { this.view.clear(KO.notFound); return; }
    const msg = await response.json();
    if (this.gone) return;
    if (msg.phase !== "done") { location.hash = `#/live/${gid}`; return; }
    this.view.setGame({ header: msg.header, phase: msg.phase, moves: msg.moves, lines: msg.lines || {},
      comments: msg.comments || [], events: msg.events || [], card: null });
    this.pauses = msg.pauses || [];
    window.__cecState.gid = gid;
    window.__cecState.phase = "done";
    this.go(ply >= 0 ? ply : 0);
  }

  go(ply) {
    const game = this.view.game;
    if (!game) return;
    this.view.ply = Math.max(0, Math.min(game.moves.length, ply));
    this.view.think = [];
    this.view.render({ animate: true });
    const label = this.root.querySelector("#r-ply");
    if (label) label.textContent = this.view.ply ? KO.replay.plyOf(this.view.ply) : KO.replay.start;
  }

  key(ev) {
    if (!this.view || !this.view.game || ev.target.closest("input, select, textarea")) return;
    const moves = { ArrowLeft: -1, ArrowRight: 1 };
    if (ev.key in moves) { this.stop(); this.go(this.view.ply + moves[ev.key]); ev.preventDefault(); }
    else if (ev.key === "Home") { this.stop(); this.go(0); }
    else if (ev.key === "End") { this.stop(); this.go(this.view.game.moves.length); }
    else if (ev.key === " ") { if (this.playing) this.stop(); else this.play(); ev.preventDefault(); }
  }

  swipe(el) {
    let x0 = null;
    el.addEventListener("touchstart", (ev) => { x0 = ev.touches[0].clientX; }, { passive: true });
    el.addEventListener("touchend", (ev) => {
      if (x0 === null) return;
      const dx = ev.changedTouches[0].clientX - x0;
      x0 = null;
      if (Math.abs(dx) < 40) return;
      this.stop();
      this.go(this.view.ply + (dx < 0 ? 1 : -1));
    }, { passive: true });
  }

  // -- autoplay with the broadcast's pauses --

  play() {
    const game = this.view.game;
    if (!game) return;
    if (this.view.ply >= game.moves.length) this.go(0);
    this.playing = true;
    const button = this.view.extra.querySelector("[data-act=play]");
    if (button) button.textContent = KO.replay.stop;
    this.step();
  }

  stop() {
    this.playing = false;
    for (const t of this.timers) clearTimeout(t);
    this.timers = [];
    const button = this.view && this.view.extra.querySelector("[data-act=play]");
    if (button) button.textContent = KO.replay.play;
    if (this.view && this.view.think.length) { this.view.think = []; this.view.renderPlayers(); }
  }

  step() {
    const game = this.view.game;
    const ply = this.view.ply;
    if (!this.playing || ply >= game.moves.length) { this.stop(); return; }
    const pause = (this.pauses[ply] || 2000) / this.speed;
    const move = game.moves[ply];
    const lines = (game.lines[String(ply + 1)] || []).slice(0, -1);
    const total = move.nodes || 0;
    if (total > 0 && !move.book) {
      lines.forEach((line, i) => {
        const at = 0.9 * pause * Math.min(total, line.nodes || 0) / total;
        this.timers.push(setTimeout(() => { this.view.think[i] = line; this.view.renderPlayers(); }, at));
      });
    }
    this.timers.push(setTimeout(() => {
      if (!this.playing) return;
      this.go(ply + 1);
      this.step();
    }, pause));
  }
}
