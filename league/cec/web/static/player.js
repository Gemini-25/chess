// The player screen (#/player/<key>): player items and games whose
// broadcast is over only (the server computes everything).
import { KO, esc, familyName, score, styleTag } from "./ko.js";

const P = KO.player;
const ABILITIES = ["calc", "vision", "focus", "mental", "opening", "endgame", "positional", "memory", "diligence"];
const AXES = ["aggression", "materialism", "structure", "trade", "contempt", "budget_habit"];

function radar(abilities) {
  // Nine spokes, 1..20 outwards.
  const size = 260;
  const c = size / 2;
  const r = 92;
  const point = (i, v) => {
    const a = -Math.PI / 2 + (i * 2 * Math.PI) / ABILITIES.length;
    return [c + Math.cos(a) * r * (v / 20), c + Math.sin(a) * r * (v / 20)];
  };
  const rings = [5, 10, 15, 20].map((v) => ABILITIES.map((_k, i) => point(i, v).map((x) => x.toFixed(1)).join(",")).join(" "));
  const shape = ABILITIES.map((k, i) => point(i, Number(abilities[k] || 0)).map((x) => x.toFixed(1)).join(",")).join(" ");
  const labels = ABILITIES.map((k, i) => {
    const [x, y] = point(i, 23.5);
    // Labels on the right start at the spoke, on the left end there.
    const anchor = x > c + 8 ? "start" : x < c - 8 ? "end" : "middle";
    return `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="${anchor}" dominant-baseline="middle">${esc(P.abilityNames[k])}</text>`;
  }).join("");
  return `<svg class="radar" viewBox="-90 -6 ${size + 180} ${size + 12}" role="img" aria-label="${P.abilities}">
    ${rings.map((pts) => `<polygon class="r-ring" points="${pts}"/>`).join("")}
    <polygon class="r-shape" points="${shape}"/>${labels}</svg>`;
}

function bars(personality) {
  return AXES.map((axis) => {
    const value = Number(personality[axis] || 0) / 100;
    const left = value < 0 ? 50 + (value / 2) * 50 : 50;
    const width = Math.abs(value / 2) * 50;
    return `<div class="pbar"><span>${esc(P.personalityNames[axis])}</span>
      <div class="pbar-track"><div class="pbar-fill" style="left:${left}%;width:${width}%"></div><span class="pbar-mid"></span></div>
      <span class="nowrap">${value > 0 ? "+" : ""}${value.toFixed(1)}</span></div>`;
  }).join("");
}

function trend(points) {
  if (!points || points.length < 2) return `<p class="muted">${P.none}</p>`;
  const w = 600;
  const h = 120;
  const values = points.map((p) => p.elo);
  const lo = Math.min(...values) - 10;
  const hi = Math.max(...values) + 10;
  const xy = values.map((v, i) => [(i / (values.length - 1)) * w, h - ((v - lo) / (hi - lo)) * h]);
  return `<svg class="trend" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${P.rating}">
    <polyline points="${xy.map((p) => p.map((x) => x.toFixed(1)).join(",")).join(" ")}"/></svg>
    <div class="row muted"><span>${Math.round(values[0])}</span><span style="margin-left:auto">${Math.round(values[values.length - 1])}</span></div>`;
}

function pct(v) { return `${Math.round(v * 100)}%`; }

function statValue(key, stat) {
  const v = stat.value;
  if (v === null || v === undefined) return "-";
  if (key === "phase_budget") return `${pct(v.opening)} · ${pct(v.middle)} · ${pct(v.end)}`;
  if (key === "draw" || key === "behind_share" || key === "crisis_share") return pct(v);
  return Number(v).toFixed(key === "plies" ? 0 : 2);
}

export class PlayerScreen {
  constructor(root, net, shared, args) {
    this.root = root;
    this.net = net;
    this.shared = shared;
    this.key = args && args[0] && !args[0].startsWith("?") ? decodeURIComponent(args[0]) : null;
    this.root.innerHTML = `<section class="panel" data-testid="player-screen"><div id="pl-body"></div></section>`;
    window.__cecState.player = this.key;
    this.load();
  }

  onMessage(msg) {
    if (msg.type === "players" && !this.key) this.renderList();
    // A finished game changes the page: read it again (cheap, cached).
    if (msg.type === "standings" && this.key) this.load();
  }

  async load() {
    if (!this.key) { this.renderList(); return; }
    this.net.subscribe(["standings"]);
    try {
      const response = await fetch(`/api/player?key=${encodeURIComponent(this.key)}`);
      if (this.gone) return;
      if (!response.ok) { this.root.querySelector("#pl-body").innerHTML = `<p>${P.notFound}</p>`; return; }
      const data = await response.json();
      if (this.gone) return;
      this.render(data);
    } catch (e) { /* the next standings message tries again */ }
  }

  leave() { this.net.unsubscribe(["standings"]); }

