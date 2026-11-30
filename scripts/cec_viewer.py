"""Replay viewer: writes stored games as one self-contained HTML page.

Started by scripts/view.sh or scripts/view.ps1 (the demo script calls it too):

    scripts/view.sh --db data/demo/demo.sqlite --open     # all runs, newest 500 games
    scripts/view.sh --db data/m2/band.sqlite --run band-aae09b664d --open

The page needs no server and no network: open the .html file in any browser.
It shows a game list, the board with the moves stored by the runner (FEN after
every move, so no chess logic runs in the page), the scores of both players and
of the referee, an evaluation graph and the detected events. This is a stopgap
for looking at games; the spectator interface of the spec is milestone 5.

The database is opened read-only. By default the page goes to data/view/
(ignored by git) under the name of the database. The page is a snapshot:
build it again to see games stored since.
"""

import argparse
import html
import json
import os
import pathlib
import sqlite3
import sys
import webbrowser

import cec_common as c

TAG = "view"


def open_readonly(db_path):
    if not os.path.isfile(db_path):
        raise c.ScriptError(f"database not found: {db_path}")
    uri = pathlib.Path(os.path.abspath(db_path)).as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    try:
        db.execute("SELECT 1 FROM games JOIN runs ON runs.id = games.run_id LIMIT 1").fetchall()
    except sqlite3.DatabaseError as exc:
        db.close()
        raise c.ScriptError(f"{db_path} is not a database written by the runner ({exc})") from exc
    return db


def has_broadcast(db_path):
    """True when the file holds a spectator broadcast (bc_state rows): its
    stored games include games that have not been shown yet."""
    db = open_readonly(db_path)
    try:
        row = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bc_state'").fetchone()
        return row is not None and db.execute("SELECT 1 FROM bc_state LIMIT 1").fetchone() is not None
    finally:
        db.close()


def load_games(db_path, run=None, max_games=500):
    db = open_readonly(db_path)
    db.row_factory = sqlite3.Row
    try:
        if run and db.execute("SELECT 1 FROM runs WHERE name = ?", (run,)).fetchone() is None:
            names = [r[0] for r in db.execute("SELECT name FROM runs ORDER BY id")]
            raise c.ScriptError(f"no run {run!r} in {db_path}; its runs: {', '.join(names) or 'none'}")
        query = (
            "SELECT g.*, r.name AS run_name FROM games g JOIN runs r ON r.id = g.run_id"
            + (" WHERE r.name = ?" if run else "")
            + " ORDER BY g.id DESC LIMIT ?"
        )
        rows = db.execute(query, ((run,) if run else ()) + (int(max_games),)).fetchall()
        total = db.execute(
            "SELECT COUNT(*) FROM games g JOIN runs r ON r.id = g.run_id" + (" WHERE r.name = ?" if run else ""),
            (run,) if run else (),
        ).fetchone()[0]
        games = []
        for row in reversed(rows):
            moves = [
                [m["ply"], m["side"], m["move"], m["san"] or m["move"], m["fen"], m["score_cp"], m["score_mate"],
                 m["depth"], m["nodes"], m["book"], m["ref_cp"], m["ref_mate"], m["loss_cp"]]
                for m in db.execute(
                    "SELECT ply, side, move, san, fen, score_cp, score_mate, depth, nodes, book, ref_cp, ref_mate, "
                    "loss_cp FROM moves WHERE game_id = ? ORDER BY ply",
                    (row["id"],),
                )
            ]
            events = [
                [e["ply"], e["kind"], e["side"], e["confirmed"]]
                for e in db.execute(
                    "SELECT ply, kind, side, confirmed FROM events WHERE game_id = ? ORDER BY ply, id", (row["id"],)
                )
            ]
            games.append(
                {
                    "id": row["id"],
                    "run": row["run_name"],
                    "job": row["job_id"],
                    "white": row["white_name"],
                    "black": row["black_name"],
                    "result": row["result"],
                    "termination": row["termination"],
                    "plies": row["plies"],
                    "start": row["start_fen"] or row["opening_fen"],
                    "b": row["base_budget"],
                    "seed": str(row["seed"]),
                    "referee": row["referee_mode"],
                    "build": row["engine_build"],
                    "moves": moves,
                    "events": events,
                }
            )
    finally:
        db.close()
    return games, total


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CEC game viewer</title>
<style>
:root { --bg:#f6f5f2; --panel:#ffffff; --text:#1f1f1f; --muted:#6b6b6b; --line:#dddad3;
        --light:#ecd9b5; --dark:#b58863; --mark:rgba(255,213,0,.55); --accent:#2f6fb3; --bad:#b33a2f; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#1b1c1e; --panel:#25272a; --text:#e8e6e3; --muted:#a09d98; --line:#3a3c40;
          --light:#c9b38f; --dark:#8c6a4a; --mark:rgba(255,213,0,.45); --accent:#7fb0e6; --bad:#e07a6f; }
}
* { box-sizing: border-box; }
body { margin:0; font:14px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif; background:var(--bg); color:var(--text); }
header { padding:10px 16px; border-bottom:1px solid var(--line); display:flex; gap:12px; align-items:baseline; flex-wrap:wrap; }
header h1 { font-size:16px; margin:0; }
header span { color:var(--muted); }
main { display:grid; grid-template-columns:minmax(200px,260px) minmax(280px,560px) minmax(240px,1fr); gap:12px; padding:12px 16px; }
@media (max-width: 900px) { main { grid-template-columns:1fr; } }
.panel { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:10px; min-width:0; }
#table table { border-collapse:collapse; width:100%; font-size:13px; margin-bottom:8px; font-variant-numeric:tabular-nums; }
#table th { text-align:right; color:var(--muted); font-weight:500; padding:2px 4px; }
#table td { text-align:right; padding:2px 4px; border-top:1px solid var(--line); }
#table th:first-child, #table td:first-child { text-align:left; }
#table td:first-child { cursor:pointer; color:var(--accent); }
#filter { width:100%; padding:6px 8px; border:1px solid var(--line); border-radius:6px; background:var(--bg); color:var(--text); }
#games { margin-top:8px; max-height:75vh; overflow:auto; }
.game { padding:6px 8px; border-radius:6px; cursor:pointer; border:1px solid transparent; }
.game:hover { border-color:var(--line); }
.game.sel { background:var(--bg); border-color:var(--accent); }
.game small { display:block; color:var(--muted); }
#players { display:flex; justify-content:space-between; gap:8px; margin-bottom:6px; font-weight:600; }
#players .res { color:var(--accent); }
#board { display:grid; grid-template-columns:repeat(8,1fr); grid-template-rows:repeat(8,1fr); aspect-ratio:1/1;
         width:min(100%, 72vh); margin:0 auto; border:1px solid var(--line); user-select:none; }
