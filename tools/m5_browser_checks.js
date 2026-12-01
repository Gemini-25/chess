#!/usr/bin/env node
// Browser checks of the spectator (docs/m5-spectator.md 16.1), with
// Playwright and Chromium (development tools only; the product never needs
// them). Every check starts its own server on a free port with a tiny
// exhibition league (the --quick roster at a small B, 2 games at once) in a
// temporary database, and stops it at the end.
//
//   node tools/m5_browser_checks.js [--check all|latency|screens|spoilers|director|restart|challenge]
//                                   [--out DIR] [--budget 1000] [--moves 40] [--promotion-games 6]
//
// latency   a move is drawn on the live screen within 1 s of its due time
//           (desktop, Pixel 7 and iPhone 13 with the CPU 4x slower, a 150 ms
//           send delay line for the Wi-Fi), while the next round computes;
//           and once more over polling
// screens   every screen on desktop, iPhone 13 and Pixel 7 (light and dark):
//           no horizontal scrolling, no console error, no text under 14 px,
//           no tap target under 44 px on the phones; screenshots
//           (deviceScaleFactor 2) into --out; and screens switched every
//           0.25 s while every REST answer is held back 1.2 s leave no
//           console error and no stray redirect
// spoilers  with the broadcast paused at several points: every REST route,
//           every WebSocket channel, the poll ring and the DOM of every
//           screen show nothing past the true broadcast position (read from
//           the --test-hooks route /api/test/truth)
// director  with no click at all, the live screen shows a whole round: from
//           the intro through every game (pre-game card, live, post-game
//           card) to the outro with the standings and the next round
// restart   the server is killed (kill -9 / TerminateProcess) and started
//           again at once (no "already runs" refusal), then killed and kept
//           down for 7 s: an open live screen (WebSocket) and an open
//           multi-board screen (polling) follow the restarted server without
//           a reload (the WebSocket page is back on WebSocket)
// challenge a challenge played to its end on the desktop (mouse), Pixel 7
//           and iPhone 13 (touch), its moves made in turn by tap-tap and by
//           dragging the piece; on each: one illegal drop and one drop off
//           the board (the piece goes back, nothing is sent), a drag held
//           1.5 s across polls (the piece stays lifted), the target
//           squares while dragging, a promotion by drag when the game reaches
//           one, the board above the fold, squares of 44 px on the phones,
//           and on the phones no page scroll during a touch drag (with a
//           drag beside the board as the control that does scroll); a
//           promotion by drag and by tap-tap on a stubbed position (the page
//           computes no rules, so a made-up server answer is enough), with
//           a refused move (the reason shows on the board) and presses
//           right after a move while the next answer is held back (nothing
//           more is sent); another
//           screen sees "다른 화면에서 도전 중", cannot move, and scrolls;
//           the PGN button at the end. Screenshots of a drag in progress
//           (deviceScaleFactor 2) into --out
//
// Exit code 0 when every selected check passes. Needs the engine binary
// (engine/target/release/cec-engine or CEC_ENGINE) and Python 3.11+.
"use strict";

const { spawn, execSync } = require("child_process");
const fs = require("fs");
const net = require("net");
const os = require("os");
const path = require("path");

function loadPlaywright() {
  try {
    return require("playwright");
  } catch (e) {
    const root = execSync("npm root -g").toString().trim();
    return require(path.join(root, "playwright"));
  }
}
const { chromium, devices } = loadPlaywright();

const REPO = path.resolve(__dirname, "..");
const LEAGUE = path.join(REPO, "league");
const PYTHON = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");

function args() {
  const out = { check: "all", out: path.join(REPO, "data", "m5_browser"), budget: 1000, moves: 40, promotionGames: 6 };
  const argv = process.argv.slice(2);
  for (let i = 0; i < argv.length; i++) {
    const key = argv[i].replace(/^--/, "").replace(/-([a-z])/g, (m, c) => c.toUpperCase());
    if (key in out) out[key] = typeof out[key] === "number" ? Number(argv[++i]) : argv[++i];
  }
  return out;
}
const OPTS = args();
fs.mkdirSync(OPTS.out, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
function report(name, ok, detail) {
  results.push({ name, ok, detail });
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ": " + (typeof detail === "string" ? detail : JSON.stringify(detail)) : ""}`);
}

// -- the server ---------------------------------------------------------------------

function freePort() {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const port = srv.address().port;
      srv.close(() => resolve(port));
    });
  });
}

async function startServer(extra = [], { speed = 4, dir = null, port = null } = {}) {
  dir = dir || fs.mkdtempSync(path.join(os.tmpdir(), "cec-m5-"));
  port = port || await freePort();
  const argv = ["-m", "cec", "watch", "--quick", "--base-budget", String(OPTS.budget), "--jobs", "2",
    "--db", path.join(dir, "q.sqlite"), "--host", "127.0.0.1", "--port", String(port), "--no-open",
    "--speed", String(speed), "--test-hooks", ...extra];
  const proc = spawn(PYTHON, argv, { cwd: LEAGUE, env: Object.assign({}, process.env, { PYTHONUNBUFFERED: "1" }) });
  const server = { proc, dir, log: "", port: null };
  proc.stdout.on("data", (d) => { server.log += d.toString(); });
  proc.stderr.on("data", (d) => { server.log += d.toString(); });
  for (let i = 0; i < 300 && server.port === null; i++) {
    const m = server.log.match(/this PC:\s+http:\/\/127\.0\.0\.1:(\d+)\//);
    if (m) server.port = Number(m[1]);
    if (proc.exitCode !== null) throw new Error("the server ended:\n" + server.log);
    await sleep(100);
  }
  if (server.port === null) throw new Error("the server did not start:\n" + server.log);
  server.base = `http://127.0.0.1:${server.port}`;
  return server;
}

async function api(server, route, init) {
  const response = await fetch(server.base + route, init);
  const text = await response.text();
  let body = null;
  try { body = JSON.parse(text); } catch (e) { body = text; }
  return { status: response.status, body, text };
}

function post(server, route, body) {
  return api(server, route, {
    method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", Origin: server.base },
  });
}

async function stopServer(server) {
  try { await post(server, "/api/shutdown", {}); } catch (e) { /* already gone */ }
  for (let i = 0; i < 100 && server.proc.exitCode === null; i++) await sleep(100);
  if (server.proc.exitCode === null) server.proc.kill();
  for (let i = 0; i < 20 && server.proc.exitCode === null; i++) await sleep(100);
  try { fs.rmSync(server.dir, { recursive: true, force: true }); } catch (e) { /* a file still open on Windows */ }
}

async function truth(server) {
  return (await api(server, "/api/test/truth")).body;
}

async function waitFor(fn, timeoutMs, stepMs = 250) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    const value = await fn();
    if (value) return value;
    await sleep(stepMs);
  }
  return null;
}

// -- pages ----------------------------------------------------------------------------

const DEVICES = {
  desktop: { viewport: { width: 1280, height: 900 } },
  "iPhone 13": devices["iPhone 13"],
  "Pixel 7": devices["Pixel 7"],
};

async function newPage(browser, name, { scheme = "light", throttle = 1, scale = 2 } = {}) {
  const context = await browser.newContext(Object.assign({}, DEVICES[name], { colorScheme: scheme, deviceScaleFactor: scale }));
  const page = await context.newPage();
  page.errors = [];
  page.on("console", (m) => { if (m.type() === "error") page.errors.push(m.text()); });
  page.on("pageerror", (e) => page.errors.push(String(e)));
  if (throttle > 1) {
    const cdp = await context.newCDPSession(page);
    await cdp.send("Emulation.setCPUThrottlingRate", { rate: throttle });
  }
  return page;
}

function stats(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const at = (q) => sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))];
  return { n: sorted.length, p50: at(0.5), p95: at(0.95), max: sorted[sorted.length - 1] };
}

