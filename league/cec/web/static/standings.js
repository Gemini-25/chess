// The standings: per division the table (rank, player, games, wins-draws-
// losses, points, tie-breaks, live Elo, last five), zone colours, and the
// cross table (folded; it scrolls inside its own box on a phone). Only games
// whose result was broadcast are counted.
import { KO, esc, familyName, score } from "./ko.js";

export class StandingsScreen {
  constructor(root, net, shared) {
    this.root = root;
    this.net = net;
    this.shared = shared;
    root.innerHTML = `<section data-testid="standings-screen"><h2>${KO.standings.title}</h2>
      <p class="muted" id="st-scope" data-testid="standings-scope"></p><div id="st-body"></div></section>`;
    net.subscribe(["standings"]);
  }

  leave() { this.net.unsubscribe(["standings"]); }

  onMessage(msg) {
    if (msg.type === "standings") { this.last = msg; this.render(msg); }
    else if (msg.type === "players" && this.last) this.render(this.last);
  }

  render(msg) {
    const players = {};
    for (const p of this.shared.players || []) players[p.key] = p;
    this.root.querySelector("#st-scope").textContent = msg.scope || "";
    const body = this.root.querySelector("#st-body");
    const S = KO.standings;
    body.innerHTML = msg.divisions.map((d) => {
      const played = d.rows.some((r) => r.played > 0);  // no zone colours before the first result
      const rows = d.rows.map((r) => {
        const p = players[r.key] || {};
        const recent = r.recent.map((x) => `<span class="rc rc-${x}">${KO.recentLetter[x]}</span>`).join("");
        return `<tr class="zone-${played && r.zone ? r.zone : "none"}" data-testid="standings-row">
          <td>${r.rank}${r.tied ? `<span class="muted" title="${S.tie}">=</span>` : ""}</td>
          <td class="pl"><a href="#/player/${encodeURIComponent(r.key)}">${esc(p.name || r.key)}</a>
            <span class="muted fam">${esc(familyName(p.family))}${p.awakened ? ` · ${KO.awakened}` : ""}</span></td>
          <td class="wide">${r.played}</td><td>${r.wins}-${r.draws}-${r.losses}</td>
          <td><strong>${score(r.points)}</strong></td>
          <td class="wide">${score(r.h2h)}</td><td class="wide">${r.sb.toFixed(2)}</td>
          <td>${r.elo}</td><td class="wide nowrap">${recent}</td></tr>`;
      }).join("");
      const keys = d.rows.map((r) => r.key);
      const head = keys.map((k, i) => `<th title="${esc((players[k] || {}).name || k)}">${i + 1}</th>`).join("");
      const cross = d.rows.map((r, i) => `<tr><th class="pl">${i + 1}. ${esc((players[r.key] || {}).name || r.key)}</th>` +
        keys.map((k) => {
          if (k === r.key) return `<td class="self"></td>`;
          const scores = (d.cross[r.key] || {})[k] || [];
          return `<td>${scores.map((s) => (s === 1 ? "1" : s === 0 ? "0" : "½")).join(" ")}</td>`;
        }).join("") + "</tr>").join("");
      const zones = (d.zones || []).map((z) => `<span class="zone-key zone-${z.kind}">${KO.zone[z.kind] || z.kind}</span>`).join(" ");
      return `<div class="panel st-div" data-testid="division">
        <div class="row"><h2>${esc(d.name)}</h2>${zones}</div>
        <table class="table"><thead><tr><th>${S.rank}</th><th>${S.player}</th><th class="wide">${S.played}</th>
          <th>${S.wdl}</th><th>${S.points}</th><th class="wide">${S.h2h}</th><th class="wide">${S.sb}</th>
          <th>${S.elo}</th><th class="wide">${S.recent}</th></tr></thead><tbody>${rows}</tbody></table>
        <details class="cross" data-testid="crosstable"><summary>${S.cross}</summary>
          <p class="muted">${S.crossNote}</p>
          <div class="scroll-x"><table class="table cross-table"><thead><tr><th></th>${head}</tr></thead>
          <tbody>${cross}</tbody></table></div></details></div>`;
    }).join("") || `<p class="muted">${S.empty}</p>`;
  }
}
