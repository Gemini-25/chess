// The board, drawn as SVG from a FEN. The page never computes chess rules:
// it draws what the server sends (FEN, last move, whether the move gave check).
import { pieceSymbols } from "./pieces.js";

const NS = "http://www.w3.org/2000/svg";
const FILES = "abcdefgh";
let symbolsReady = false;

function ensureSymbols() {
  if (symbolsReady) return;
  const holder = document.createElementNS(NS, "svg");
  holder.setAttribute("width", "0");
  holder.setAttribute("height", "0");
  holder.setAttribute("aria-hidden", "true");
  holder.style.position = "absolute";
  holder.innerHTML = `<defs>${pieceSymbols()}</defs>`;
  document.body.appendChild(holder);
  symbolsReady = true;
}

export function parseFen(fen) {
  const placement = (fen || "").split(" ")[0] || "";
  const squares = {};
  const ranks = placement.split("/");
  for (let r = 0; r < ranks.length && r < 8; r++) {
    let file = 0;
    for (const ch of ranks[r]) {
      if (/[1-8]/.test(ch)) {
        file += Number(ch);
      } else {
        squares[FILES[file] + (8 - r)] = ch;
        file += 1;
      }
    }
  }
  const side = (fen || "").split(" ")[1] || "w";
  return { squares, side };
}

export class Board {
  constructor(container, { flipped = false, coords = true, label = "" } = {}) {
    ensureSymbols();
    this.container = container;
    this.flipped = flipped;
    this.coords = coords;
    this.label = label;
    this.svg = document.createElementNS(NS, "svg");
    this.svg.setAttribute("viewBox", "0 0 840 840");
    this.svg.setAttribute("class", "board");
    this.svg.setAttribute("role", "img");
    this.svg.setAttribute("data-testid", coords ? "board" : "mini-board");
    container.appendChild(this.svg);
    this.fen = null;
    this.last = null;
    this.check = false;
    this.selected = null;  // the challenge: the picked square
    this.marks = [];       // and the squares it may go to (from the server's legal list)
    this.placed = null;    // a dropped move waiting for the server: {from, to}
    this.lifted = null;    // the piece being dragged
    this.draw();
  }

  toBoard(clientX, clientY) {
    // A screen point in board units (the 840 x 840 view box).
    const box = this.svg.getBoundingClientRect();
    return [((clientX - box.left) / box.width) * 840, ((clientY - box.top) / box.height) * 840];
  }

  squareAt(clientX, clientY) {
    // The square under a point (null on the frame or off the board).
    const [bx, by] = this.toBoard(clientX, clientY);
    const x = bx - 20;
    const y = by - 20;
    if (!(x >= 0 && y >= 0 && x < 800 && y < 800)) return null;
    const col = Math.floor(x / 100);
    const row = Math.floor(y / 100);
    const file = this.flipped ? 7 - col : col;
    const rank = this.flipped ? row + 1 : 8 - row;
    return FILES[file] + rank;
  }

  setFlipped(flipped) {
    // Redraw only on a change: a redraw ends a drag (the challenge calls
    // this on every poll).
    if (this.flipped === flipped) return;
    this.flipped = flipped;
    this.draw();
  }

  xy(square) {
    const file = FILES.indexOf(square[0]);
    const rank = Number(square[1]) - 1;
    const col = this.flipped ? 7 - file : file;
    const row = this.flipped ? rank : 7 - rank;
    return [20 + col * 100, 20 + row * 100];
  }

  // -- dragging (the challenge): the piece follows the pointer above the
  // others; a ring shows the square under it. Any redraw ends the lift.
  lift(square, touch) {
    const el = this.svg.querySelector(`use[data-sq="${square}"]`);
    if (!el) return false;
    const ring = document.createElementNS(NS, "rect");
    ring.setAttribute("class", "hover");
    ring.setAttribute("width", "100");
    ring.setAttribute("height", "100");
    ring.setAttribute("visibility", "hidden");
    this.svg.appendChild(ring);
    this.svg.appendChild(el);
    el.classList.add("dragging");
    // Under a finger the piece is drawn bigger, so it shows around it.
    this.lifted = { square, el, ring, scale: touch ? 1.6 : 1.1 };
    return true;
  }