// Layout rules of a screen: no horizontal scrolling; on phones no text under
// 14 px and no tap target under 44 px (visible elements only).
async function layout(page, phone) {
  return page.evaluate((phone) => {
    const out = { scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth, smallText: [],
      smallTargets: [] };
    const visible = (el) => {
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
    };
    for (const el of document.querySelectorAll("body *")) {
      if (!visible(el) || el.closest("svg")) continue;
      const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
      if (own && parseFloat(getComputedStyle(el).fontSize) < 14) out.smallText.push(el.tagName + ":" + el.textContent.trim().slice(0, 20));
    }
    if (phone) {
      for (const el of document.querySelectorAll("button, a[href], select, input, summary")) {
        if (!visible(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.height < 43.5 || r.width < 43.5) out.smallTargets.push(el.tagName + ":" + (el.textContent || "").trim().slice(0, 20) + ` ${Math.round(r.width)}x${Math.round(r.height)}`);
      }
    }
    return out;
  }, phone);
}

// -- latency ----------------------------------------------------------------------------

async function checkLatency(browser) {
  const server = await startServer(["--autostart", "--assume-viewer", "--test-send-delay-ms", "150"], { speed: 1 });
  try {
    const pages = {
      desktop: await newPage(browser, "desktop", { scale: 1 }),
      "Pixel 7": await newPage(browser, "Pixel 7", { throttle: 4, scale: 1 }),
      "iPhone 13": await newPage(browser, "iPhone 13", { throttle: 4, scale: 1 }),
      "desktop (polling)": await newPage(browser, "desktop", { scale: 1 }),
    };
    for (const [name, page] of Object.entries(pages)) {
      const query = name.includes("polling") ? "?trace=1&transport=poll" : "?trace=1";
      await page.goto(`${server.base}/${query}#/live`);
    }
    const want = OPTS.moves;
    let computingSeen = false;
    const done = await waitFor(async () => {
      const t = await truth(server);
      // The next round must be computing while moves are measured.
      const next = t.round + 1;
      const computed = Object.values(t.computed).filter((c) => c.round === next).length;
      if (t.round >= 1 && computed < 6) computingSeen = true;
      const counts = await Promise.all(Object.values(pages).map((p) => p.evaluate(() => (window.__cecTrace || []).length)));
      return counts.every((n) => n >= want);
    }, 420000, 1000);
    for (const [name, page] of Object.entries(pages)) {
      const trace = await page.evaluate(() => window.__cecTrace || []);
      const delays = trace.map((e) => e.drawn - e.due);
      const s = delays.length ? stats(delays) : { n: 0 };
      const ok = !!done && s.n >= want && s.max < 1000 && page.errors.length === 0;
      report(`latency ${name}`, ok, Object.assign(s, { errors: page.errors.slice(0, 3) }));
    }
    report("latency measured while the next round was computing", computingSeen);
    for (const page of Object.values(pages)) await page.context().close();
  } finally {
    await stopServer(server);
  }
}

// -- screens -------------------------------------------------------------------------------

async function shoot(page, file, label, phone, problems) {
  await page.waitForTimeout(600);
  const lay = await layout(page, phone);
  const overflow = lay.scrollWidth > lay.innerWidth;
  if (overflow) problems.push(`${label}: page ${lay.scrollWidth}px wide in ${lay.innerWidth}px`);
  if (lay.smallText.length) problems.push(`${label}: text under 14px ${lay.smallText.slice(0, 3).join(", ")}`);
  if (lay.smallTargets.length) problems.push(`${label}: tap targets under 44px ${lay.smallTargets.slice(0, 3).join(", ")}`);
  await page.screenshot({ path: path.join(OPTS.out, file), fullPage: true });
  return file;
}

async function checkScreens(browser) {
  const server = await startServer(["--assume-viewer"], { speed: 6 });
  const shots = [];
  const problems = [];
  try {
    const combos = [["desktop", "light"], ["iPhone 13", "light"], ["Pixel 7", "light"], ["desktop", "dark"],
      ["iPhone 13", "dark"]];
    const pages = [];
    for (const [name, scheme] of combos) {
      const page = await newPage(browser, name, { scheme });
      pages.push({ page, name, scheme, phone: name !== "desktop", tag: `${name.replace(/ /g, "")}-${scheme}` });
    }
    let loads = 0;
    const each = async (hash, label, extra) => {
      for (const p of pages) {
        // A fresh load every time (a new query string), as a phone opening the page.
        loads += 1;
        await p.page.goto(`${server.base}/?load=${loads}#/${hash}`);
        await p.page.waitForTimeout(800);
        if (extra) await extra(p.page);
        shots.push(await shoot(p.page, `${p.tag}-${label}.png`, `${p.tag} ${label}`, p.phone, problems));
      }
    };
    // Before the start: the start card (with the QR code on this PC).
    await each("live", "start");
    await post(server, "/api/control", { action: "start" });
    // The short phases (intro, cards, outro) are held with the pause button
    // while the five pages are drawn; the clock pill then says 멈춤.
    const held = async (hash, label) => {
      await post(server, "/api/control", { action: "pause" });
      try { await each(hash, label); } finally { await post(server, "/api/control", { action: "resume" }); }
    };
    // Intro of round 1 (the round is computed first).
    await waitFor(async () => (await truth(server)).round_phase === "intro", 240000, 100);
    await held("live", "intro");
    await waitFor(async () => {
      const t = await truth(server);
      return t.focus && t.positions[t.focus] && t.positions[t.focus].phase === "pregame";
    }, 60000, 100);
    await held("live", "pregame");
    await waitFor(async () => {
      const t = await truth(server);
      return t.focus && t.positions[t.focus] && t.positions[t.focus].phase === "live" && t.positions[t.focus].visible_ply >= 20;
    }, 120000);
    await each("live", "live", async (page) => {
      // The board is above the fold (UI verification 5).
      const fold = await page.evaluate(() => {
        const b = document.querySelector("[data-testid=board]");
        const r = b ? b.getBoundingClientRect() : null;
        return r ? { bottom: Math.round(r.bottom + window.scrollY), height: window.innerHeight } : null;
      });
      if (!fold || fold.bottom > fold.height) problems.push(`live: board ends at ${fold && fold.bottom}px of ${fold && fold.height}px`);
    });
    await each("multi", "multi");
    await waitFor(async () => {
      const t = await truth(server);
      return t.focus && t.positions[t.focus] && t.positions[t.focus].phase === "postgame";
    }, 180000, 100);
    await held("live", "postgame");
    await waitFor(async () => (await api(server, "/api/games")).body.games.length >= 2, 120000);
    await each("standings", "standings", async (page) => {
      const d = await page.$("details.cross");
      if (d) await page.evaluate(() => document.querySelectorAll("details.cross").forEach((x) => { x.open = true; }));
    });
    await each("replay", "replay-list");
    const gid = (await api(server, "/api/games")).body.games[0].gid;
    await each(`replay/${gid}?ply=24`, "replay-game");
    await each("player", "player-list");
    const key = (await api(server, "/api/players")).body.players[0].key;
    await each(`player/${encodeURIComponent(key)}`, "player");
    await each("challenge", "challenge");
    await each("control", "control");
    await each("connect", "connect");
    await waitFor(async () => (await truth(server)).round_phase === "outro", 300000, 100);
    await held("live", "outro");
    let errors = 0;
    for (const p of pages) {
      errors += p.page.errors.length;
      if (p.page.errors.length) problems.push(`${p.tag}: console ${p.page.errors.slice(0, 2).join(" | ")}`);
      await p.page.context().close();
    }
    report("screens: desktop, iPhone 13 and Pixel 7 render every screen", problems.length === 0,
      problems.length ? problems.slice(0, 12) : `${shots.length} screenshots in ${OPTS.out}`);
    // Leaving a screen before its answer comes (a busy PC, a slow phone):
    // the late answer must not write into the next screen or move away
    // from it. Every REST answer is held back 1.2 s; the screens change
    // every 0.25 s.
    const racer = await newPage(browser, "desktop", { scale: 1 });
    await racer.route((url) => /^\/api\/(state|connect|games|game|player|players|challenge)$/.test(url.pathname),
      async (route) => { await sleep(1200); try { await route.continue(); } catch (e) { /* the page moved on */ } });
    const gid0 = (await api(server, "/api/games")).body.games[0].gid;
    const key0 = (await api(server, "/api/players")).body.players[0].key;
    const order = ["control", "connect", "replay", `replay/${gid0}`, "player", `player/${encodeURIComponent(key0)}`,
      "challenge", "live", "multi", "standings", "control", "connect"];
    await racer.goto(`${server.base}/#/live`);
    await racer.waitForTimeout(500);
    for (const hash of order) {
      await racer.evaluate((h) => { location.hash = `#/${h}`; }, hash);
      await racer.waitForTimeout(250);
    }
    await racer.waitForTimeout(3000);
    const landed = await racer.evaluate(() => ({ hash: location.hash, screen: window.__cecState.screen,
      connect: Boolean(document.querySelector("[data-testid=connect-screen]")) }));
    const raceOk = racer.errors.length === 0 && landed.hash === "#/connect" && landed.screen === "connect" && landed.connect;
    report("screens: switching screens before slow answers come (no console error, no stray redirect)", raceOk,
      { switches: order.length, landed, errors: racer.errors.slice(0, 3) });
    await racer.context().close();
  } finally {
    await stopServer(server);
  }
  return shots;
}

// -- spoilers ---------------------------------------------------------------------------------

function leagueGids() {
  const out = [];
  for (let r = 1; r <= 10; r++) for (let b = 1; b <= 3; b++) for (let g = 1; g <= 2; g++) {
    out.push(`s1/r${String(r).padStart(2, "0")}/d1/b${b}/g${g}`);
  }
  return out;
}

const PV_KEYS = new Set(["pv", "pv_short", "best_short", "best", "lines", "uci", "last", "move", "ref_best"]);
function stripPv(value) {
  if (Array.isArray(value)) return value.map(stripPv);
  if (value && typeof value === "object") {
    const out = {};
    for (const [k, v] of Object.entries(value)) if (!PV_KEYS.has(k)) out[k] = stripPv(v);
    return out;
  }
  return value;
}

function tokens(text) {
  return text.replace(/\d+\.(…)?/g, " ").replace(/…/g, " ").split(/[\s,·]+/).filter(Boolean);
}

// Three consecutive SANs past the shown position must not appear, unless the
// same three were already shown (a repetition).
function futureTriples(t) {
  const out = [];
  for (const [gid, c] of Object.entries(t.computed)) {
    if (!c.san) continue;
    const pos = t.positions[gid];
    const visible = pos && pos.phase !== "scheduled" && pos.phase !== "pregame" ? pos.visible_ply : 0;
    if (pos && (pos.phase === "postgame" || pos.phase === "done")) continue;
    const shown = c.san.slice(0, visible).join(" ");
    for (let i = visible; i + 3 <= c.san.length; i++) {
      const triple = c.san.slice(i, i + 3).join(" ");
      if (!shown.includes(triple)) out.push({ gid, triple });
    }
  }
  return out;
}

async function checkSpoilers(browser) {
  const server = await startServer(["--autostart", "--assume-viewer"], { speed: 6 });
  const violations = [];
  let checkpoints = 0;
  let collected = 0;
  try {
    const gids = leagueGids();
    // A collector subscribed to every channel, the whole time.
    const collector = await newPage(browser, "desktop", { scale: 1 });
    await collector.goto(`${server.base}/#/connect`);
    await collector.evaluate((gids) => {
      window.__all = [];
      const ws = new WebSocket(`ws://${location.host}/ws`);
      ws.onmessage = (e) => window.__all.push(JSON.parse(e.data));
      ws.onopen = () => {
        const channels = ["round", "multi", "standings", "notices", "control"].concat(gids.map((g) => `live:${g}`));
        for (let i = 0; i < channels.length; i += 16) ws.send(JSON.stringify({ type: "sub", channels: channels.slice(i, i + 16) }));
        ws.send(JSON.stringify({ type: "visible", visible: true }));
      };
    }, gids);
    const viewer = await newPage(browser, "desktop", { scale: 1 });
    const missing = await api(server, "/api/game?gid=s1/r99/d9/b9/g9");
    const targets = [
      (t) => t.round_phase === "intro",
      (t) => t.focus && t.positions[t.focus] && t.positions[t.focus].phase === "pregame",
      (t) => t.focus && t.positions[t.focus] && t.positions[t.focus].phase === "live" && t.positions[t.focus].visible_ply >= 6,
      (t) => t.focus && t.positions[t.focus] && t.positions[t.focus].phase === "live" && t.positions[t.focus].visible_ply >= 30,
      (t) => t.focus && t.positions[t.focus] && t.positions[t.focus].phase === "postgame",
      (t) => Object.values(t.positions).some((p) => p.phase === "done") &&
        Object.values(t.positions).some((p) => p.phase === "live"),
      (t) => t.round_phase === "outro",
      (t) => t.round >= 2 && t.round_phase === "live",
    ];
    for (const target of targets) {
      const reached = await waitFor(async () => target(await truth(server)), 300000, 150);
      if (!reached) { violations.push("a checkpoint was not reached in time"); continue; }
      await post(server, "/api/control", { action: "pause" });
      await sleep(500);
      const t = await truth(server);
      checkpoints += 1;
      const where = `checkpoint ${checkpoints} (round ${t.round} ${t.round_phase})`;
      const done = (gid) => t.positions[gid] && ["postgame", "done"].includes(t.positions[gid].phase);
      const texts = [];
      // REST: games.
      for (const gid of gids) {
        const r = await api(server, `/api/game?gid=${encodeURIComponent(gid)}`);
        const pos = t.positions[gid];
        if (!pos) {
          if (r.status !== missing.status || r.text !== missing.text) violations.push(`${where}: ${gid} is not introduced but answers ${r.status}`);
          continue;
        }
        if (r.status !== 200) { violations.push(`${where}: ${gid} ${r.status}`); continue; }
        texts.push(JSON.stringify(stripPv(r.body)));
        const shownPly = ["scheduled", "pregame"].includes(pos.phase) ? 0 : pos.visible_ply;
        if (r.body.moves.length !== shownPly) violations.push(`${where}: ${gid} shows ${r.body.moves.length} moves at ${shownPly}`);
        if ((r.body.header.result !== null) !== done(gid)) violations.push(`${where}: ${gid} result shown in ${pos.phase}`);
        for (const c of r.body.comments) {
          if (c.kind === "result" && !done(gid)) violations.push(`${where}: ${gid} result line before the result`);
          if (c.ply > shownPly && c.kind !== "result") violations.push(`${where}: ${gid} comment of ply ${c.ply} at ${shownPly}`);
        }
      }
      // REST: rounds, list, standings, players, poll.
      for (let k = 1; k <= 11; k++) {
        const r = await api(server, `/api/round?index=${k}`);
        if (k > t.round && r.status !== 404) violations.push(`${where}: round ${k} answers before its intro`);
        if (r.status === 200) texts.push(JSON.stringify(stripPv(r.body)));
      }
      const list = (await api(server, "/api/games")).body.games;
      for (const g of list) if (!t.positions[g.gid] || t.positions[g.gid].phase !== "done") violations.push(`${where}: ${g.gid} in the replay list before it is done`);
      const st = (await api(server, "/api/standings")).body;
      const shownResults = Object.keys(t.positions).filter(done).length;
      const played = st.divisions.reduce((n, d) => n + d.rows.reduce((m, r) => m + r.played, 0), 0) / 2;
      if (played !== shownResults) violations.push(`${where}: standings count ${played} games, ${shownResults} shown`);
      texts.push(JSON.stringify(st));
      const poll = (await api(server, `/api/poll?since=0&channels=${encodeURIComponent(["round", "multi", "standings", "notices"].concat(gids.map((g) => "live:" + g)).join(","))}&visible=0`)).body;
      texts.push(JSON.stringify(stripPv(poll.messages || [])));
      // REST: the polling snapshots (the same messages a WebSocket screen
      // gets) and the player pages (games whose broadcast is over only).
      for (const ch of ["state", "round", "multi", "standings", "notices"].concat(gids.map((g) => "live:" + g))) {
        const r = await api(server, `/api/snapshot?ch=${encodeURIComponent(ch)}`);
        if (r.status !== 200) { violations.push(`${where}: snapshot ${ch} ${r.status}`); continue; }
        texts.push(JSON.stringify(stripPv(r.body.messages)));
        if (ch.startsWith("live:")) {
          const gid = ch.slice(5);
          const pos = t.positions[gid];
          const m = r.body.messages[0] || {};
          if (!pos && m.type !== "error") violations.push(`${where}: snapshot of unlisted ${gid}`);
          if (pos && m.type === "game") {
            const shownPly = ["scheduled", "pregame"].includes(pos.phase) ? 0 : pos.visible_ply;
            if (m.moves.length !== shownPly) violations.push(`${where}: snapshot ${gid} ${m.moves.length} moves at ${shownPly}`);
            if ((m.header.result !== null) !== done(gid)) violations.push(`${where}: snapshot ${gid} result in ${pos.phase}`);
          }
        }
      }
      for (const p of (await api(server, "/api/players")).body.players) {
        const r = await api(server, `/api/player?key=${encodeURIComponent(p.key)}`);
        if (r.status !== 200) { violations.push(`${where}: player ${p.key} ${r.status}`); continue; }
        texts.push(JSON.stringify(r.body));
        for (const g of r.body.recent) {
          if (!t.positions[g.gid] || t.positions[g.gid].phase !== "done") violations.push(`${where}: player ${p.key} lists ${g.gid} before it is done`);
        }
        const doneOfPlayer = list.filter((g) => g.white === p.key || g.black === p.key).length;
        if (r.body.record.games !== doneOfPlayer) violations.push(`${where}: player ${p.key} counts ${r.body.record.games} games, ${doneOfPlayer} done`);
      }
      const banned = ["flaw", "pack_level", "base_abilities", "profile_hash", "done_seq", "fingerprint", "wall_ms", "cpu_ms", "adjudication_log", "game_id", "template"];
      for (const text of texts.concat(JSON.stringify((await api(server, "/api/players")).body))) {
        for (const key of banned) if (text.includes(`"${key}"`)) violations.push(`${where}: key ${key} sent`);
      }
      // WebSocket messages received so far.
      const all = await collector.evaluate(() => window.__all);
      collected = all.length;
      for (const m of all) {
        if (!m.gid || !t.positions[m.gid]) {
          if (m.gid && ["move", "think", "comment", "phase"].includes(m.type)) violations.push(`${where}: ${m.type} of unlisted ${m.gid}`);
          continue;
        }
        const pos = t.positions[m.gid];
        if (m.type === "move" && m.ply > pos.visible_ply) violations.push(`${where}: move ${m.gid} ${m.ply} > ${pos.visible_ply}`);
        if (m.type === "think" && (m.ply > pos.visible_ply + 1 || "lines" in m)) violations.push(`${where}: think ${m.gid} ${m.ply}`);
        if ((m.type === "phase" || m.type === "game") && m.header && m.header.result && !done(m.gid)) violations.push(`${where}: result of ${m.gid} sent`);
        if (m.type === "comment" && m.kind === "result" && !done(m.gid)) violations.push(`${where}: result line of ${m.gid} sent`);
      }
      texts.push(JSON.stringify(stripPv(all.filter((m) => m.type !== "game"))));
      // The DOM of every screen (hidden elements too, data-pv text left out).
      for (const hash of ["live", "multi", "standings", "replay", "control", "connect"].concat(list.length ? [`replay/${list[0].gid}`] : [])) {
        await viewer.goto(`${server.base}/#/${hash}`);
        await viewer.waitForTimeout(700);
        const dom = await viewer.evaluate(() => {
          const clone = document.body.cloneNode(true);
          clone.querySelectorAll("[data-pv]").forEach((el) => el.remove());
          const attrs = [];
          clone.querySelectorAll("*").forEach((el) => {
            for (const a of el.attributes) if (/^(title|aria-|data-)/.test(a.name)) attrs.push(a.value);
          });
          return clone.textContent + " " + attrs.join(" ");
        });
        texts.push(dom);
        if (hash === "live") {
          const shown = await viewer.evaluate(() => ({ gid: window.__cecState.gid,
            result: (document.querySelector("[data-testid=game-result]") || {}).textContent || "" }));
          if (shown.gid && shown.result.trim() && !done(shown.gid)) violations.push(`${where}: live screen shows the result of ${shown.gid}`);
        }
      }
      // Three future moves of any unfinished game, anywhere.
      const joined = texts.map((x) => " " + tokens(x).join(" ") + " ").join("\n");
      for (const { gid, triple } of futureTriples(t)) {
        if (joined.includes(" " + triple + " ")) violations.push(`${where}: future moves of ${gid} (${triple}) visible`);
      }
      await post(server, "/api/control", { action: "resume" });
    }
    // The terminal: no results, no move numbers.
    const terminal = server.log.split("\n").filter((l) => /\b(1-0|0-1|1\/2-1\/2)\b|\bply\b|move \d+/.test(l));
    if (terminal.length) violations.push(`terminal: ${terminal.slice(0, 2).join(" | ")}`);
    if (viewer.errors.length) violations.push(`console: ${viewer.errors.slice(0, 2).join(" | ")}`);
    report("spoilers: nothing shown past the broadcast position", violations.length === 0,
      violations.length ? violations.slice(0, 12) : `${checkpoints} checkpoints, ${collected} WebSocket messages, ${gids.length} games asked each time`);
    await collector.context().close();
    await viewer.context().close();
  } finally {
    await stopServer(server);
  }
}

// -- director ------------------------------------------------------------------------------------

async function checkDirector(browser) {
  // No --assume-viewer: the page is the watching screen. No click at all.
  const server = await startServer(["--autostart"], { speed: 8 });
  try {
    const page = await newPage(browser, "desktop", { scale: 1 });
    await page.goto(`${server.base}/#/live`);
    const samples = [];
    const end = Date.now() + 420000;
    let phase = "before";
    while (Date.now() < end) {
      const s = await page.evaluate(() => {
        const st = window.__cecState;
        const overlay = document.querySelector("[data-testid=card]");
        return { t: Date.now(), gid: st.gid, card: st.card, phase: st.phase, round: st.roundIndex, roundPhase: st.roundPhase,
          since: st.since || 0, clock: st.clock,
          standings: overlay && !overlay.hidden ? overlay.querySelectorAll(".mini-table li").length : 0 };
      });
      if (phase === "before" && s.round === 1 && (s.roundPhase === "intro" || s.roundPhase === "live")) phase = "round";
      if (phase === "round") samples.push(s);
      if (phase === "round" && s.round === 2) break;
      await sleep(500);
    }
    const inRound = samples.filter((s) => s.round === 1);
    const bad = inRound.filter((s) => {
      if (["intro", "pregame", "postgame", "outro"].includes(s.card)) return false;
      if (s.phase === "live" && s.gid) return false;
      return s.t - s.since > 600;  // just switching games: the next game's snapshot is on its way
    });
    const followed = [...new Set(inRound.filter((s) => s.gid).map((s) => s.gid))];
    const cards = new Set(inRound.map((s) => s.card));
    const outro = inRound.filter((s) => s.card === "outro");
    const t = await truth(server);
    const ok = inRound.length > 10 && bad.length === 0 && followed.length >= 2 && cards.has("intro") &&
      cards.has("pregame") && cards.has("postgame") && outro.length > 0 && outro.some((s) => s.standings > 0) &&
      samples.some((s) => s.round === 2) && page.errors.length === 0;
    report("director: a whole round with no click", ok, {
      samples: inRound.length, bad: bad.length, games: followed.length, cards: [...cards],
      outroWithStandings: outro.some((s) => s.standings > 0), nextRound: samples.some((s) => s.round === 2),
      switches: t.switches.map((x) => x[3]), errors: page.errors.slice(0, 2),
    });
    await page.context().close();
  } finally {
    await stopServer(server);
  }
}

// -- restart ----------------------------------------------------------------------------------------

async function checkRestart(browser) {
  let server = await startServer(["--autostart"], { speed: 4 });
  const { dir, port } = server;
  try {
    const wsPage = await newPage(browser, "desktop", { scale: 1 });
    const pollPage = await newPage(browser, "desktop", { scale: 1 });
    const pollLive = await newPage(browser, "Pixel 7", { scale: 1 });
    await wsPage.goto(`${server.base}/#/live`);
    await pollPage.goto(`${server.base}/?transport=poll#/multi`);
    await pollLive.goto(`${server.base}/?transport=poll#/live`);
    await waitFor(async () => {
      const t = await truth(server);
      return t.round_phase === "live" && Object.values(t.positions).some((p) => p.phase === "live" && p.visible_ply > 6);
    }, 240000, 500);
    const view = (page) => page.evaluate(() => ({
      transport: window.__cecState.transport, clock: window.__cecState.clock, round: window.__cecState.roundIndex,
      boards: document.querySelectorAll(".cell svg").length, gid: window.__cecState.gid || null,
      moves: document.querySelectorAll("[data-testid=moves] [data-ply]").length,
    }));
    // 1: killed, started again at once
    server.proc.kill("SIGKILL");
    await sleep(300);
    server = await startServer([], { speed: 4, dir, port });
    const refused = /already runs|is starting on this database/.test(server.log);
    report("restart: a server killed a moment ago is replaced at once", !refused, refused ? server.log.slice(-300) : "");
    await sleep(3000);
    // 2: killed, 7 s down, started again
    server.proc.kill("SIGKILL");
    await sleep(7000);
    server = await startServer([], { speed: 4, dir, port });
    let state = null;
    const ok = await waitFor(async () => {
      const t = await truth(server);
      const a = await view(wsPage);
      const b = await view(pollPage);
      const c = await view(pollLive);
      state = { t: [t.clock, t.round], ws: a, pollMulti: b, pollLive: c };
      return a.transport === "ws" && [a, b, c].every((v) => v.clock === t.clock && v.round === t.round) && b.boards > 0;
    }, 40000, 1000);
    const pick = (v) => ({ gid: v.gid, moves: v.moves });
    const before = { ws: pick(await view(wsPage)), poll: pick(await view(pollLive)) };
    await sleep(10000);
    const after = { ws: pick(await view(wsPage)), poll: pick(await view(pollLive)) };
    const t = await truth(server);
    // Moving on: more moves of the same game, or the director's next game
    // (a game can end inside the 10 s, and the screen then follows another
    // one: its move count is not comparable with the first game's).
    const onAir = (gid) => Boolean(gid && t.positions[gid] && ["pregame", "live", "postgame"].includes(t.positions[gid].phase));
    const moved = (b, a) => (a.gid === b.gid && a.moves > b.moves) || (a.gid !== b.gid && onAir(a.gid));
    const moving = t.round_phase !== "live" || moved(before.ws, after.ws) || moved(before.poll, after.poll);
    report("restart: open screens follow a restarted server (WebSocket again, polling with fresh sequences)",
      Boolean(ok) && moving, { state, before, after, phase: t.round_phase });
    for (const page of [wsPage, pollPage, pollLive]) await page.context().close();
  } finally {
    await stopServer(server);
  }
}

// -- challenge --------------------------------------------------------------------------------------

const lerp = (a, b, k) => [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k];

async function cdpOf(page) {
  if (!page.cdpSession) page.cdpSession = await page.context().newCDPSession(page);
  return page.cdpSession;
}

// A pointer path through `points` (CSS pixels of the viewport): the mouse
// with its button down on the desktop, one finger on the phones. `mid` runs
// while the pointer is down, `midAt` of the way along, after two frames
// (Chromium hands pointer moves to the page once a frame).
async function dragPath(page, phone, points, { mid = null, midAt = 0.5, steps = 8 } = {}) {
  const path = [points[0]];
  for (let i = 1; i < points.length; i++) {
    for (let k = 1; k <= steps; k++) path.push(lerp(points[i - 1], points[i], k / steps));
  }
  const half = Math.max(1, Math.round((path.length - 1) * midAt));
  const settle = async () => {
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    await mid();
  };
  if (!phone) {
    await page.mouse.move(...path[0]);
    await page.mouse.down();
    for (let i = 1; i < path.length; i++) {
      await page.mouse.move(...path[i]);
      if (mid && i === half) await settle();
    }
    await page.mouse.up();
    return;
  }
  const cdp = await cdpOf(page);
  const touch = (type, p) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: p ? [{ x: p[0], y: p[1] }] : [] });
  await touch("touchStart", path[0]);
  for (let i = 1; i < path.length; i++) {
    await touch("touchMove", path[i]);
    if (mid && i === half) await settle();
  }
  await touch("touchEnd", null);
}

