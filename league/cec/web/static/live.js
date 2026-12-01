// The live screen: the game the director follows (or the one the user
// picked, #/live/<gid>), with the round's intro and outro cards and the
// game's pre- and post-game cards. Before the league starts: the start card.
import { KO, esc, familyName, score } from "./ko.js";
import { GameView, playerLine } from "./gameview.js";

export function standingsMini(standings, players) {
  if (!standings || !standings.divisions) return "";
  return standings.divisions.map((d) => `<div class="mini-table"><strong>${esc(d.name)}</strong><ol>` +
    d.rows.slice(0, 6).map((r) => `<li class="zone-${r.zone || "none"}">${r.rank}. ${esc((players[r.key] || {}).name || r.key)} ` +
      `<span class="muted">${score(r.points)}점 · Elo ${r.elo}</span></li>`).join("") + "</ol></div>").join("");
}

export class LiveScreen {
  constructor(root, net, shared, args) {
    this.root = root;
    this.net = net;
    this.shared = shared;
    this.pinned = args && args[0] ? decodeURIComponent(args.join("/")) : null;
    this.gid = null;
    this.round = null;
    this.standings = null;
    this.control = false;
    this.root.innerHTML = `<section id="start" class="panel card" hidden data-testid="start-card"></section>
      <div id="live-view" hidden></div>`;
    this.view = new GameView(this.root.querySelector("#live-view"));
    this.view.tools.innerHTML = `<button id="auto" hidden data-testid="auto-direct">${KO.autoDirect}</button>`;
    this.view.extra.innerHTML = `<div class="panel"><h2>${KO.gamesOfRound}</h2><div class="games" id="games" data-testid="games"></div></div>`;
    this.root.querySelector("#auto").onclick = () => { location.hash = "#/live"; };
    this.net.subscribe(["state", "round", "standings"]);
    this.loadSource();
    this.update();
  }

  async loadSource() {
    try {
      const data = await (await fetch(`/api/state?token=${this.net.token || ""}`)).json();
      if (this.gone) return;
      this.shared.source = data.source;
      this.control = data.control;
      if (data.focus) this.shared.focus = data.focus;
      this.follow();
      this.update();
    } catch (e) { /* the WebSocket brings the rest */ }
  }

  leave() {
    this.net.unsubscribe(["round", "standings"].concat(this.gid ? [`live:${this.gid}`] : []));
  }

  follow() {
    const fast = this.shared.state && this.shared.state.mode === "fast";
    // Fast mode has no director: the game of the last highlight, if any.
    const wanted = this.pinned || (fast ? this.fastGid : (this.shared.focus && this.shared.focus.gid)) || this.firstGame();
    if (wanted === this.gid) return;
    if (this.gid) this.net.unsubscribe([`live:${this.gid}`]);
    this.gid = wanted;
    this.view.game = null;
    window.__cecState.gid = wanted;
    window.__cecState.since = Date.now();
    if (wanted) this.net.subscribe([`live:${wanted}`]);
    this.renderGames();  // the highlight follows the game on screen
    this.update();
  }

  firstGame() {
    if (!this.round) return null;
    for (const match of this.round.matches) {
      const game = match.games.find((g) => g.phase !== "done") || match.games[match.games.length - 1];
      if (game) return game.gid;
    }
    return null;
  }

  onMessage(msg) {
    switch (msg.type) {
      case "state": if (!this.pinned && this.round) this.follow(); this.update(); return;
      case "hello": this.control = msg.control; this.update(); return;
      case "focus": if (!this.pinned) this.follow(); this.update(); return;
      case "notice": if (msg.kind === "highlight" && msg.gid) { this.fastGid = msg.gid; this.follow(); } return;
      case "round": this.round = msg; this.renderGames(); if (!this.gid) this.follow(); this.update(); return;
      case "standings": this.standings = msg; this.update(); return;
      case "players": this.renderGames(); this.update(); return;
      default: break;
    }
    if (msg.gid !== this.gid) return;
    if (msg.type === "game") {
      this.view.setGame({ header: msg.header, phase: msg.phase, moves: msg.moves, lines: msg.lines || {},
        comments: msg.comments || [], events: msg.events || [], card: msg.card });
      this.update();
    } else if (msg.type === "error" && msg.code === "not_found") {
      this.view.clear(KO.notFound);
      this.update();
    } else if (msg.type === "move") {
      const game = this.view.game;
      if (!game) return;
      if (msg.ply <= game.moves.length) return;
      if (msg.ply > game.moves.length + 1) { this.net.resubscribe([`live:${this.gid}`]); return; }
      this.view.addMove(msg);
      if (window.__cecTrace) {
        requestAnimationFrame(() => window.__cecTrace.push({ gid: this.gid, ply: msg.ply, due: msg.due, t: msg.t, drawn: Date.now() }));
      }
    } else if (msg.type === "think") {
      this.view.addThink(msg);
    } else if (msg.type === "comment") {
      this.view.addComment(msg);
    } else if (msg.type === "phase") {
      this.view.setPhase(msg);
      this.update();
    }
  }

  // -- what is on screen --