  follow(clientX, clientY) {
    const d = this.lifted;
    if (!d) return null;
    const [px, py] = this.toBoard(clientX, clientY);
    const [x0, y0] = this.xy(d.square);
    d.el.setAttribute("transform", `translate(${px} ${py}) scale(${d.scale}) translate(${-x0 - 50} ${-y0 - 50})`);
    const square = this.squareAt(clientX, clientY);
    if (square) {
      const [x, y] = this.xy(square);
      d.ring.setAttribute("x", x);
      d.ring.setAttribute("y", y);
    }
    d.ring.setAttribute("visibility", square ? "visible" : "hidden");
    return square;
  }

  set(fen, last = null, check = false, animate = true) {
    const previous = this.fen;
    this.placed = null;
    this.fen = fen;
    this.last = last;
    this.check = check;
    if (animate && previous && last && last.length >= 4 && !document.hidden) {
      const moving = this.svg.querySelector(`[data-sq="${last.slice(0, 2)}"]`);
      if (moving) {
        const [x0, y0] = this.xy(last.slice(0, 2));
        const [x1, y1] = this.xy(last.slice(2, 4));
        moving.style.transition = "transform 150ms ease-out";
        moving.style.transform = `translate(${x1 - x0}px, ${y1 - y0}px)`;
        clearTimeout(this.timer);
        this.timer = setTimeout(() => this.draw(), 150);
        return;
      }
    }
    this.draw();
  }

  draw() {
    clearTimeout(this.timer);  // a slide still running ends here
    this.lifted = null;
    const parts = [];
    parts.push('<rect x="0" y="0" width="840" height="840" class="frame"/>');
    parts.push('<rect x="20" y="20" width="800" height="800" class="light"/>');
    let dark = "";
    for (let row = 0; row < 8; row++) {
      for (let col = 0; col < 8; col++) {
        if ((row + col) % 2 === 1) dark += `M${20 + col * 100} ${20 + row * 100}h100v100h-100z`;
      }
    }
    parts.push(`<path class="dark" d="${dark}"/>`);
    if (this.last && this.last.length >= 4) {
      for (const sq of [this.last.slice(0, 2), this.last.slice(2, 4)]) {
        const [x, y] = this.xy(sq);
        parts.push(`<rect class="lastmove" x="${x}" y="${y}" width="100" height="100"/>`);
      }
    }
    if (this.selected) {
      const [x, y] = this.xy(this.selected);
      parts.push(`<rect class="selected" x="${x}" y="${y}" width="100" height="100"/>`);
    }
    const { squares, side } = parseFen(this.fen || "8/8/8/8/8/8/8/8 w - - 0 1");
    if (this.placed && squares[this.placed.from]) {
      // Only where the piece was put down; the server's FEN follows.
      squares[this.placed.to] = squares[this.placed.from];
      delete squares[this.placed.from];
    }
    if (this.check) {
      const king = side === "w" ? "K" : "k";
      for (const [sq, piece] of Object.entries(squares)) {
        if (piece === king) {
          const [x, y] = this.xy(sq);
          parts.push(`<rect class="check" x="${x}" y="${y}" width="100" height="100"/>`);
        }
      }
    }
    for (let i = 0; this.coords && i < 8; i++) {
      const file = this.flipped ? FILES[7 - i] : FILES[i];
      const rank = this.flipped ? i + 1 : 8 - i;
      parts.push(`<text class="coord" x="${70 + i * 100}" y="836" text-anchor="middle">${file}</text>`);
      parts.push(`<text class="coord" x="10" y="${76 + i * 100}" text-anchor="middle">${rank}</text>`);
    }
    for (const [sq, piece] of Object.entries(squares)) {
      const [x, y] = this.xy(sq);
      const white = piece === piece.toUpperCase();
      parts.push(
        `<use href="#pc-${piece.toLowerCase()}" data-sq="${sq}" x="${x + 6}" y="${y + 6}" width="88" height="88" ` +
          `class="${white ? "pw" : "pb"}"/>`
      );
    }
    for (const sq of this.marks) {
      const [x, y] = this.xy(sq);
      parts.push(`<circle class="target" cx="${x + 50}" cy="${y + 50}" r="${squares[sq] ? 44 : 16}"/>`);
    }
    this.svg.innerHTML = parts.join("");
    this.svg.setAttribute("aria-label", this.label || "체스판");
  }
}