async function boardGeometry(page, flipped) {
  const box = await page.$eval("[data-testid=challenge-screen] svg.board", (el) => {
    const r = el.getBoundingClientRect();
    return [r.left, r.top, r.width, r.height];
  });
  const at = (sq) => {
    const f = "abcdefgh".indexOf(sq[0]);
    const r = Number(sq[1]);
    const col = flipped ? 7 - f : f;
    const row = flipped ? r - 1 : 8 - r;
    return [box[0] + ((70 + col * 100) / 840) * box[2], box[1] + ((70 + row * 100) / 840) * box[3]];
  };
  return { box, at, square: (box[2] * 100) / 840 };
}

function piecesOf(fen) {
  const out = {};
  const ranks = fen.split(" ")[0].split("/");
  for (let r = 0; r < 8; r++) {
    let f = 0;
    for (const ch of ranks[r] || "") {
      if (/\d/.test(ch)) f += Number(ch);
      else { out["abcdefgh"[f] + (8 - r)] = ch; f += 1; }
    }
  }
  return out;
}

const pick = (list) => list[Math.floor(Math.random() * list.length)];

// The move of the test player: a promotion when there is one, else half the
// time a move of its most advanced pawn (to reach a promotion now and then),
// else any legal move. All from the legal list the server sent.
function chooseMove(s, pawnBias = 0.5) {
  const promotions = s.legal.filter((m) => m.length === 5);
  if (promotions.length) return pick(promotions);
  const pieces = piecesOf(s.fen);
  const pawn = s.user_color === "w" ? "P" : "p";
  const advance = (m) => (s.user_color === "w" ? Number(m[1]) : 9 - Number(m[1]));
  const pawnMoves = s.legal.filter((m) => pieces[m.slice(0, 2)] === pawn);
  if (pawnMoves.length && Math.random() < pawnBias) {
    const best = Math.max(...pawnMoves.map(advance));
    return pick(pawnMoves.filter((m) => advance(m) === best));
  }
  return pick(s.legal);
}