.sq { position:relative; display:flex; align-items:center; justify-content:center; min-width:0; min-height:0; overflow:hidden;
      font-size:min(8.5vw, 6.5vh, 52px); line-height:1; }
.sq.l { background:var(--light); } .sq.d { background:var(--dark); }
.sq.m::after { content:""; position:absolute; inset:0; background:var(--mark); }
.sq .p { position:relative; z-index:1; font-family:"Segoe UI Symbol","DejaVu Sans","Noto Sans Symbols2","Arial Unicode MS",serif; }
.sq .w { color:#fff; text-shadow:0 0 1px #000,0 0 1px #000,0 0 2px #000; }
.sq .b { color:#111; text-shadow:0 0 1px #fff; }
.sq .c { position:absolute; font-size:10px; color:rgba(0,0,0,.55); z-index:1; }
.sq .f { right:3px; bottom:1px; } .sq .r { left:3px; top:1px; }
#controls { display:flex; gap:6px; margin-top:8px; flex-wrap:wrap; }
button { padding:5px 10px; border:1px solid var(--line); border-radius:6px; background:var(--bg); color:var(--text); cursor:pointer; }
button:hover { border-color:var(--accent); }
#now { margin-top:8px; min-height:2.8em; color:var(--muted); }
#graph { width:100%; height:110px; margin-top:6px; display:block; cursor:crosshair; }
#gcap { color:var(--muted); font-size:12px; }
#meta { color:var(--muted); font-size:13px; }
#meta b { color:var(--text); font-weight:600; }
#events { margin:6px 0; font-size:13px; }
#events span { display:inline-block; margin:2px 4px 2px 0; padding:1px 6px; border-radius:10px; border:1px solid var(--line); cursor:pointer; }
#events span.blunder { border-color:var(--bad); }
#moves { max-height:52vh; overflow:auto; font-variant-numeric:tabular-nums; }
#moves table { border-collapse:collapse; width:100%; }
#moves td { padding:2px 4px; }
#moves td.n { color:var(--muted); width:3em; text-align:right; }
#moves .mv { cursor:pointer; padding:1px 4px; border-radius:4px; }
#moves .mv.cur { background:var(--accent); color:#fff; }
#moves .mv i { font-style:normal; color:var(--muted); font-size:11px; margin-left:4px; }
#moves .mv.cur i { color:#e8eef7; }
</style>
</head>
<body>
<header><h1>CEC game viewer</h1><span>__SOURCE__</span></header>
<main>
  <section class="panel"><div id="table"></div><input id="filter" placeholder="Filter: player, result, termination, run"><div id="games"></div></section>
  <section class="panel">
    <div id="players"><span id="pw"></span><span class="res" id="pr"></span><span id="pb"></span></div>
    <div id="board"></div>
    <div id="controls">
      <button data-go="start" title="Home">&#x23EE;</button><button data-go="prev" title="Left arrow">&#x25C0;</button>
      <button data-go="next" title="Right arrow">&#x25B6;</button><button data-go="end" title="End">&#x23ED;</button>
      <button id="play" title="Space">Play</button><button id="flip" title="F">Flip</button>
    </div>
    <div id="now"></div>
    <svg id="graph" viewBox="0 0 1000 200" preserveAspectRatio="none"></svg>
    <div id="gcap"></div>
  </section>
  <section class="panel"><div id="meta"></div><div id="events"></div><div id="moves"></div></section>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
(function () {
  "use strict";
  var GAMES = JSON.parse(document.getElementById("data").textContent);
  var GLYPH = { k: "\\u265A", q: "\\u265B", r: "\\u265C", b: "\\u265D", n: "\\u265E", p: "\\u265F" };
  var state = { game: 0, ply: 0, flipped: false, timer: null };
  var $ = function (id) { return document.getElementById(id); };

  function esc(text) {
    return String(text == null ? "" : text).replace(/[&<>"]/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch];
    });
  }
  function score(cp, mate) {
    if (mate != null) { return "#" + (mate > 0 ? "+" : "") + mate; }
    if (cp == null) { return null; }
    return (cp >= 0 ? "+" : "") + (cp / 100).toFixed(2);
  }
  function parseBoard(fen) {
    var rows = fen.split(" ")[0].split("/"), board = [];
    for (var r = 0; r < 8; r++) {
      var row = [];
      for (var i = 0; i < rows[r].length; i++) {
        var ch = rows[r][i];
        if (ch >= "1" && ch <= "8") { for (var k = 0; k < +ch; k++) { row.push(null); } } else { row.push(ch); }
      }
      board.push(row);
    }
    return board;
  }
  function fenAt(game, ply) { return ply === 0 ? game.start : game.moves[ply - 1][4]; }

  function drawBoard() {
    var game = GAMES[state.game], fen = fenAt(game, state.ply), board = parseBoard(fen);
    var last = state.ply > 0 ? game.moves[state.ply - 1][2] : "";
    var marks = last ? [last.slice(0, 2), last.slice(2, 4)] : [];
    var out = [];
    for (var vr = 0; vr < 8; vr++) {
      for (var vf = 0; vf < 8; vf++) {
        var r = state.flipped ? 7 - vr : vr, f = state.flipped ? 7 - vf : vf;
        var name = "abcdefgh"[f] + (8 - r), piece = board[r][f];
        var cls = "sq " + ((r + f) % 2 === 0 ? "l" : "d") + (marks.indexOf(name) >= 0 ? " m" : "");
        var inner = "";
        if (piece) {
          var white = piece === piece.toUpperCase();
          inner = '<span class="p ' + (white ? "w" : "b") + '">' + GLYPH[piece.toLowerCase()] + "\\uFE0E</span>";
        }
        if (vr === 7) { inner += '<span class="c f">' + "abcdefgh"[f] + "</span>"; }
        if (vf === 0) { inner += '<span class="c r">' + (8 - r) + "</span>"; }
        out.push('<div class="' + cls + '">' + inner + "</div>");
      }
    }
    $("board").innerHTML = out.join("");
  }

  function moveNumber(game, index) {
    var fen = index === 0 ? game.start : game.moves[index - 1][4];
    var parts = fen.split(" ");
    return { number: +(parts[5] || 1), white: parts[1] !== "b" };
  }

  function drawMoves() {
    var game = GAMES[state.game], rows = [], row = null;
    for (var i = 0; i < game.moves.length; i++) {
      var mv = game.moves[i], at = moveNumber(game, i);
      var ref = score(mv[10], mv[11]);
      var cell = '<span class="mv' + (state.ply === i + 1 ? " cur" : "") + '" data-ply="' + (i + 1) + '">' +
        esc(mv[3]) + (ref ? "<i>" + ref + "</i>" : "") + "</span>";
      if (at.white || row === null) {
        row = { n: at.number, w: at.white ? cell : "...", b: at.white ? "" : cell };
        rows.push(row);
      } else {
        row.b = cell;
      }
      if (!at.white) { row = null; }
    }
    $("moves").innerHTML = "<table>" + rows.map(function (r) {
      return '<tr><td class="n">' + r.n + ".</td><td>" + r.w + "</td><td>" + r.b + "</td></tr>";
    }).join("") + "</table>";
    scrollInto($("moves"), $("moves").querySelector(".cur"));
  }

  function drawNow() {
    var game = GAMES[state.game];
    if (state.ply === 0) { $("now").textContent = "Start position. " + game.moves.length + " moves stored."; return; }
    var mv = game.moves[state.ply - 1], at = moveNumber(game, state.ply - 1);
    var parts = [at.number + (at.white ? ". " : "... ") + mv[3] + " (" + (mv[1] === "w" ? game.white : game.black) + ")"];
    var own = score(mv[5], mv[6]);
    if (mv[9]) { parts.push("book move" + (own ? ", own score " + own : "")); }
    else if (own) { parts.push("own score " + own + (mv[7] != null ? " at depth " + mv[7] : "") + (mv[8] != null ? ", " + mv[8] + " nodes" : "")); }
    var ref = score(mv[10], mv[11]);
    if (ref) { parts.push("referee " + ref); }
    if (mv[12] != null && mv[12] > 0) { parts.push("loss " + (mv[12] / 100).toFixed(2)); }
    var here = game.events.filter(function (e) { return e[0] === state.ply; });
    here.forEach(function (e) { parts.push(e[1] + " by " + (e[2] === "w" ? "White" : "Black") + (e[3] ? "" : " (not confirmed)")); });
    $("now").textContent = parts.join(" \\u00B7 ") + ". Scores are in pawns from White's side.";
  }

  function drawGraph() {
    var game = GAMES[state.game], n = game.moves.length, pts = [], useRef = game.moves.some(function (m) { return m[10] != null || m[11] != null; });
    function value(m) {
      var cp = useRef ? m[10] : m[5], mate = useRef ? m[11] : m[6];
      if (mate != null) { return mate > 0 ? 1000 : -1000; }
      if (cp == null) { return null; }
      return Math.max(-1000, Math.min(1000, cp));
    }
    for (var i = 0; i < n; i++) {
      var v = value(game.moves[i]);
      if (v != null) { pts.push(((i + 1) / Math.max(1, n) * 1000).toFixed(1) + "," + (100 - v / 10).toFixed(1)); }
    }
    var x = (state.ply / Math.max(1, n) * 1000).toFixed(1);
    $("gcap").textContent = (useRef ? "Referee" : "Own") + " score by move, White up, clipped at 10 pawns. Click to jump.";
    $("graph").innerHTML =
      '<rect x="0" y="0" width="1000" height="200" style="fill:none;stroke:var(--line)"/>' +
      '<line x1="0" y1="100" x2="1000" y2="100" style="stroke:var(--line)"/>' +
      (pts.length ? '<polyline style="fill:none;stroke:var(--accent);stroke-width:2" vector-effect="non-scaling-stroke" points="' + pts.join(" ") + '"/>' : "") +
      '<line x1="' + x + '" y1="0" x2="' + x + '" y2="200" style="stroke:var(--bad);stroke-width:2" vector-effect="non-scaling-stroke"/>';
  }

  function drawMeta() {
    var g = GAMES[state.game];
    $("pw").textContent = "\\u2654 " + g.white;
    $("pb").textContent = g.black + " \\u265A";
    $("pr").textContent = g.result;
    $("meta").innerHTML = "<b>" + esc(g.termination) + "</b>, " + g.plies + " plies<br>run " + esc(g.run) + "<br>job " + esc(g.job) +
      "<br>B " + esc(g.b) + " \\u00B7 seed " + esc(g.seed) + " \\u00B7 referee " + esc(g.referee) + " \\u00B7 build " + esc(g.build);
    $("events").innerHTML = g.events.map(function (e) {
      return '<span class="' + esc(e[1]) + '" data-ply="' + e[0] + '">ply ' + e[0] + " " + esc(e[1]) + " " + (e[2] === "w" ? "W" : "B") + (e[3] ? "" : "?") + "</span>";
    }).join("");
  }

  function drawList() {
    var text = $("filter").value.toLowerCase(), out = [];
    GAMES.forEach(function (g, i) {
      var label = [g.white, g.black, g.result, g.termination, g.run, g.job].join(" ").toLowerCase();
      if (text && label.indexOf(text) < 0) { return; }
      out.push('<div class="game' + (i === state.game ? " sel" : "") + '" data-game="' + i + '">' + esc(g.white) + " \\u2013 " + esc(g.black) +
        " <b>" + esc(g.result) + "</b><small>" + esc(g.termination) + ", " + g.plies + " plies \\u00B7 " + esc(g.job) + "</small></div>");
    });
    $("games").innerHTML = out.join("") || "<small>No game matches.</small>";
    scrollInto($("games"), $("games").querySelector(".sel"));
  }

  function scrollInto(box, item) {
    // Scroll a list box only, never the page.
    if (!item) { return; }
    var b = box.getBoundingClientRect(), r = item.getBoundingClientRect();
    if (r.top < b.top || r.bottom > b.bottom) { box.scrollTop += (r.top - b.top) - b.height / 2; }
  }

  function drawTable() {
    // Points and mean accuracy loss (referee's view, pawns) per player over the games on this page.
    var rows = {};
    function row(name) { return rows[name] || (rows[name] = { name: name, games: 0, points: 0, loss: 0, moves: 0 }); }
    GAMES.forEach(function (g) {
      var w = row(g.white), b = row(g.black), pw = g.result === "1-0" ? 1 : g.result === "0-1" ? 0 : 0.5;
      w.games++; b.games++; w.points += pw; b.points += 1 - pw;
      g.moves.forEach(function (m) {
        if (m[12] == null) { return; }
        var r = m[1] === "w" ? w : b; r.loss += m[12]; r.moves++;
      });
    });
    var list = Object.keys(rows).map(function (k) { return rows[k]; });
    list.sort(function (a, b) { return b.points / b.games - a.points / a.games || a.name.localeCompare(b.name); });
    $("table").innerHTML = "<table><tr><th>Player</th><th>Games</th><th>Points</th><th>%</th><th>Loss</th></tr>" +
      list.map(function (r) {
        return '<tr><td data-player="' + esc(r.name) + '">' + esc(r.name) + "</td><td>" + r.games + "</td><td>" + r.points +
          "</td><td>" + Math.round(100 * r.points / r.games) + "</td><td>" + (r.moves ? (r.loss / r.moves / 100).toFixed(2) : "-") + "</td></tr>";
      }).join("") + "</table>";
  }

  function draw() { drawBoard(); drawMoves(); drawNow(); drawGraph(); }
  function go(ply) { var n = GAMES[state.game].moves.length; state.ply = Math.max(0, Math.min(n, ply)); draw(); }
  function select(i) { state.game = i; state.ply = 0; stop(); drawList(); drawMeta(); draw(); }
  function stop() { if (state.timer) { clearInterval(state.timer); state.timer = null; $("play").textContent = "Play"; } }
  function play() {
    if (state.timer) { stop(); return; }
    if (state.ply >= GAMES[state.game].moves.length) { state.ply = 0; }
    $("play").textContent = "Pause";
    state.timer = setInterval(function () {
      if (state.ply >= GAMES[state.game].moves.length) { stop(); return; }
      go(state.ply + 1);
    }, 700);
  }

  document.addEventListener("click", function (ev) {
    var t = ev.target.closest ? ev.target.closest("[data-ply],[data-game],[data-go],[data-player]") : null;
    if (!t) { return; }
    if (t.hasAttribute("data-player")) { $("filter").value = t.getAttribute("data-player"); drawList(); return; }
    if (t.hasAttribute("data-game")) { select(+t.getAttribute("data-game")); return; }
    if (t.hasAttribute("data-ply")) { stop(); go(+t.getAttribute("data-ply")); return; }
    var where = t.getAttribute("data-go"), n = GAMES[state.game].moves.length;
    stop();
    go({ start: 0, prev: state.ply - 1, next: state.ply + 1, end: n }[where]);
  });
  $("graph").addEventListener("click", function (ev) {
    var box = this.getBoundingClientRect(), n = GAMES[state.game].moves.length;
    stop(); go(Math.round((ev.clientX - box.left) / box.width * n));
  });
  $("flip").addEventListener("click", function () { state.flipped = !state.flipped; drawBoard(); });
  $("play").addEventListener("click", play);
  $("filter").addEventListener("input", drawList);
  document.addEventListener("keydown", function (ev) {
    if (ev.target && ev.target.id === "filter") { return; }
    var n = GAMES[state.game].moves.length;
    if (ev.key === "ArrowRight") { stop(); go(state.ply + 1); }
    else if (ev.key === "ArrowLeft") { stop(); go(state.ply - 1); }
    else if (ev.key === "Home") { stop(); go(0); }
    else if (ev.key === "End") { stop(); go(n); }
    else if (ev.key === " ") { ev.preventDefault(); play(); }
    else if (ev.key === "f" || ev.key === "F") { state.flipped = !state.flipped; drawBoard(); }
    else { return; }
  });

  if (!GAMES.length) { $("games").innerHTML = "<small>No games stored.</small>"; return; }
  drawTable();
  // page.html#3 opens game 3; ?ply=20 (before or after the #3) starts at ply 20.
  var address = location.search + location.hash;
  var number = +((/#(\\d+)/.exec(address) || [])[1] || 0);
  select(number > 0 && number <= GAMES.length ? number - 1 : 0);
  var start = +((/[?&]ply=(\\d+)/.exec(address) || [])[1] || 0);
  if (start) { go(start); }
})();
</script>
</body>
</html>
"""


def write_page(games, total, out_path, source):
    data = json.dumps(games, ensure_ascii=True, separators=(",", ":")).replace("</", "<\\/")
    shown = f"{len(games)} of {total} games" if total > len(games) else f"{total} games"
    page = PAGE.replace("__SOURCE__", html.escape(f"{source} \u00b7 {shown}")).replace("__DATA__", data)
    folder = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(folder, exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(page)
    return out_path


def build(db_path, out_path, run=None, max_games=500):
    games, total = load_games(db_path, run, max_games)
    source = os.path.basename(db_path) + (f", run {run}" if run else "")
    return write_page(games, total, out_path, source), len(games), total


def can_open_browser():
    if c.IS_WINDOWS or sys.platform == "darwin":
        return True
    # On Linux without a desktop, webbrowser would start a text browser in
    # this terminal; only open a page when a display is there.
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def open_page(path, tag=TAG):
    uri = pathlib.Path(os.path.abspath(path)).as_uri()
    if can_open_browser() and webbrowser.open(uri):
        c.say(tag, f"opened {uri} in the default browser")
    else:
        c.say(tag, f"no browser to open here; open this page in a browser: {uri}")
        c.say(tag, "(the .html file is self-contained: it can also be copied to any computer and opened there)")


def main():
    parser = argparse.ArgumentParser(prog="scripts/view", description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, help="SQLite file written by the runner")
    parser.add_argument("--run", default=None, help="only this run")
    parser.add_argument("--max-games", type=int, default=500, help="newest games to include (default 500)")
    parser.add_argument("--out", default=None, help="HTML file (default: data/view/<database>[-<run>].html)")
    parser.add_argument("--open", action="store_true", help="open the page in the default browser")
    parser.add_argument("--spoilers", action="store_true",
                        help="open a spectator database (shows games that were not broadcast yet)")
    args = parser.parse_args()
    if args.max_games < 1:
        raise c.ScriptError("--max-games must be at least 1")
    db_path = os.path.abspath(args.db)
    open_readonly(db_path).close()
    if has_broadcast(db_path) and not args.spoilers:
        raise c.ScriptError(
            f"{db_path} belongs to the spectator: it holds games that have not been broadcast yet. "
            "This page would show their results; add --spoilers to build it anyway"
        )
    if args.out:
        out = os.path.abspath(args.out)
        if os.path.isdir(out):
            raise c.ScriptError(f"--out {out} is a folder; give the name of the .html file")
        c.output_dir(os.path.dirname(out), "--out")
    else:
        folder = os.path.join(c.REPO_ROOT, "data", "view")
        stem = os.path.splitext(os.path.basename(db_path))[0] + (f"-{args.run}" if args.run else "")
        out = os.path.join(folder, stem + ".html")
    games, total = load_games(db_path, args.run, args.max_games)
    if not args.out:
        c.ensure_ignored_dir(folder)
    source = os.path.basename(db_path) + (f", run {args.run}" if args.run else "")
    path, shown = write_page(games, total, out, source), len(games)
    c.say(TAG, f"wrote {shown} of {total} games to {path}")
    if args.open:
        open_page(path)
    else:
        c.say(TAG, f"open it in a browser: {pathlib.Path(path).as_uri()}  (or add --open)")
    return 0


if __name__ == "__main__":
    sys.exit(c.main_wrapper(TAG, main))
