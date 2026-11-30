// Self-drawn piece silhouettes (no third-party piece set). One <symbol> per
// piece in a 100 x 100 box; the colour comes from the fill and stroke of
// the <use> element: White is a light fill with a dark outline, Black a
// dark fill with a light outline.
const SHAPES = {
  p: "M50 18a12 12 0 1 1-0.1 0zM38 44h24l6 26H32zM26 76h48v8H26z",
  r: "M28 20h10v8h7v-8h10v8h7v-8h10v18l-6 6v26H34V44l-6-6zM24 76h52v8H24z",
  n: "M34 84V70c0-10 10-16 12-24-6 2-10 6-16 6-4 0-8-4-6-8l14-20c4-6 10-8 16-8 14 0 22 14 22 30v34zM24 76h52v8H24z",
  b: "M50 12a6 6 0 1 1-0.1 0zM50 22c12 8 18 18 18 28 0 8-6 14-18 14S32 58 32 50c0-10 6-20 18-28zM40 66h20l4 10H36zM26 76h48v8H26z",
  q: "M18 30a5 5 0 1 1 0.1 0zM34 22a5 5 0 1 1 0.1 0zM50 18a5 5 0 1 1 0.1 0zM66 22a5 5 0 1 1 0.1 0zM82 30a5 5 0 1 1 0.1 0zM20 36l10 34h40l10-34-14 16-8-24-8 22-8-22-8 24zM26 76h48v8H26z",
  k: "M46 10h8v8h8v8h-8v8h-8v-8h-8v-8h8zM50 36c14 0 24 8 24 18 0 6-4 12-8 16H34c-4-4-8-10-8-16 0-10 10-18 24-18zM30 70h40v6H30zM24 78h52v8H24z",
};

export function pieceSymbols() {
  return Object.entries(SHAPES)
    .map(([key, d]) => `<symbol id="pc-${key}" viewBox="0 0 100 100"><path d="${d}"/></symbol>`)
    .join("");
}