async function boardUi(page, square) {
  return page.evaluate((sq) => {
    const scr = document.querySelector("[data-testid=challenge-screen]");
    const el = sq ? scr.querySelector(`svg.board use[data-sq="${sq}"]`) : null;
    return { ui: window.__cecState.challengeUi || {}, plies: (window.__cecState.challenge || {}).plies,
      piece: el ? el.getAttribute("href") : null, resting: Boolean(el) && !el.getAttribute("transform") && !el.classList.contains("dragging"),
      lifted: scr.querySelectorAll("svg.board use.dragging").length, targets: scr.querySelectorAll("svg.board .target").length,
      hover: scr.querySelectorAll("svg.board .hover[visibility=visible]").length,
      note: (scr.querySelector("[data-testid=ch-note]") || {}).textContent || "", scrollY: window.scrollY,
      promo: !scr.querySelector("[data-testid=ch-promo]").hidden };
  }, square);
}

// A drag held still for `holdMs` (longer than two polls of the challenge
// screen): the piece must stay lifted under the pointer the whole time (a
// poll with the same position must not redraw the board), then go back to
// its square when released there (no move is sent).
async function heldDrag(page, phone, geo, from, posts, holdMs = 1500) {
  const polls = [];
  const onRequest = (r) => { if (r.method() === "GET" && r.url().includes("/api/challenge?")) polls.push(Date.now()); };
  page.on("request", onRequest);
  const start = geo.at(from);
  const centre = [geo.box[0] + geo.box[2] / 2, geo.box[1] + geo.box[3] / 2];
  const away = [start[0] + Math.sign(centre[0] - start[0] || 1) * geo.square * 0.6,
    start[1] + Math.sign(centre[1] - start[1] || 1) * geo.square * 0.6];
  const there = [];
  const back = [];
  for (let k = 1; k <= 6; k++) { there.push(lerp(start, away, k / 6)); back.push(lerp(away, start, k / 6)); }
  const before = posts.length;
  let move;
  let end;
  if (!phone) {
    move = (p) => page.mouse.move(...p);
    await page.mouse.move(...start);
    await page.mouse.down();
    end = () => page.mouse.up();
  } else {
    const cdp = await cdpOf(page);
    const touch = (type, p) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: p ? [{ x: p[0], y: p[1] }] : [] });
    await touch("touchStart", start);
    move = (p) => touch("touchMove", p);
    end = () => touch("touchEnd", null);
  }
  for (const p of there) await move(p);
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  const samples = [];
  const pollsBefore = polls.length;
  const t0 = Date.now();
  while (Date.now() - t0 < holdMs) {
    const ui = await boardUi(page, null);
    samples.push(ui.lifted === 1 && ui.ui.dragging ? 1 : 0);
    await page.waitForTimeout(100);
  }
  const pollsDuring = polls.length - pollsBefore;
  for (const p of back) await move(p);
  await end();
  page.off("request", onRequest);
  await page.waitForTimeout(400);
  const ui = await boardUi(page, from);
  const out = { from, samples: samples.join(""), pollsDuring, sent: posts.length - before, back: ui.resting, note: ui.note };
  out.ok = samples.length >= 10 && samples.every((v) => v === 1) && pollsDuring >= 1 && out.sent === 0 && out.back &&
    !ui.note && ui.lifted === 0;
  return out;
}

