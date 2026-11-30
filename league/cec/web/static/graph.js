// The evaluation graph: the referee (thick), White's own view (thin, solid)
// and Black's own view (thin, dashed), all from White's side, clipped at
// +-6 pawns. The x axis is max(shown moves, 80) wide and grows with the game
// (never the game's length). Event marks sit at the ply they are about.
const NS = "http://www.w3.org/2000/svg";
const W = 1000;
const H = 200;
const CLIP = 600;

function y(cp, mate) {
  let v = cp;
  if (mate !== null && mate !== undefined) v = mate > 0 ? CLIP : -CLIP;
  if (v === null || v === undefined) return null;
  v = Math.max(-CLIP, Math.min(CLIP, v));
  return H / 2 - (v / CLIP) * (H / 2 - 6);
}

function path(points) {
  let d = "";
  let pen = false;
  for (const [x, yy] of points) {
    if (yy === null) { pen = false; continue; }
    d += `${pen ? "L" : "M"}${x.toFixed(1)} ${yy.toFixed(1)}`;
    pen = true;
  }
  return d;
}

export class Graph {
  constructor(container, onPick) {
    this.svg = document.createElementNS(NS, "svg");
    this.svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    this.svg.setAttribute("preserveAspectRatio", "none");
    this.svg.setAttribute("class", "graph");
    this.svg.setAttribute("data-testid", "graph");
    this.svg.setAttribute("role", "img");
    this.svg.setAttribute("aria-label", "평가 그래프");
    container.appendChild(this.svg);
    this.onPick = onPick;
    this.width = 80;
    this.svg.addEventListener("click", (ev) => {
      if (!this.onPick) return;
      const rect = this.svg.getBoundingClientRect();
      const ply = Math.round(((ev.clientX - rect.left) / rect.width) * this.width);
      this.onPick(Math.max(0, ply));
    });
  }

  // moves: shown moves; startCp: referee score of the start; events: shown
  // events; current: the ply on the board.
  draw(moves, startCp, events, current) {
    const n = moves.length;
    const width = Math.max(n, 80);
    this.width = width;
    const x = (ply) => (ply / width) * W;
    const ref = [[0, y(startCp, null)]];
    const white = [];
    const black = [];
    for (const m of moves) {
      ref.push([x(m.ply), y(m.ref_cp, m.ref_mate)]);
      white.push([x(m.ply), y(m.white_cp, null)]);
      black.push([x(m.ply), y(m.black_cp, null)]);
    }
    const parts = [
      `<rect x="0" y="0" width="${W}" height="${H}" class="g-bg"/>`,
      `<rect x="0" y="0" width="${W}" height="${H / 2}" class="g-white"/>`,
      `<line x1="0" y1="${H / 2}" x2="${W}" y2="${H / 2}" class="g-mid"/>`,
    ];
    for (const level of [-300, 300]) {
      const yy = y(level, null);
      parts.push(`<line x1="0" y1="${yy}" x2="${W}" y2="${yy}" class="g-grid"/>`);
    }
    for (const e of events || []) {
      const cls = e.kind === "blunder" ? "g-ev bad" : "g-ev";
      parts.push(`<rect x="${(x(e.ply) - 3).toFixed(1)}" y="0" width="6" height="12" class="${cls}"/>`);
    }
    parts.push(`<path d="${path(white)}" class="g-wl"/>`);
    parts.push(`<path d="${path(black)}" class="g-bl"/>`);
    parts.push(`<path d="${path(ref)}" class="g-ref"/>`);
    if (current !== null && current !== undefined) {
      parts.push(`<line x1="${x(current)}" y1="0" x2="${x(current)}" y2="${H}" class="g-now"/>`);
    }
    this.svg.innerHTML = parts.join("");
  }
}