  cardKind() {
    const state = this.shared.state;
    if (!state) return null;
    if (state.clock === "idle") return "start";
    const phase = (state.round || {}).phase;
    if (phase === "finished") return "finished";
    const game = this.view.game;
    if (!this.pinned) {
      if (phase === "intro") return "intro";
      if (phase === "outro") return "outro";
      if (state.clock === "waiting" && (!game || game.phase === "done")) return "waiting";
    }
    if (game && (game.phase === "pregame" || game.phase === "postgame") && game.card) return game.phase;
    if (!this.gid && state.clock === "waiting") return "waiting";
    return null;
  }

  update() {
    const state = this.shared.state;
    const start = this.root.querySelector("#start");
    const live = this.root.querySelector("#live-view");
    const kind = this.cardKind();
    window.__cecState.card = kind;
    window.__cecState.phase = this.view.game ? this.view.game.phase : null;
    window.__cecState.roundPhase = state && state.round ? state.round.phase : null;
    if (kind === "start" || (kind === "waiting" && !this.round)) {
      start.hidden = false;
      live.hidden = true;
      this.renderStart(state);
      return;
    }
    start.hidden = true;
    live.hidden = false;
    this.root.querySelector("#auto").hidden = !this.pinned;
    const focus = this.shared.focus;
    const fast = state && state.mode === "fast";
    this.view.$(".gv-reason").textContent = this.pinned ? KO.pinned : fast ? KO.fastNote
      : (focus && focus.gid === this.gid && focus.reason ? `${KO.following} · ${focus.reason}` : "");
    if (!this.view.game && !this.gid) this.view.clear(KO.noGame);
    const players = this.playerMap();
    if (kind === "intro") this.view.setCard(null, this.introHtml(players));
    else if (kind === "outro" || kind === "finished" || kind === "waiting") this.view.setCard(null, this.outroHtml(kind, players));
    else if (this.view.game) this.view.setCard(kind ? this.view.game.card : null);
    else this.view.setCard(null);
  }

  playerMap() {
    const map = {};
    for (const p of this.shared.players || []) map[p.key] = p;
    return map;
  }

  introHtml(players) {
    const round = this.round;
    if (!round) return "";
    const rows = round.matches.map((m) => {
      const [a, b] = m.players;
      const stakes = m.stakes ? ` <span class="warnish">${m.stakes.reasons.map((s) => KO.stakes[s] || s).join(", ")}</span>` : "";
      const first = this.gid && this.gid.startsWith(m.key + "/") ? ` <span class="pill">${KO.intro.first}</span>` : "";
      return `<li>${KO.boardShort(m.division, m.board)} · ${esc((players[a] || {}).name || a)} ${KO.versus} ` +
        `${esc((players[b] || {}).name || b)}${stakes}${first}</li>`;
    }).join("");
    return `<div class="card-box" data-card="intro"><h3>${esc(KO.intro.title(round.label))}</h3>
      <p>${KO.intro.text}</p><ol class="plain">${rows}</ol></div>`;
  }

  outroHtml(kind, players) {
    const label = this.round ? this.round.label : "";
    const title = kind === "finished" ? KO.finishedText : kind === "waiting" ? KO.waitingText : KO.outro.title(label);
    const scope = this.standings ? `<p class="muted">${esc(this.standings.scope)}</p>` : "";
    return `<div class="card-box" data-card="${kind}"><h3>${esc(title)}</h3>${scope}
      ${standingsMini(this.standings, players)}</div>`;
  }

  renderStart(state) {
    const start = this.root.querySelector("#start");
    const source = this.shared.source;
    const competition = source && source.competitions[0];
    const players = competition ? competition.divisions.reduce((n, d) => n + d.size, 0) : 0;
    const divisions = competition ? competition.divisions.length : 0;
    const rounds = competition ? competition.rounds : 0;
    const waiting = state && state.clock === "waiting";
    const local = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
    start.innerHTML = `
      <h2>${esc((source && source.label) || KO.startCardTitle)}</h2>
      <p>${esc(KO.startCardText(players, divisions, rounds))}</p>
      ${local ? '<p><img alt="QR" src="/api/qr.svg?addr=0" data-testid="start-qr"></p><p class="big" id="start-addr"></p>' : ""}
      <p class="muted">${waiting ? KO.waitingText : KO.notStarted}</p>
      ${this.control && !waiting ? `<button class="primary" id="start-btn" data-testid="start-button">${KO.startButton}</button>` : ""}`;
    const button = start.querySelector("#start-btn");
    if (button) button.onclick = () => this.net.control("start");
    if (local) {
      fetch("/api/connect").then((r) => r.json()).then((info) => {
        const el = start.querySelector("#start-addr");
        if (el && info.addresses.length) el.textContent = info.addresses[0];
      }).catch(() => {});
    }
  }

  renderGames() {
    const box = this.root.querySelector("#games");
    if (!box || !this.round) return;
    const players = this.playerMap();
    box.innerHTML = "";
    for (const match of this.round.matches) {
      for (const game of match.games) {
        const a = document.createElement("a");
        a.className = `gamelink${game.gid === this.gid ? " on" : ""}`;
        a.href = `#/live/${game.gid}`;
        a.dataset.testid = "game-button";
        a.innerHTML = `${KO.board(match.division, match.board, game.game_no)} · ` +
          `${esc((players[game.white] || {}).name || game.white)} ${KO.versus} ${esc((players[game.black] || {}).name || game.black)} ` +
          `<span class="muted">${KO.gamePhase[game.phase] || game.phase}</span>`;
        box.appendChild(a);
      }
    }
  }
}

export { playerLine, familyName };