async function playChallenge(page, deviceName, colour, { pawnBias = 0.5, probes = true } = {}) {
  const phone = deviceName !== "desktop";
  const tag = deviceName.replace(/ /g, "");
  const posts = [];
  page.on("request", (r) => { if (r.method() === "POST" && r.url().includes("/api/challenge/move")) posts.push(r.postData()); });
  await page.goto(`${page.base}/#/challenge`);
  await page.waitForSelector("[data-testid=ch-start]:not([disabled])", { timeout: 20000 });
  await page.click(`[data-testid=ch-colour-${colour}]`);
  await page.click("[data-testid=ch-start]");
  const tap = phone ? (x, y) => page.touchscreen.tap(x, y) : (x, y) => page.mouse.click(x, y);
  const out = { userMoves: 0, taps: 0, drags: 0, promotions: [], problems: [] };
  for (let i = 0; i < 400; i++) {
    const st = await (await page.waitForFunction(() => {
      const c = window.__cecState.challenge;
      return c && (c.outcome || (c.turn === "user" && c.legal > 0)) ? c : null;
    }, null, { timeout: 120000 })).jsonValue();
    if (st.outcome) return Object.assign(out, { outcome: st.outcome, plies: st.plies, posts: posts.length });
    const token = await page.evaluate(() => sessionStorage.getItem("cec-challenge"));
    const s = await page.evaluate(async (t) => (await fetch(`/api/challenge?token=${t}`)).json(), token);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(150);
    const geo = await boardGeometry(page, s.user_color === "b");
    const { at } = geo;
    const sq = geo.square;
    if (probes && out.userMoves === 1 && !out.illegalDrop) {
      // Once a game, on the user's turn: the layout, an illegal drop, a drop
      // off the board and (phones) the scroll probe. None of them moves.
      const fold = await page.evaluate(() => {
        const b = document.querySelector("[data-testid=challenge-screen] svg.board").getBoundingClientRect();
        return { bottom: Math.round(b.bottom), height: window.innerHeight,
          touchAction: getComputedStyle(document.querySelector("[data-testid=challenge-screen] svg.board")).touchAction };
      });
      out.fold = fold;
      out.squarePx = Math.round(sq * 10) / 10;
      const lay = await layout(page, phone);
      if (lay.scrollWidth > lay.innerWidth) out.problems.push(`page ${lay.scrollWidth}px wide in ${lay.innerWidth}px`);
      if (lay.smallText.length) out.problems.push(`text under 14px ${lay.smallText.slice(0, 3).join(", ")}`);
      if (lay.smallTargets.length) out.problems.push(`tap targets under 44px ${lay.smallTargets.slice(0, 3).join(", ")}`);
      if (fold.bottom > fold.height) out.problems.push(`board ends at ${fold.bottom}px of ${fold.height}px`);
      if (phone && sq < 44) out.problems.push(`squares of ${sq.toFixed(1)}px`);
      if (fold.touchAction !== "none") out.problems.push(`touch-action ${fold.touchAction} on the user's turn`);
      const from = pick([...new Set(s.legal.map((m) => m.slice(0, 2)))]);
      const targets = new Set(s.legal.filter((m) => m.slice(0, 2) === from).map((m) => m.slice(2, 4)));
      const squares = [];
      for (const f of "abcdefgh") for (let r = 1; r <= 8; r++) squares.push(f + r);
      const bad = pick(squares.filter((x) => x !== from && !targets.has(x)));
      let before = posts.length;
      await dragPath(page, phone, [at(from), at(bad)]);
      await page.waitForTimeout(1000);
      let ui = await boardUi(page, from);
      out.illegalDrop = { from, to: bad, back: ui.resting, sent: posts.length - before, plies: ui.plies, note: ui.note,
        ok: ui.resting && posts.length === before && ui.plies === s.moves.length && Boolean(ui.note) && ui.lifted === 0 };
      if (phone) {
        // The scroll probe: room below the page so it could scroll, then one
        // finger drags the piece up the board and back to its square (no
        // move); the control drags the same way beside the board.
        await page.evaluate(() => {
          const d = document.createElement("div");
          d.id = "probe-room";
          d.style.height = "2000px";
          document.body.appendChild(d);
          window.scrollTo(0, 0);
        });
        await page.waitForTimeout(200);
        const start = at(from);
        const up = [start[0], Math.max(geo.box[1] + sq * 0.6, start[1] - 3 * sq)];
        let midScroll = null;
        before = posts.length;
        await dragPath(page, phone, [start, up, start], { mid: async () => { midScroll = (await boardUi(page, from)).scrollY; } });
        await page.waitForTimeout(500);
        ui = await boardUi(page, from);
        const piece = { midScrollY: midScroll, endScrollY: ui.scrollY, sent: posts.length - before, back: ui.resting };
        const side = await page.$eval("[data-testid=ch-status]", (el) => { const r = el.getBoundingClientRect(); return [r.left + 20, r.top + r.height / 2]; });
        await dragPath(page, phone, [side, [side[0], side[1] - 3 * sq]]);
        await page.waitForTimeout(800);
        const control = (await boardUi(page, null)).scrollY;
        await page.evaluate(() => { document.getElementById("probe-room").remove(); window.scrollTo(0, 0); });
        await page.waitForTimeout(300);
        out.scroll = { piece, controlScrollY: control,
          ok: piece.midScrollY === 0 && piece.endScrollY === 0 && piece.sent === 0 && piece.back && control > 20 };
      }
      // Off the board: below it on the phones, beside it on the desktop.
      const off = phone ? [at(from)[0], geo.box[1] + geo.box[3] + 30] : [geo.box[0] + geo.box[2] + 40, at(from)[1]];
      before = posts.length;
      await dragPath(page, phone, [at(from), off]);
      await page.waitForTimeout(600);
      ui = await boardUi(page, from);
      out.offBoard = { from, back: ui.resting, sent: posts.length - before, selected: ui.ui.selected,
        ok: ui.resting && posts.length === before && !ui.ui.selected && ui.lifted === 0 };
      out.heldDrag = await heldDrag(page, phone, geo, from, posts);
    }
    const move = chooseMove(s, pawnBias);
    const promotion = move.length === 5;
    const byDrag = promotion || out.userMoves % 2 === 0;
    if (byDrag) {
      let mid = null;
      const first = probes && out.drags === 0;
      await dragPath(page, phone, [at(move.slice(0, 2)), at(move.slice(2, 4))], {
        midAt: 0.75,
        mid: async () => {
          mid = await boardUi(page, null);
          if (first) await page.screenshot({ path: path.join(OPTS.out, `challenge-drag-${tag}.png`) });
        },
      });
      out.drags += 1;
      if (first) {
        out.midDrag = { dragging: mid.ui.dragging, over: mid.ui.over, targets: mid.targets, hover: mid.hover, lifted: mid.lifted,
          ok: mid.ui.dragging && mid.targets > 0 && mid.lifted === 1 && mid.hover === 1 };
      }
    } else {
      const ui = await boardUi(page, null);
      if (ui.ui.selected !== move.slice(0, 2)) await tap(...at(move.slice(0, 2)));
      await tap(...at(move.slice(2, 4)));
      out.taps += 1;
    }
    if (promotion) {
      await page.waitForSelector("[data-testid=ch-promo]:not([hidden])", { timeout: 5000 });
      const ui = await boardUi(page, move.slice(2, 4));
      await page.click(`#ch-promo button[data-move="${move}"]`);
      out.promotions.push({ move, byDrag, picker: ui.promo, pawnOnTarget: /pc-p$/.test(ui.piece || "") });
    }
    out.userMoves += 1;
    try {
      await page.waitForFunction((n) => {
        const c = window.__cecState.challenge;
        return c && (c.plies > n || c.outcome);
      }, s.moves.length, { timeout: 60000 });
    } catch (e) {
      const ui = await boardUi(page, move.slice(0, 2));
      const page_ = await page.evaluate(() => window.__cecState.challenge);
      throw new Error(`${deviceName}: move ${move} by ${byDrag ? "drag" : "tap"} not taken: ` +
        JSON.stringify({ plies: s.moves.length, posts: posts.length, userMoves: out.userMoves, ui, page: page_ }));
    }
  }
  return Object.assign(out, { outcome: null });
}