  renderList() {
    const body = this.root.querySelector("#pl-body");
    const players = (this.shared.players || []).slice().sort((a, b) => a.division - b.division || a.name.localeCompare(b.name));
    body.innerHTML = `<h2>${P.pick}</h2><div class="list">` + players.map((p) =>
      `<a class="panel item" data-testid="player-link" href="#/player/${encodeURIComponent(p.key)}">
        <strong>${esc(p.name)}</strong><span class="muted">${esc(familyName(p.family))} · ${esc(styleTag(p.personality))} · ${p.division}부</span></a>`).join("") + "</div>";
  }

  render(data) {
    const body = this.root.querySelector("#pl-body");
    const p = data.player;
    const names = {};
    for (const one of this.shared.players || []) names[one.key] = one.name;
    const name = (key) => esc(names[key] || key);
    const r = data.record;
    const opp = data.opponents.map((o) => `<tr${data.rival && data.rival.key === o.key ? ' class="rival-row"' : ""}>
      <td class="pl"><a href="#/player/${encodeURIComponent(o.key)}">${name(o.key)}</a></td><td>${o.games}</td><td>${score(o.points)}</td></tr>`).join("");
    const recent = data.recent.map((g) => `<a class="gamelink" href="#/replay/${encodeURIComponent(g.gid)}">
      ${P.round(g.round)} · ${g.side === "w" ? P.white : P.black} · ${esc(P.vs(names[g.opponent] || g.opponent))} ·
      <strong>${score(g.points)}</strong> <span class="muted">${esc(KO.termination[g.termination] || "")}</span></a>`).join("");
    const style = Object.keys(P.statNames).map((k) => {
      const stat = data.style[k] || { value: null, games: 0 };
      return `<tr><td class="pl">${esc(P.statNames[k])}</td><td class="nowrap">${statValue(k, stat)}</td><td class="muted nowrap">${P.games(stat.games)}</td></tr>`;
    }).join("");
    const rep = data.representative;
    const season = data.season;
    body.innerHTML = `
      <div class="row"><h2 data-testid="player-name">${esc(p.name)}</h2>
        <span class="muted">${esc(familyName(p.family))} · ${p.division}부 · Elo ${data.elo}</span>
        ${p.awakened ? `<span class="pill awake">${KO.awakened} ${p.stage}</span>` : ""}</div>
      <div class="pl-grid">
        <div class="panel"><h3>${P.abilities}</h3>${radar(p.abilities)}
          <div class="ab-list" data-testid="abilities">${ABILITIES.map((k) => `<span>${esc(P.abilityNames[k])} <strong>${p.abilities[k]}</strong></span>`).join("")}</div>
          ${p.awakened ? `<p class="muted">${P.awakenedAll}</p>` : ""}</div>
        <div class="panel"><h3>${P.personality} · ${esc(styleTag(p.personality))}</h3>${bars(p.personality)}</div>
        <div class="panel"><h3>${P.record}</h3>
          <p data-testid="player-record">${P.recordLine(r.games, r.wins, r.draws, r.losses)}</p>
          <p class="muted">${P.colour(P.white, r.white.games, score(r.white.points))} · ${P.colour(P.black, r.black.games, score(r.black.points))}</p>
          <h3>${P.season}</h3><p>${season ? esc(P.seasonLine(season.division, season.rank, score(season.points), season.played, season.elo)) : P.noSeason}</p>
          <h3>${P.history}</h3><p>${p.awakened && data.history.declared ? esc(P.declared(data.history.since)) : P.notAwakened}</p>
          <p class="muted">${P.scout}: ${P.noData}</p></div>
        <div class="panel"><h3>${P.rating}</h3>${trend(data.rating)}</div>
        <div class="panel"><h3>${P.style}</h3><div class="scroll-x"><table class="table">${style}</table></div></div>
        <div class="panel"><h3>${P.opponents}</h3>
          <p>${P.rival}: ${data.rival ? `<strong class="rival">${name(data.rival.key)}</strong> (${P.games(data.rival.games)}, ${score(data.rival.points)}점)` : P.noRival}</p>
          <div class="scroll-x"><table class="table"><thead><tr><th class="pl">${P.opponent}</th><th>${P.gamesHead}</th>
            <th>${P.pointsHead}</th></tr></thead><tbody>${opp}</tbody></table></div></div>
        <div class="panel"><h3>${P.recent}</h3><div class="games">${recent || `<p class="muted">${P.none}</p>`}</div>
          <h3 style="margin-top:10px">${P.representative}</h3>
          ${rep ? `<a class="gamelink" href="#/replay/${encodeURIComponent(rep.gid)}">${esc(P.vs(names[rep.opponent] || rep.opponent))} · ${score(rep.side === "w" ? ({ "1-0": 1, "0-1": 0 }[rep.result] ?? 0.5) : ({ "1-0": 0, "0-1": 1 }[rep.result] ?? 0.5))}점 · ±${rep.swing}</a>` : `<p class="muted">${P.none}</p>`}</div>
      </div>`;
  }
}