// The promotion on a stubbed server answer: by drag (with the picker's
// cancel first) and by tap-tap. Nothing reaches the server's challenge.
async function promotionStub(browser, server, name, playerKey) {
  const phone = name !== "desktop";
  const page = await newPage(browser, name, { scale: 2 });
  const base = { type: "challenge", available: true, active: true, id: 9999, owner: true, player: playerKey, user_color: "w",
    fen: "8/4P3/8/8/8/8/8/4K2k w - - 0 1", moves: [], san: [], check: false, turn: "user",
    legal: ["e7e8q", "e7e8r", "e7e8b", "e7e8n", "e1d1", "e1d2", "e1e2", "e1f1", "e1f2"],
    result: null, termination: null, outcome: null, budget: { base: 1000, inc: 0 } };
  let state = base;
  let slow = false;    // hold every GET answer back 1 s (the double-move window)
  let refuse = false;  // refuse the next move as the server does
  const sent = [];
  await page.route((url) => url.pathname === "/api/challenge", async (route) => {
    const body = JSON.stringify(state);
    if (slow) await new Promise((r) => setTimeout(r, 1000));
    await route.fulfill({ contentType: "application/json", body }).catch(() => {});
  });
  await page.route((url) => url.pathname === "/api/challenge/move", (route) => {
    const uci = JSON.parse(route.request().postData()).uci;
    sent.push(uci);
    if (refuse) {
      refuse = false;
      route.fulfill({ status: 400, contentType: "application/json",
        body: JSON.stringify({ type: "error", code: "not_your_turn", text: "상대 차례입니다" }) });
      return;
    }
    // (Only the promotions are expected; any other move is recorded and
    // makes a plain new position, so a wrong send fails the check, not the script.)
    const piece = uci.length === 5 ? uci[4].toUpperCase() : null;
    state = Object.assign({}, base, { fen: piece ? `4${piece}3/8/8/8/8/8/8/4K2k b - - 0 1` : "8/4P3/8/8/8/8/8/3K3k b - - 1 1",
      moves: [uci], san: [piece ? `e8=${piece}` : uci], turn: "engine", legal: [] });
    route.fulfill({ contentType: "application/json", body: '{"type":"ok"}' });
  });
  const tap = phone ? (x, y) => page.touchscreen.tap(x, y) : (x, y) => page.mouse.click(x, y);
  const out = { name };
  try {
    // By drag: cancel once, then the knight.
    await page.goto(`${server.base}/#/challenge`);
    await page.waitForFunction(() => window.__cecState.challenge && window.__cecState.challenge.legal > 0);
    await page.waitForTimeout(300);
    let geo = await boardGeometry(page, false);
    await dragPath(page, phone, [geo.at("e7"), geo.at("e8")]);
    await page.waitForSelector("[data-testid=ch-promo]:not([hidden])", { timeout: 5000 });
    const picker = await page.evaluate(() => {
      const box = document.querySelector("[data-testid=ch-promo]");
      const buttons = [...box.querySelectorAll("button")].map((b) => { const r = b.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height), Math.round(r.bottom)]; });
      return { buttons, height: window.innerHeight };
    });
    const onTarget = await boardUi(page, "e8");
    const lay = await layout(page, phone);
    await page.click("[data-testid=ch-promo-cancel]");
    await page.waitForTimeout(200);
    const cancelled = await boardUi(page, "e7");
    await dragPath(page, phone, [geo.at("e7"), geo.at("e8")]);
    await page.waitForSelector("[data-testid=ch-promo]:not([hidden])", { timeout: 5000 });
    await page.screenshot({ path: path.join(OPTS.out, `challenge-promotion-${name.replace(/ /g, "")}.png`) });
    await page.click("[data-testid=ch-promo-n]");
    await page.waitForFunction(() => window.__cecState.challenge && window.__cecState.challenge.plies === 1);
    await page.waitForTimeout(300);
    const after = await boardUi(page, "e8");
    out.drag = { sent: sent.slice(), pawnShownOnE8: /pc-p$/.test(onTarget.piece || ""), picker: picker.buttons.length,
      pickerInView: picker.buttons.every((b) => b[2] <= picker.height), small: phone ? picker.buttons.filter((b) => b[0] < 43.5 || b[1] < 43.5).length : 0,
      overflow: lay.scrollWidth > lay.innerWidth, cancelBack: cancelled.resting && /pc-p$/.test(cancelled.piece || "") && !cancelled.promo,
      knightOnE8: /pc-n$/.test(after.piece || "") };
    out.drag.ok = out.drag.sent.length === 1 && out.drag.sent[0] === "e7e8n" && out.drag.pawnShownOnE8 && out.drag.picker === 5 &&
      out.drag.pickerInView && out.drag.small === 0 && !out.drag.overflow && out.drag.cancelBack && out.drag.knightOnE8;
    // By tap-tap: the rook.
    state = base;
    sent.length = 0;
    await page.goto(`${server.base}/?again=1#/challenge`);
    await page.waitForFunction(() => window.__cecState.challenge && window.__cecState.challenge.legal > 0);
    await page.waitForTimeout(300);
    geo = await boardGeometry(page, false);
    // A refused move: the king goes back and the server's reason shows on
    // the board (the next poll rewrites the status line).
    refuse = true;
    const errorsBefore = page.errors.length;
    await tap(...geo.at("e1"));
    await tap(...geo.at("d1"));
    await page.waitForTimeout(400);
    const refused = await boardUi(page, "e1");
    // The refusal's HTTP 400 is logged by the browser itself (as with the
    // real server); only that one line is expected.
    const added = page.errors.splice(errorsBefore);
    page.errors.push(...added.filter((e) => !/status of 400/.test(e)));
    out.refusal = { sent: sent.slice(), note: refused.note, kingBack: refused.resting && /pc-k$/.test(refused.piece || "") };
    out.refusal.ok = sent.length === 1 && sent[0] === "e1d1" && refused.note === "상대 차례입니다" && out.refusal.kingBack;
    sent.length = 0;
    await page.waitForTimeout(2700);  // the note is gone
    await tap(...geo.at("e7"));
    await tap(...geo.at("e8"));
    await page.waitForSelector("[data-testid=ch-promo]:not([hidden])", { timeout: 5000 });
    // The double-move window: with the GET answers held back 1 s, presses on
    // the old position right after the move (the king, from its old legal
    // list) send nothing.
    slow = true;
    await page.click("[data-testid=ch-promo-r]");
    await page.waitForTimeout(150);
    await tap(...geo.at("e1"));
    await tap(...geo.at("d1"));
    const statusDuring = await page.textContent("[data-testid=ch-status]");
    await page.waitForFunction(() => window.__cecState.challenge && window.__cecState.challenge.plies === 1, null, { timeout: 10000 });
    slow = false;
    out.tap = { sent: sent.slice(), statusDuring };
    out.tap.ok = sent.length === 1 && sent[0] === "e7e8r" && !/둘 차례/.test(statusDuring);
    out.errors = page.errors.slice(0, 2);
    out.ok = out.drag.ok && out.refusal.ok && out.tap.ok && page.errors.length === 0;
  } finally {
    await page.context().close();
  }
  return out;
}

async function checkChallenge(browser) {
  const server = await startServer(["--assume-viewer"], { speed: 4 });
  try {
    // An idle league computes its first round only. Wait for it, so the
    // challenge engines are the only engine processes while the games run.
    const computed = await waitFor(async () => {
      const t = await truth(server);
      return Object.values(t.computed).filter((c) => c.round === 1).length >= 6;
    }, 900000, 2000);
    if (!computed) report("challenge: the first round was computed before the games", false);
    const results = [];
    for (const [name, colour] of [["desktop", "w"], ["Pixel 7", "b"], ["iPhone 13", "w"]]) {
      const page = await newPage(browser, name, { scale: 2 });
      page.base = server.base;
      const out = await playChallenge(page, name, colour);
      await page.waitForTimeout(1500);
      await page.screenshot({ path: path.join(OPTS.out, `challenge-${name.replace(/ /g, "")}.png`), fullPage: true });
      const pgn = Boolean(await page.$("[data-testid=ch-pgn]"));
      const phone = name !== "desktop";
      const ok = Boolean(out.outcome) && pgn && page.errors.length === 0 && out.taps > 0 && out.drags > 0 &&
        out.problems.length === 0 && out.illegalDrop && out.illegalDrop.ok && out.offBoard && out.offBoard.ok &&
        out.heldDrag && out.heldDrag.ok &&
        out.midDrag && out.midDrag.ok && (!phone || (out.scroll && out.scroll.ok)) &&
        out.promotions.every((p) => p.byDrag && p.picker && p.pawnOnTarget);
      results.push(Object.assign({ name, ok, pgn, errors: page.errors.slice(0, 2) }, out));
      report(`challenge ${name}: played to the end by taps and drags`, ok, results[results.length - 1]);
      await page.context().close();
    }
    // A promotion in a real game, if one comes: a few more desktop games
    // whose test player pushes its pawns more (informational; the stubbed
    // position below always checks the promotion).
    let promotions = results.flatMap((r) => r.promotions);
    let extra = 0;
    while (!promotions.length && extra < OPTS.promotionGames) {
      extra += 1;
      const page = await newPage(browser, "desktop", { scale: 1 });
      page.base = server.base;
      const out = await playChallenge(page, "desktop", extra % 2 ? "w" : "b", { pawnBias: 0.85, probes: false });
      promotions = promotions.concat(out.promotions);
      if (page.errors.length || !out.outcome) report(`challenge: extra game ${extra}`, false, { outcome: out.outcome, errors: page.errors.slice(0, 2) });
      await page.context().close();
    }
    const promoOk = promotions.every((p) => p.byDrag && p.picker && p.pawnOnTarget);
    report("challenge: promotion by drag in a real game", promoOk,
      promotions.length ? { promotions, extraGames: extra }
        : `not reached in ${3 + extra} games (the stubbed position below checks it)`);
    const key = (await api(server, "/api/players")).body.players[0].key;
    for (const name of ["desktop", "Pixel 7", "iPhone 13"]) {
      const stub = await promotionStub(browser, server, name, key);
      report(`challenge ${name}: promotion by drag and by tap-tap (stubbed position)`, stub.ok, stub);
    }
    // While a challenge runs, another screen only watches.
    const owner = await newPage(browser, "desktop", { scale: 1 });
    await owner.goto(`${server.base}/#/challenge`);
    await owner.waitForSelector("[data-testid=ch-start]:not([disabled])");
    await owner.click("[data-testid=ch-colour-w]");
    await owner.click("[data-testid=ch-start]");
    await owner.waitForFunction(() => window.__cecState.challenge && window.__cecState.challenge.owner &&
      window.__cecState.challenge.turn === "user");
    const viewer = await newPage(browser, "Pixel 7", { scale: 1 });
    const viewerPosts = [];
    viewer.on("request", (r) => { if (r.method() === "POST" && r.url().includes("/api/challenge/")) viewerPosts.push(r.url()); });
    await viewer.goto(`${server.base}/#/challenge`);
    await viewer.waitForFunction(() => window.__cecState.challenge && window.__cecState.challenge.owner === false);
    await viewer.waitForTimeout(300);
    const busyText = await viewer.textContent("[data-testid=ch-status]");
    const geo = await boardGeometry(viewer, false);
    await viewer.touchscreen.tap(...geo.at("e2"));
    await viewer.touchscreen.tap(...geo.at("e4"));
    await viewer.evaluate(() => {
      const d = document.createElement("div");
      d.style.height = "2000px";
      document.body.appendChild(d);
      window.scrollTo(0, 0);
    });
    await viewer.waitForTimeout(200);
    await dragPath(viewer, true, [geo.at("d2"), geo.at("d5")]);
    await viewer.waitForTimeout(800);
    const seen = await viewer.evaluate(() => {
      const svg = document.querySelector("[data-testid=challenge-screen] svg.board");
      return { play: svg.classList.contains("play"), touchAction: getComputedStyle(svg).touchAction, scrollY: window.scrollY,
        selected: svg.querySelectorAll(".selected, .target").length, plies: window.__cecState.challenge.plies };
    });
    await owner.evaluate(async () => {
      const token = sessionStorage.getItem("cec-challenge");
      await fetch("/api/challenge/resign", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }) });
    });
    const watchOk = /다른 화면에서 도전 중/.test(busyText) && viewerPosts.length === 0 && !seen.play &&
      seen.touchAction === "auto" && seen.selected === 0 && seen.plies === 0 && seen.scrollY > 20 && viewer.errors.length === 0;
    report("challenge: another screen only watches (no move, no selection, its board scrolls the page)", watchOk,
      { busyText, posts: viewerPosts.length, ...seen, errors: viewer.errors.slice(0, 2) });
    await owner.context().close();
    await viewer.context().close();
  } finally {
    await stopServer(server);
  }
}

// -- main ------------------------------------------------------------------------------------------

(async () => {
  const browser = await chromium.launch();
  const wanted = OPTS.check === "all" ? ["director", "spoilers", "screens", "latency", "restart", "challenge"]
    : OPTS.check.split(",");
  try {
    for (const name of wanted) {
      const started = Date.now();
      try {
        if (name === "latency") await checkLatency(browser);
        else if (name === "screens") await checkScreens(browser);
        else if (name === "spoilers") await checkSpoilers(browser);
        else if (name === "director") await checkDirector(browser);
        else if (name === "restart") await checkRestart(browser);
        else if (name === "challenge") await checkChallenge(browser);
        else report(name, false, "unknown check");
      } catch (e) {
        report(name, false, String(e && e.stack ? e.stack : e).slice(0, 2000));
      }
      console.log(`(${name}: ${Math.round((Date.now() - started) / 1000)} s)`);
    }
  } finally {
    await browser.close();
  }
  fs.writeFileSync(path.join(OPTS.out, "results.json"), JSON.stringify(results, null, 1));
  const failed = results.filter((r) => !r.ok).length;
  console.log(failed ? `${failed} check(s) failed` : "all checks passed");
  process.exit(failed ? 1 : 0);
})();
