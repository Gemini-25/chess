//! Tests of the "mcts" family (Monte Carlo tree search) through the UCI
//! layer and the real executable: node caps, determinism, legality, mates,
//! book moves, the referee, info lines, abilities, personality, talent,
//! the family pack, memory and stops (docs/m3-families.md 7.16, 11.1).

use std::io::{Read, Write};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::thread;

use cec_engine::family::alphabeta::time::move_allowance;
use cec_engine::family::common::report;
use cec_engine::rng::SplitMix64;
use cec_engine::uci::{CaptureBuffer, Engine, Flow, Shared};

struct Session {
    engine: Engine,
    out: CaptureBuffer,
    shared: Arc<Shared>,
    seq: u64,
    stop_at_once: bool,
}

impl Session {
    fn new() -> Session {
        let out = CaptureBuffer::new();
        let shared = Arc::new(Shared::new());
        let engine = Engine::new(Box::new(out.clone()), Arc::clone(&shared));
        Session { engine, out, shared, seq: 0, stop_at_once: false }
    }

    /// A session with a profile of `family` given as inner JSON members.
    fn with(family: &str, members: &str) -> Session {
        let mut s = Session::new();
        s.profile_of(family, members);
        s
    }

    fn mcts(members: &str) -> Session {
        Session::with("mcts", members)
    }

    fn profile_of(&mut self, family: &str, members: &str) {
        let sep = if members.trim().is_empty() { "" } else { ", " };
        let out = self.send(&format!("setoption name Profile value {{\"family\": \"{family}\"{sep}{members}}}"));
        assert!(out.is_empty(), "profile not accepted cleanly: {out:?}");
        assert_eq!(self.engine.family_name(), family);
    }

    fn send(&mut self, line: &str) -> Vec<String> {
        self.seq += 1;
        if matches!(cec_engine::uci::command_word(line), Some("go") | Some("perft")) {
            self.shared.note_job(self.seq);
            if self.stop_at_once {
                self.shared.request_stop();
            }
        }
        let flow = self.engine.handle_line(self.seq, line);
        assert_eq!(flow, Flow::Continue, "unexpected quit for {line:?}");
        self.out.take().lines().map(str::to_string).collect()
    }

    fn ask(&mut self, line: &str) -> String {
        let out = self.send(line);
        assert_eq!(out.len(), 1, "expected one line for {line:?}, got {out:?}");
        out[0].clone()
    }

    fn go(&mut self, args: &str) -> Go {
        Go::parse(self.send(&format!("go {args}")))
    }

    fn legal(&mut self) -> Vec<String> {
        self.ask("legal").split(' ').skip(1).map(str::to_string).collect()
    }
}

#[derive(Clone, Debug)]
struct Go {
    lines: Vec<String>,
    info: String,
    best: String,
}

impl Go {
    fn parse(lines: Vec<String>) -> Go {
        let n = lines.len();
        assert!(n >= 2, "go output too short: {lines:?}");
        let best = lines[n - 1].strip_prefix("bestmove ").expect("bestmove last").to_string();
        let info = lines[n - 2].clone();
        assert!(info.starts_with("info depth "), "line before bestmove: {info:?}");
        for line in &lines {
            assert!(!line.contains("internal error"), "{line}");
        }
        Go { lines, info, best }
    }

    fn nodes(&self) -> u64 {
        field(&self.info, "nodes").and_then(|v| v.parse().ok()).expect("nodes")
    }

    fn depth(&self) -> u32 {
        field(&self.info, "depth").and_then(|v| v.parse().ok()).expect("depth")
    }

    fn score(&self) -> String {
        let toks: Vec<&str> = self.info.split_whitespace().collect();
        let i = toks.iter().position(|&t| t == "score").expect("score");
        format!("{} {}", toks[i + 1], toks[i + 2])
    }

    fn pv(&self) -> Vec<String> {
        let toks: Vec<&str> = self.info.split_whitespace().collect();
        let i = toks.iter().position(|&t| t == "pv").expect("pv");
        toks[i + 1..].iter().map(|s| s.to_string()).collect()
    }

    fn extra(&self, key: &str) -> Option<String> {
        let prefix = format!("info string {key}=");
        self.lines.iter().find_map(|l| l.strip_prefix(&prefix).map(str::to_string))
    }

    /// A key of the `playouts` line (`playouts` itself for the first).
    fn playout_field(&self, key: &str) -> u64 {
        let line = self.extra("playouts").expect("playouts line");
        let text = format!("playouts={line}");
        let value = text
            .split(' ')
            .find_map(|t| t.strip_prefix(&format!("{key}=")))
            .unwrap_or_else(|| panic!("{key} in {line}"));
        value.parse().unwrap()
    }

    /// The info strings as (key, value) pairs.
    fn extras(&self) -> Vec<(String, String)> {
        self.lines
            .iter()
            .filter_map(|l| l.strip_prefix("info string "))
            .filter_map(|l| l.split_once('=').map(|(k, v)| (k.to_string(), v.to_string())))
            .collect()
    }

    fn stable(&self) -> Vec<String> {
        strip_volatile(&self.lines)
    }
}

fn field<'a>(line: &'a str, key: &str) -> Option<&'a str> {
    let mut it = line.split_whitespace();
    while let Some(tok) = it.next() {
        if tok == key {
            return it.next();
        }
    }
    None
}

fn strip_volatile(lines: &[String]) -> Vec<String> {
    lines
        .iter()
        .map(|line| {
            let toks: Vec<&str> = line.split_whitespace().collect();
            let mut kept = Vec::new();
            let mut i = 0;
            while i < toks.len() {
                if toks[0] == "info" && (toks[i] == "time" || toks[i] == "nps") {
                    i += 2;
                    continue;
                }
                kept.push(toks[i]);
                i += 1;
            }
            kept.join(" ")
        })
        .collect()
}

/// The lines without the `family` info string (to compare families).
fn without_family(lines: &[String]) -> Vec<String> {
    strip_volatile(lines).into_iter().filter(|l| !l.starts_with("info string family=")).collect()
}

const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";
const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
const ENDGAME: &str = "8/5pk1/6p1/1p5p/1P3P1P/5KP1/8/8 w - - 0 40";
const ITALIAN: &str = "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 7";
const STANDARD: &str = r#""abilities": {"opening": 1}"#;
const ALL_20: &str = r#""abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 1, "endgame": 20, "positional": 20, "memory": 20}"#;
const ALL_1: &str = r#""abilities": {"calc": 1, "vision": 1, "focus": 1, "mental": 1, "opening": 1, "endgame": 1, "positional": 1, "memory": 1}"#;

fn pack(level: u8) -> String {
    format!(r#""abilities": {{"opening": 1}}, "talent": {{"pack_level": {level}}}"#)
}

// ----- registration ----------------------------------------------------------------

#[test]
fn the_family_is_registered() {
    let mut s = Session::mcts(STANDARD);
    let go = s.go("nodes 500");
    assert_eq!(go.extra("family").as_deref(), Some("mcts"));
    let err = s.ask(r#"setoption name Profile value {"family": "nobody"}"#);
    assert!(err.contains("available: baseline, alphabeta, human, knowledge, mcts"), "{err}");
    assert_eq!(s.engine.family_name(), "mcts");
    // The evaluation is that of alpha-beta.
    let mut a = Session::with("alphabeta", STANDARD);
    for fen in [MIDDLEGAME, KIWIPETE, ENDGAME] {
        s.send(&format!("position fen {fen}"));
        a.send(&format!("position fen {fen}"));
        assert_eq!(s.send("eval"), a.send("eval"));
        assert_eq!(s.send("eval trace"), a.send("eval trace"));
    }
}

// ----- node budgets ------------------------------------------------------------------

#[test]
fn go_nodes_is_an_exact_hard_cap() {
    let profiles = [STANDARD.to_string(), ALL_20.to_string(), ALL_1.to_string(), pack(1), pack(2), pack(3)];
    for members in &profiles {
        let mut s = Session::mcts(members);
        for fen in [cec_engine::START_FEN, KIWIPETE, MIDDLEGAME] {
            s.send(&format!("position fen {fen}"));
            let legal = s.legal();
            for n in [0u64, 1, 2, 3, 10, 50, 1023, 1024, 1025, 4096, 20_000] {
                let go = s.go(&format!("nodes {n}"));
                assert_eq!(go.nodes(), n, "go nodes {n} on {fen} with {members}");
                assert!(legal.contains(&go.best), "illegal bestmove {}", go.best);
                assert_eq!(go.pv().first(), Some(&go.best));
                for line in go.lines.iter().filter(|l| l.starts_with("info depth")) {
                    assert!(field(line, "nodes").unwrap().parse::<u64>().unwrap() <= n);
                }
                assert_eq!(go.extra("stop").as_deref(), Some("nodes"));
                assert!(go.playout_field("walknodes") <= n);
                assert!(go.playout_field("treenodes") <= n + 1);
                assert_eq!(report::check(&go.extras()), Ok(()));
            }
        }
    }
}

#[test]
fn node_caps_hold_for_random_profiles() {
    let mut rng = SplitMix64::new(20_261_130);
    let mut s = Session::new();
    for round in 0..40 {
        let level = |rng: &mut SplitMix64| 1 + rng.below(20);
        let members = format!(
            r#""abilities": {{"vision": {}, "focus": {}, "mental": {}, "opening": 1, "endgame": {}, "positional": {}, "memory": {}}}, "personality": {{"contempt": {}, "aggression": {}, "materialism": {}}}, "talent": {{"pack_level": {}}}"#,
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            rng.below(401) as i64 - 200,
            rng.below(401) as i64 - 200,
            rng.below(401) as i64 - 200,
            rng.below(4),
        );
        s.profile_of("mcts", &members);
        s.send(&format!("setoption name Seed value {}", rng.next_u64()));
        s.send(&format!("setoption name Hash value {}", 1 + rng.below(16)));
        let fen = [KIWIPETE, MIDDLEGAME, ENDGAME, cec_engine::START_FEN][round % 4];
        s.send(&format!("position fen {fen}"));
        let legal = s.legal();
        let n = match round % 3 {
            0 => rng.below(300),
            1 => 300 + rng.below(3000),
            _ => 3000 + rng.below(12_000),
        };
        let go = s.go(&format!("nodes {n}"));
        assert!(go.nodes() <= n, "{} > {n} with {members}", go.nodes());
        if go.extra("stop").as_deref() == Some("nodes") {
            assert_eq!(go.nodes(), n);
        }
        assert!(legal.contains(&go.best));
        assert_eq!(report::check(&go.extras()), Ok(()), "{:?}", go.extras());
    }
}

#[test]
fn the_node_clock_allowance_is_used_in_full() {
    for level in 0..=3u8 {
        for habit in [-200, 0, 200] {
            let mut s = Session::mcts(&format!(
                r#""abilities": {{"opening": 1}}, "personality": {{"budget_habit": {habit}}}, "talent": {{"pack_level": {level}}}"#
            ));
            s.send("setoption name NodeClock value true");
            for (remaining, inc) in [(600_000i64, 10_000i64), (90_000, 0), (3000, 400), (29, 0), (20, 0), (1, 0), (0, 0)] {
                s.send("ucinewgame");
                s.send(&format!("position fen {MIDDLEGAME}"));
                let go = s.go(&format!("wtime {remaining} btime 7 winc {inc} binc 3"));
                let allowance = move_allowance(remaining, inc, habit);
                assert_eq!(go.nodes(), allowance, "pack {level} habit {habit} {remaining}+{inc}");
            }
        }
    }
    // A single legal move gets a quarter of the allowance at most.
    let mut s = Session::mcts(STANDARD);
    s.send("setoption name NodeClock value true");
    s.send("position fen r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4");
    let go = s.go("wtime 600000 btime 600000 winc 0 binc 0");
    assert!(go.nodes() <= move_allowance(600_000, 0, 0) / 4, "{}", go.nodes());
    assert_eq!(go.best, "e8f7");
    assert_eq!(go.extra("stop").as_deref(), Some("budget"));
    assert_eq!(go.extra("style").as_deref(), Some("off reason=forced"));
}

#[test]
fn small_trees_and_positions_without_moves() {
    let mut s = Session::mcts(&pack(2));
    // Every move draws: the playouts go on (draws are not proofs); the
    // score is the draw plus root noise.
    s.send("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1");
    let go = s.go("nodes 30000");
    let cp: i32 = go.score().strip_prefix("cp ").unwrap().parse().unwrap();
    assert!(go.nodes() == 30_000 && cp.abs() <= 2 * 19, "{cp}");
    let mut calm = Session::mcts(r#""abilities": {"opening": 1, "focus": 20}"#);
    calm.send("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1");
    assert_eq!(calm.go("nodes 3000").score(), "cp 0");
    s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    let go = s.go("nodes 1000");
    assert_eq!((go.nodes(), go.best.as_str(), go.score().as_str()), (0, "0000", "cp 0"));
    s.send("position fen 7k/6Q1/6K1/8/8/8/8/8 b - - 0 1");
    let go = s.go("nodes 1000");
    assert_eq!((go.nodes(), go.best.as_str(), go.score().as_str()), (0, "0000", "mate 0"));
    // Contempt moves the value of a stalemate.
    s.profile_of("mcts", r#""abilities": {"opening": 1}, "personality": {"contempt": 200}"#);
    s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    assert_eq!(s.go("nodes 1000").score(), "cp -30");
    // A proven root ends the search early.
    s.send("position fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1");
    let go = s.go("nodes 100000");
    assert!(go.nodes() < 100_000 && go.extra("stop").as_deref() == Some("depth"));
}

// ----- determinism ---------------------------------------------------------------------

fn self_play(s: &mut Session, start_fen: &str, plies: usize, nodes: u64) -> Vec<String> {
    let mut transcript = Vec::new();
    let mut moves: Vec<String> = Vec::new();
    s.send("ucinewgame");
    for _ in 0..plies {
        let list = if moves.is_empty() { String::new() } else { format!(" moves {}", moves.join(" ")) };
        s.send(&format!("position fen {start_fen}{list}"));
        if s.ask("status") != "status ongoing" {
            break;
        }
        let go = s.go(&format!("nodes {nodes}"));
        transcript.extend(go.stable());
        moves.push(go.best.clone());
    }
    transcript.push(format!("moves {}", moves.join(" ")));
    transcript
}

#[test]
fn the_same_seed_gives_the_same_game() {
    let noisy = r#""abilities": {"opening": 3, "focus": 3, "mental": 3}, "talent": {"pack_level": 2}"#;
    let mut a = Session::mcts(noisy);
    let mut b = Session::mcts(noisy);
    for s in [&mut a, &mut b] {
        s.send("setoption name Seed value 77");
    }
    let ga = self_play(&mut a, MIDDLEGAME, 24, 2500);
    let gb = self_play(&mut b, MIDDLEGAME, 24, 2500);
    assert_eq!(ga, gb);
    // Again in the same process after ucinewgame.
    assert_eq!(self_play(&mut a, MIDDLEGAME, 24, 2500), ga);
    // Another seed, another game (focus 3 has noise).
    a.send("setoption name Seed value 78");
    assert_ne!(self_play(&mut a, MIDDLEGAME, 24, 2500), ga);
    // Options set in another order give the same game.
    let mut c = Session::new();
    c.send("setoption name Seed value 77");
    c.profile_of("mcts", noisy);
    c.send("setoption name Hash value 16");
    assert_eq!(self_play(&mut c, MIDDLEGAME, 24, 2500), ga);
}

#[test]
fn full_focus_and_mental_do_not_depend_on_the_seed() {
    let calm = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#;
    let mut a = Session::mcts(calm);
    let mut b = Session::mcts(calm);
    a.send("setoption name Seed value 1");
    b.send("setoption name Seed value 999");
    assert_eq!(self_play(&mut a, KIWIPETE, 10, 3000), self_play(&mut b, KIWIPETE, 10, 3000));
}

#[test]
fn the_state_is_cleared_by_ucinewgame() {
    let mut s = Session::mcts(&pack(1));
    s.send(&format!("position fen {MIDDLEGAME}"));
    let first = s.go("nodes 8000").stable();
    s.send(&format!("position fen {KIWIPETE}"));
    s.go("nodes 8000");
    s.send("ucinewgame");
    s.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(s.go("nodes 8000").stable(), first);
    // Without ucinewgame the leaf cache of the earlier searches counts:
    // a game may give other answers, but the same ones every time.
    let mut t = Session::mcts(&pack(1));
    for fen in [MIDDLEGAME, KIWIPETE, MIDDLEGAME] {
        t.send(&format!("position fen {fen}"));
        t.go("nodes 8000");
    }
    let mut u = Session::mcts(&pack(1));
    for fen in [MIDDLEGAME, KIWIPETE, MIDDLEGAME] {
        u.send(&format!("position fen {fen}"));
        u.go("nodes 8000");
    }
    assert_eq!(t.go("nodes 8000").stable(), u.go("nodes 8000").stable());
}

/// Feeds `script` to a fresh engine process and returns its output lines.
fn run_script(script: &str) -> Vec<String> {
    let mut child = Command::new(env!("CARGO_BIN_EXE_cec-engine"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .expect("engine binary starts");
    let mut stdin = child.stdin.take().expect("stdin pipe");
    let mut stdout = child.stdout.take().expect("stdout pipe");
    let input = script.to_string();
    let writer = thread::spawn(move || {
        let _ = stdin.write_all(input.as_bytes());
    });
    let mut text = String::new();
    stdout.read_to_string(&mut text).expect("engine output is UTF-8");
    writer.join().expect("writer thread");
    assert!(child.wait().expect("engine exits").success());
    text.lines().map(str::to_string).collect()
}

#[test]
fn two_processes_print_the_same_output() {
    let mut script = String::new();
    script.push_str("setoption name NodeClock value true\nsetoption name Seed value 4242\n");
    script.push_str(
        "setoption name Profile value {\"family\": \"mcts\", \"abilities\": {\"focus\": 5, \"mental\": 5}, \"talent\": {\"pack_level\": 1}}\n",
    );
    script.push_str("ucinewgame\nisready\n");
    let mut moves = String::new();
    for (i, m) in ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6", "b5a4", "g8f6", "e1g1", "f8e7"].iter().enumerate() {
        script.push_str(&format!("position startpos{moves}\n"));
        let rem = 60_000 - 1500 * i as i64;
        script.push_str(&format!("go wtime {rem} btime {rem} winc 500 binc 500\n"));
        moves.push_str(if moves.is_empty() { " moves " } else { " " });
        moves.push_str(m);
    }
    script.push_str("setoption name Profile value {\"family\": \"mcts\", \"abilities\": {\"opening\": 1}, \"talent\": {\"pack_level\": 3}}\n");
    script.push_str(&format!("position fen {MIDDLEGAME}\ngo nodes 30000\n"));
    script.push_str("isready\nquit\n");
    let a = strip_volatile(&run_script(&script));
    let b = strip_volatile(&run_script(&script));
    assert_eq!(a, b);
    assert_eq!(a.iter().filter(|l| l.starts_with("bestmove")).count(), 11);
    assert!(a.iter().any(|l| l.contains("book=1")));
    assert!(a.iter().any(|l| l.contains("playouts=")));
    assert!(a.iter().any(|l| l.contains("verifynodes=")));
}

// ----- legality ------------------------------------------------------------------------

#[test]
fn random_playouts_stay_legal() {
    let mut rng = SplitMix64::new(11);
    for game in 0..6 {
        let level = |rng: &mut SplitMix64| 1 + rng.below(20);
        let members = format!(
            r#""abilities": {{"vision": {}, "focus": {}, "opening": {}, "positional": {}, "memory": {}}}, "personality": {{"aggression": {}, "trade": {}}}, "talent": {{"pack_level": {}}}"#,
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            rng.below(401) as i64 - 200,
            rng.below(401) as i64 - 200,
            game % 4,
        );
        let mut s = Session::mcts(&members);
        s.send(&format!("setoption name Seed value {game}"));
        s.send("setoption name BaseBudget value 1000");
        s.send("ucinewgame");
        let mut moves: Vec<String> = Vec::new();
        for ply in 0..60 {
            let list = if moves.is_empty() { String::new() } else { format!(" moves {}", moves.join(" ")) };
            s.send(&format!("position startpos{list}"));
            if s.ask("status") != "status ongoing" {
                break;
            }
            let legal = s.legal();
            // Mostly the player's move, sometimes a random one.
            let mv = if ply % 5 == 4 {
                legal[rng.below(legal.len() as u64) as usize].clone()
            } else {
                let go = s.go(&format!("nodes {}", 200 + rng.below(1500)));
                assert!(legal.contains(&go.best), "illegal {} in game {game}", go.best);
                // The principal variation is a legal line.
                let pv = go.pv();
                let mut probe = Session::new();
                let mut line = moves.clone();
                for m in &pv {
                    let l = if line.is_empty() { String::new() } else { format!(" moves {}", line.join(" ")) };
                    probe.send(&format!("position startpos{l}"));
                    assert!(probe.legal().contains(m), "pv move {m} illegal in game {game}");
                    line.push(m.clone());
                }
                assert_eq!(report::check(&go.extras()), Ok(()), "{:?}", go.extras());
                go.best
            };
            moves.push(mv);
        }
    }
}

#[test]
fn positions_that_break_the_game_are_handled() {
    // Without ucinewgame: a shorter history, another line, another game.
    let mut s = Session::mcts(&pack(2));
    for moves in [
        " moves e2e4 e7e5 g1f3 b8c6 f1c4",
        " moves e2e4 e7e5",
        " moves d2d4 d7d5 c2c4",
        "",
        " moves e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3",
    ] {
        s.send(&format!("position startpos{moves}"));
        let go = s.go("nodes 3000");
        assert!(s.legal().contains(&go.best));
    }
    s.send(&format!("position fen {KIWIPETE}"));
    let go = s.go("nodes 3000");
    assert!(s.legal().contains(&go.best));
}

// ----- mates and draws -------------------------------------------------------------------

#[test]
fn short_mates_are_found_and_reported() {
    for members in [STANDARD.to_string(), ALL_1.to_string(), pack(1), pack(3)] {
        let mut s = Session::mcts(&members);
        s.send("position fen 6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1");
        let go = s.go("nodes 3000");
        assert_eq!((go.best.as_str(), go.score().as_str()), ("a1a8", "mate 1"), "{members}");
        s.send("position fen 7k/8/5K1Q/8/8/8/8/8 b - - 0 1");
        assert_eq!(s.go("nodes 3000").score(), "mate -1", "{members}");
        // A mate in two by a quiet king move (1.Kb6 or 1.Kc7). The search
        // ends with the first proof, which may be a longer mate (never a
        // shorter one); the line is the proof.
        s.send("position fen k7/8/2K5/8/8/8/8/7R w - - 0 1");
        let go = s.go("nodes 20000");
        let n: usize = go.score().strip_prefix("mate ").expect("a proven mate").parse().unwrap();
        assert!(n >= 2, "{members}: {}", go.score());
        assert_eq!(go.pv().len(), 2 * n - 1, "{members}");
        let mut probe = Session::new();
        probe.send(&format!("position fen k7/8/2K5/8/8/8/8/7R w - - 0 1 moves {}", go.pv().join(" ")));
        assert_eq!(probe.ask("status"), "status checkmate", "{members}");
    }
    // Mates in two of the tactical suite at 100,000 nodes. A reported mate
    // is a proof: never shorter than the real one. The priors of the
    // redesign (docs 7.19) rank a quiet check that leaves a piece en prise
    // lower, so the standard player proves 7 of these (9 before); keeping
    // the checks' rank proved 9 again but cost about 20 points of score in
    // the screening (reports/m3-mcts.md 11).
    let suite = include_str!("data/tactics.epd");
    for (members, need) in [(STANDARD.to_string(), 7), (r#""abilities": {"opening": 1, "vision": 20}, "talent": {"pack_level": 3}"#.to_string(), 8)] {
        let mut s = Session::mcts(&members);
        let mut found = 0;
        for line in suite.lines().filter(|l| l.contains("id \"mate2")) {
            let (fen, rest) = line.split_once(" bm ").unwrap();
            let best: Vec<&str> = rest.split(';').next().unwrap().split_whitespace().collect();
            s.send("ucinewgame");
            s.send(&format!("position fen {fen}"));
            let go = s.go("nodes 100000");
            if let Some(n) = go.score().strip_prefix("mate ") {
                assert!(n.parse::<i32>().unwrap() >= 2, "{line}: {}", go.score());
            }
            if go.score() == "mate 2" && best.contains(&go.best.as_str()) {
                found += 1;
            }
        }
        println!("{members}: {found} of 10 mates in two");
        assert!(found >= need, "{members}: {found} of 10");
    }
}

#[test]
fn repetition_and_fifty_move_draws_are_known() {
    let mut s = Session::mcts(ALL_20);
    // One move before the 50-move rule every quiet move draws.
    s.send("position fen 7k/8/8/8/8/8/R7/K7 w - - 99 80");
    assert_eq!(s.go("nodes 5000").score(), "cp 0");
    // A position that occurred twice is a draw when it comes up again: the
    // winning side avoids the repetition.
    s.send("position fen 6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1 moves d1e1 g8f8 e1d1 f8g8 d1e1 g8f8 e1d1 f8g8");
    let go = s.go("nodes 5000");
    let cp: i32 = go.score().strip_prefix("cp ").unwrap().parse().unwrap();
    assert!(cp > 300, "{cp}");
    assert_ne!(go.best, "d1e1");
}

/// Decision 5 (a): the reported score is on the referee's scale, so the
/// league's thresholds read it like any other family's. A lost bare-king
/// ending reads below the resignation threshold (-300, spec "판정") and a
/// won one far above it; before the table the losing side reported about
/// -460 to -680 and the winning side +320 to +720 while the referee saw
/// +1,300 or more (reports/m3-verification.md 3).
#[test]
fn decided_endings_are_reported_beyond_the_adjudication_thresholds() {
    let value = |score: &str| -> i32 {
        match score.split_once(' ') {
            Some(("cp", v)) => v.parse().unwrap(),
            Some(("mate", v)) => if v.starts_with('-') { -30_000 } else { 30_000 },
            _ => panic!("{score}"),
        }
    };
    for (fen, sign) in [
        ("8/8/4k3/6K1/8/6R1/8/8 b - - 0 1", -1),
        ("8/8/2k5/5K2/8/4Q3/8/8 b - - 0 1", -1),
        ("8/8/4k3/6K1/8/6R1/8/8 w - - 0 1", 1),
        ("8/8/2k5/5K2/8/4Q3/8/8 w - - 0 1", 1),
    ] {
        let mut s = Session::mcts(STANDARD);
        s.send(&format!("position fen {fen}"));
        let v = value(&s.go("nodes 120000").score());
        assert!(sign * v >= 700, "{fen}: {v}");
    }
    // A quiet, balanced middlegame stays near zero.
    let mut s = Session::mcts(STANDARD);
    s.send("position fen r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11");
    let v = value(&s.go("nodes 120000").score());
    assert!(v.abs() <= 150, "{v}");
}

/// Plays `fen` out between an MCTS player (the side to move) and the
/// standard alpha-beta player, `nodes` per move; returns the result
/// ("mcts", "draw", "other") and the number of plies.
fn play_out(fen: &str, mcts: &str, nodes: u64) -> (&'static str, usize) {
    let mut m = Session::mcts(mcts);
    let mut a = Session::with("alphabeta", STANDARD);
    let mut moves: Vec<String> = Vec::new();
    for ply in 0..300 {
        let list = if moves.is_empty() { String::new() } else { format!(" moves {}", moves.join(" ")) };
        let s = if ply % 2 == 0 { &mut m } else { &mut a };
        s.send(&format!("position fen {fen}{list}"));
        match s.ask("status").as_str() {
            "status ongoing" => {}
            "status checkmate" => return (if ply % 2 == 1 { "mcts" } else { "other" }, ply),
            _ => return ("draw", ply),
        }
        let go = s.go(&format!("nodes {nodes}"));
        moves.push(go.best);
    }
    ("draw", 300)
}

#[test]
fn won_queen_endgames_are_converted() {
    // Queen against a bare king in the centre, without adjudication (docs
    // 7.16; the bare-king term of the priors, decision 8). The acceptance
    // test under league adjudication is `tools/m3_convert.py`.
    let calm = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#;
    for fen in ["8/8/8/3k4/8/8/8/Q3K3 w - - 0 1", "8/8/4k3/8/8/8/8/1Q4K1 w - - 0 1"] {
        let (result, plies) = play_out(fen, calm, 20_000);
        assert_eq!(result, "mcts", "{fen}: {result} after {plies} plies");
    }
}

/// Rook endings played out without adjudication. Since decision 8
/// (reports/m3-decisions.md) this is a diagnostic: the acceptance test is
/// `tools/m3_convert.py` under league adjudication (docs 7.16). Without
/// adjudication some rook endings still end in a 50-move draw
/// (reports/m3-mcts.md 11).
#[test]
#[ignore]
fn won_rook_endgames_are_converted() {
    let calm = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#;
    for fen in ["8/8/8/4k3/8/8/8/R5K1 w - - 0 1", "8/8/3k4/8/8/8/8/K6R w - - 0 1"] {
        let (result, plies) = play_out(fen, calm, 20_000);
        assert_eq!(result, "mcts", "{fen}: {result} after {plies} plies");
    }
}

// ----- book moves and the referee ------------------------------------------------------

#[test]
fn book_moves_are_free_and_family_independent() {
    for members in [
        r#""abilities": {"opening": 20}"#.to_string(),
        r#""abilities": {"opening": 15}, "personality": {"aggression": 150}, "talent": {"style_window_cp": 40}"#.to_string(),
        r#""talent": {"stage": 3, "pack_level": 3}"#.to_string(),
    ] {
        let mut k = Session::mcts(&members);
        let mut a = Session::with("alphabeta", &members);
        for s in [&mut k, &mut a] {
            s.send("setoption name BaseBudget value 1000");
        }
        for moves in ["", " moves e2e4", " moves e2e4 e7e5 g1f3"] {
            let mut outs = Vec::new();
            for s in [&mut k, &mut a] {
                s.send(&format!("position startpos{moves}"));
                let go = s.go("nodes 5000");
                assert_eq!(go.nodes(), 0);
                let n = go.lines.len();
                assert!(go.lines[n - 3].starts_with("info string book=1 realnodes="), "{:?}", go.lines);
                assert_eq!(go.extra("playouts"), None);
                assert_eq!(go.extra("verifynodes"), None);
                assert_eq!(report::check(&go.extras()), Ok(()));
                outs.push(without_family(&go.lines));
            }
            assert_eq!(outs[0], outs[1], "{members} {moves}");
        }
    }
}

#[test]
fn the_referee_is_alpha_beta_whatever_the_family() {
    for referee in [r#""referee": true"#, r#""referee": true, "talent": {"pack_level": 2}"#] {
        let mut k = Session::mcts(referee);
        let mut a = Session::with("alphabeta", referee);
        k.send("setoption name Seed value 5");
        k.send("setoption name DrawScore value 50");
        for fen in [MIDDLEGAME, KIWIPETE, ENDGAME] {
            let mut outs = Vec::new();
            for s in [&mut k, &mut a] {
                s.send(&format!("position fen {fen}"));
                let go = s.go("nodes 20000");
                assert_eq!(go.extra("family").as_deref(), Some(s.engine.family_name()));
                assert_eq!(go.extra("playouts"), None);
                assert_eq!(go.extra("style"), None);
                outs.push(without_family(&go.lines));
                outs.push(s.send("eval"));
                outs.push(s.send("eval trace"));
            }
            assert_eq!(outs[0..3], outs[3..6], "{referee} {fen}");
        }
    }
}

// ----- info lines, personality, mental ---------------------------------------------------

#[test]
fn info_lines_follow_the_vocabulary() {
    for (members, keys) in [
        (STANDARD.to_string(), vec!["family", "stop", "style", "playouts", "qnodes", "stylenodes"]),
        (pack(3), vec!["family", "stop", "style", "playouts", "verifynodes", "qnodes", "stylenodes"]),
    ] {
        let mut s = Session::mcts(&members);
        s.send(&format!("position fen {MIDDLEGAME}"));
        let go = s.go("nodes 20000");
        let got: Vec<String> = go.extras().into_iter().map(|(k, _)| k).collect();
        assert_eq!(got, keys, "{members}");
        assert_eq!(report::check(&go.extras()), Ok(()));
        assert_eq!(go.extra("stylenodes").as_deref(), Some("0"));
        // nodes = walknodes + qnodes without the pack.
        let qnodes: u64 = go.extra("qnodes").unwrap().parse().unwrap();
        if members == STANDARD {
            assert_eq!(go.nodes(), go.playout_field("walknodes") + qnodes);
        }
        assert!(go.playout_field("playouts") > 64);
        // Progress lines at 64, 128, 256, ... playouts, then the final one.
        let progress = go.lines.iter().filter(|l| l.starts_with("info depth")).count();
        assert!(progress >= 2, "{:?}", go.lines);
        // The depth is the length of the line.
        assert_eq!(go.depth() as usize, go.pv().len());
    }
    // With a tilt line.
    let mut s = Session::mcts(r#""abilities": {"opening": 1, "mental": 3}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position fen {MIDDLEGAME}"));
    s.go("wtime 60000 btime 60000");
    let go = s.go("wtime 9000 btime 60000");
    let keys: Vec<String> = go.extras().into_iter().map(|(k, _)| k).collect();
    assert_eq!(keys, ["family", "tilt", "stop", "style", "playouts", "qnodes", "stylenodes"]);
}

#[test]
fn the_style_choice_stays_in_the_window() {
    let fens = [
        MIDDLEGAME,
        "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4",
        ITALIAN,
        "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",
    ];
    let mut picks = 0;
    for members in [
        r#""abilities": {"opening": 1}, "personality": {"structure": 200, "trade": 200}, "talent": {"style_window_cp": 50}"#,
        r#""abilities": {"opening": 1}, "personality": {"aggression": -200, "materialism": 200}, "talent": {"style_window_cp": 50}"#,
        r#""abilities": {"opening": 1}, "personality": {"aggression": 200}, "talent": {"style_window_cp": 50, "pack_level": 1}"#,
    ] {
        let mut s = Session::mcts(members);
        for fen in fens {
            for n in [3000u64, 8000, 20_000] {
                s.send("ucinewgame");
                s.send(&format!("position fen {fen}"));
                let go = s.go(&format!("nodes {n}"));
                let style = go.extra("style").unwrap();
                if style.starts_with("pick") {
                    picks += 1;
                    let window: i32 = field(&style.replace('=', " "), "window").unwrap().parse().unwrap();
                    let bestcp: i32 = field(&style.replace('=', " "), "bestcp").unwrap().parse().unwrap();
                    let cp: i32 = go.score().strip_prefix("cp ").unwrap().parse().unwrap();
                    assert!(cp >= bestcp - window && cp <= bestcp, "{members} {fen}: {style} {cp}");
                    assert_eq!(go.pv().first(), Some(&go.best));
                }
            }
        }
    }
    assert!(picks > 0);
    // A neutral player always plays its best move.
    let mut s = Session::mcts(STANDARD);
    for fen in fens {
        s.send(&format!("position fen {fen}"));
        assert!(!s.go("nodes 8000").extra("style").unwrap().starts_with("pick"));
    }
    // Too few playouts: no choice.
    s.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(s.go("nodes 200").extra("style").as_deref(), Some("off reason=depth"));
}

#[test]
fn a_bad_score_shakes_a_player_without_mental_strength() {
    let lost = "6k1/5ppp/8/8/8/8/q4PPP/6K1 w - - 0 1";
    let mut s = Session::mcts(r#""abilities": {"opening": 1, "mental": 4, "focus": 20}"#);
    s.send(&format!("position fen {lost}"));
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    assert_eq!(s.go("nodes 3000").extra("tilt").as_deref(), Some("score"));
    s.send("ucinewgame");
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    let mut calm = Session::mcts(r#""abilities": {"opening": 1, "mental": 20, "focus": 20}"#);
    calm.send(&format!("position fen {lost}"));
    calm.go("nodes 3000");
    assert!(calm.go("nodes 3000").extra("tilt").is_none());
    // A low budget too.
    let mut b = Session::mcts(r#""abilities": {"opening": 1, "mental": 4}"#);
    b.send("setoption name NodeClock value true");
    b.send(&format!("position fen {MIDDLEGAME}"));
    assert!(b.go("wtime 60000 btime 60000 winc 100 binc 100").extra("tilt").is_none());
    assert_eq!(b.go("wtime 11999 btime 60000 winc 100 binc 100").extra("tilt").as_deref(), Some("budget"));
    // Glass mental: shaken from -60 cp on.
    let mut g = Session::mcts(r#""abilities": {"opening": 1}, "talent": {"stage": 1, "flaw": "glass_mental"}"#);
    g.send("position fen 6k1/5ppp/8/8/8/8/3n1PPP/3R2K1 w - - 0 1");
    let first = g.go("nodes 3000");
    let cp: i32 = first.score().strip_prefix("cp ").map(|v| v.parse().unwrap()).unwrap_or(0);
    let second = g.go("nodes 3000");
    if cp <= -60 {
        assert_eq!(second.extra("tilt").as_deref(), Some("score"), "{cp}");
    } else {
        assert!(second.extra("tilt").is_none(), "{cp}");
    }
}

// ----- abilities, talent, pack -----------------------------------------------------------

/// Bestmoves and final lines of a profile over a few positions.
fn fingerprint(members: &str, nodes: u64) -> Vec<String> {
    let mut s = Session::mcts(members);
    let mut out = Vec::new();
    for fen in [MIDDLEGAME, KIWIPETE, ENDGAME, ITALIAN] {
        s.send("ucinewgame");
        s.send(&format!("position fen {fen}"));
        let go = s.go(&format!("nodes {nodes}"));
        out.extend(go.stable());
    }
    out
}

#[test]
fn every_ability_changes_the_play() {
    let base = fingerprint(STANDARD, 6000);
    for (name, members) in [
        ("vision 1", r#""abilities": {"opening": 1, "vision": 1}"#),
        ("vision 20", r#""abilities": {"opening": 1, "vision": 20}"#),
        ("focus 1", r#""abilities": {"opening": 1, "focus": 1}"#),
        ("focus 20", r#""abilities": {"opening": 1, "focus": 20}"#),
        ("positional 1", r#""abilities": {"opening": 1, "positional": 1}"#),
        ("positional 20", r#""abilities": {"opening": 1, "positional": 20}"#),
        ("endgame 1", r#""abilities": {"opening": 1, "endgame": 1}"#),
        ("memory 1", r#""abilities": {"opening": 1, "memory": 1}"#),
        ("memory 20", r#""abilities": {"opening": 1, "memory": 20}"#),
    ] {
        assert_ne!(fingerprint(members, 6000), base, "{name} changes nothing");
    }
    // Vision is the width of the root: more children opened at vision 20.
    let width = |members: &str| {
        let mut s = Session::mcts(members);
        s.send(&format!("position fen {MIDDLEGAME}"));
        s.go("nodes 20000").playout_field("treenodes")
    };
    assert_ne!(width(r#""abilities": {"opening": 1, "vision": 1}"#), width(r#""abilities": {"opening": 1, "vision": 20}"#));
    // Memory caps the tree: memory 1 at B = 1000 fills it.
    let mut s = Session::mcts(r#""abilities": {"opening": 1, "memory": 1}"#);
    s.send("setoption name BaseBudget value 1000");
    s.send(&format!("position fen {ENDGAME}"));
    let go = s.go("nodes 20000");
    assert_eq!(go.playout_field("treefull"), 1);
    assert!(go.playout_field("treenodes") <= 8 * 16);
    s.profile_of("mcts", r#""abilities": {"opening": 1, "memory": 20}"#);
    s.send("setoption name BaseBudget value 1000");
    assert_eq!(s.go("nodes 20000").playout_field("treefull"), 0);
    // Opening knowledge sets the number of book moves; mental the tilt
    // (tested above); calc and diligence are not engine levers.
    let mut s = Session::mcts(r#""abilities": {"opening": 20}"#);
    s.send("position startpos moves e2e4 e7e5");
    assert!(s.go("nodes 3000").extra("book").is_some());
    s.profile_of("mcts", r#""abilities": {"opening": 1}"#);
    assert!(s.go("nodes 3000").extra("book").is_none());
}

#[test]
fn every_personality_axis_changes_the_play() {
    let base = fingerprint(STANDARD, 6000);
    for axis in ["aggression", "materialism", "structure", "trade"] {
        for v in [-200, 200] {
            let members = format!(
                r#""abilities": {{"opening": 1}}, "personality": {{"{axis}": {v}}}, "talent": {{"style_window_cp": 50}}"#
            );
            let fp = fingerprint(&members, 6000);
            assert_ne!(fp, base, "{axis} {v} changes nothing");
        }
    }
    // Contempt moves the draw value (above), budget habit the allowance.
    let mut s = Session::mcts(r#""abilities": {"opening": 1}, "personality": {"budget_habit": 200}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(s.go("wtime 300000 btime 300000").nodes(), move_allowance(300_000, 0, 200));
    assert_ne!(move_allowance(300_000, 0, 200), move_allowance(300_000, 0, 0));
    // Contempt also changes the value of draws inside the tree.
    let mut a = Session::mcts(r#""abilities": {"opening": 1}, "personality": {"contempt": 200}"#);
    let mut b = Session::mcts(r#""abilities": {"opening": 1}, "personality": {"contempt": -200}"#);
    for s in [&mut a, &mut b] {
        s.send("position fen 6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1 moves d1e1 g8f8 e1d1 f8g8 d1e1 g8f8 e1d1");
    }
    assert_ne!(a.go("nodes 4000").stable(), b.go("nodes 4000").stable());
}

#[test]
fn an_awakened_talent_plays_like_all_twenty_except_its_flaw() {
    let all20 = r#""abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 20, "endgame": 20, "positional": 20, "memory": 20, "diligence": 20}"#;
    let moves = " moves e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7 h2h3 h7h6";
    let run = |members: &str| {
        let mut s = Session::mcts(members);
        s.send("setoption name Seed value 3");
        s.send(&format!("position startpos{moves}"));
        s.go("nodes 8000").stable()
    };
    // Stage 1 widens the style window to 25 cp; otherwise it is all 20.
    assert_eq!(run(r#""talent": {"stage": 1}"#), run(&format!(r#"{all20}, "talent": {{"style_window_cp": 25}}"#)));
    assert_eq!(run(r#""talent": {"stage": 2, "style_window_cp": 20}"#), run(all20));
    // The endgame flaw is endgame knowledge 3.
    let flawed = r#""talent": {"stage": 2, "style_window_cp": 20, "flaw": "endgame"}"#;
    let all20_endgame3 = all20.replace(r#""endgame": 20"#, r#""endgame": 3"#);
    assert_eq!(run(flawed), run(&all20_endgame3));
    // A dormant talent block changes nothing.
    assert_eq!(run(r#""abilities": {"opening": 1}, "talent": {"stage": 0, "pack_level": 0}"#), run(STANDARD));
    assert_eq!(run(r#""abilities": {"opening": 1}, "talent": {"stage": 0, "flaw": "endgame"}"#), run(STANDARD));
    // The pack level of a talent is the pack.
    assert_eq!(run(r#""talent": {"stage": 3, "pack_level": 2, "style_window_cp": 20}"#), run(&format!(r#"{all20}, "talent": {{"pack_level": 2}}"#)));
    // The budget binge flaw spends a fifteenth of the remaining budget.
    let mut s = Session::mcts(r#""talent": {"stage": 1, "flaw": "budget_binge"}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position startpos{moves}"));
    assert_eq!(s.go("wtime 300000 btime 300000").nodes(), 20_000);
}

#[test]
fn pack_levels_change_the_play_and_keep_it_deterministic() {
    let fps: Vec<Vec<String>> = (0..=3u8).map(|l| fingerprint(&pack(l), 20_000)).collect();
    for l in 0..=3usize {
        assert_eq!(fingerprint(&pack(l as u8), 20_000), fps[l], "pack {l} is not deterministic");
        for m in l + 1..=3 {
            assert_ne!(fps[l], fps[m], "pack {l} and {m} play alike");
        }
    }
    // The pack line: verification nodes within the move's nodes, the root
    // verification depth at most the level's.
    for (level, max_root) in [(1u8, 2u64), (2, 3), (3, 4)] {
        let mut s = Session::mcts(&pack(level));
        s.send(&format!("position fen {MIDDLEGAME}"));
        let go = s.go("nodes 30000");
        let line = go.extra("verifynodes").unwrap();
        let (v, d) = line.split_once(" rootverify=").unwrap();
        let (v, d): (u64, u64) = (v.parse().unwrap(), d.parse().unwrap());
        assert!(v > 0 && v < go.nodes() && d >= 1 && d <= max_root, "{line}");
    }
}

/// Regression (reports/m3-verification.md): tactical positions where the
/// root verification finishes no round. The verification stays within its
/// shares (root 1/4, tree 1/2 of the move's nodes), so at least a quarter
/// of the nodes go to playouts and a move of 10,000 nodes finishes many.
#[test]
fn the_pack_verification_never_takes_the_whole_move() {
    let fens = [
        "1rbk1bnr/p2p1pp1/2p1p3/2n3qQ/1pP1PP2/P2B2P1/1PNPN2P/R1B1K1R1 w Q - 0 19",
        "2b2bnr/r1ppkp1p/n6B/pp2pQp1/2Pq1N1P/P4P2/1P2P1PR/RN2KB2 w Q - 2 14",
        "rn2k3/4pp1r/p2p1np1/1pp2P1P/N3b3/PPqP3N/2P1K2P/R1B1bB1R w q - 1 19",
        KIWIPETE,
    ];
    for fen in fens {
        for level in 1..=3u8 {
            for n in [10_000u64, 20_000] {
                let mut s = Session::mcts(&pack(level));
                s.send(&format!("position fen {fen}"));
                let go = s.go(&format!("nodes {n}"));
                assert_eq!(go.nodes(), n);
                let line = go.extra("verifynodes").unwrap();
                let v: u64 = line.split_once(' ').unwrap().0.parse().unwrap();
                let playouts = go.playout_field("playouts");
                assert!(v * 4 <= n * 3, "pack {level} {n} {fen}: verifynodes {v}");
                // Kiwipete's quiescence searches are so large that even
                // pack 0 finishes only 33 playouts in 10,000 nodes.
                let least = if fen == KIWIPETE { 8 } else { 16 };
                assert!(playouts >= least, "pack {level} {n} {fen}: {playouts} playouts");
            }
        }
    }
}

/// Regression (reports/m3-verification.md): the most visited root move is
/// proven lost late in the search (Nxa7 allows mate in 2). It must not be
/// played through the fallback with the root's static evaluation.
#[test]
fn a_root_move_proven_lost_late_is_not_played() {
    let fen = "2r3k1/Bp6/2np4/4p3/P6R/5R2/1P2K3/8 b - - 0 31";
    for (members, n) in [(STANDARD.to_string(), 40_000u64), (pack(1), 12_000), (pack(1), 40_000), (pack(3), 16_000)] {
        let mut s = Session::mcts(&members);
        s.send(&format!("position fen {fen}"));
        let go = s.go(&format!("nodes {n}"));
        assert_ne!(go.best, "c6a7", "{members} {n}");
        assert_ne!(go.extra("style").as_deref(), Some("off reason=depth"), "{members} {n}");
        assert!(go.pv().len() > 1, "{members} {n}: {:?}", go.pv());
    }
}

/// Regression (reports/m3-verification.md): a threefold repetition through
/// a quiet retreat (prior about 3 permille) was never opened at league
/// budgets, so the draw value could not choose it. A root move that
/// claims a draw now gets at least a queen promotion's raw prior.
#[test]
fn the_root_opens_a_move_that_claims_a_draw() {
    for (draw, want) in [(150, true), (10_000, true), (-150, false)] {
        let mut s = Session::mcts(r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#);
        s.send(&format!("setoption name DrawScore value {draw}"));
        s.send("position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1");
        let go = s.go("nodes 20000");
        assert_eq!(go.best == "f6g8", want, "DrawScore {draw}: {} {}", go.best, go.score());
    }
}

// ----- searchmoves, stop, wall clock, memory ---------------------------------------------

#[test]
fn searchmoves_restricts_the_root() {
    let mut s = Session::mcts(&pack(1));
    s.send(&format!("position fen {MIDDLEGAME}"));
    let go = s.go("nodes 5000 searchmoves a2a3 h2h3");
    assert!(["a2a3", "h2h3"].contains(&go.best.as_str()));
    assert_eq!(go.nodes(), 5000);
    let go = s.go("nodes 3000 searchmoves a2a3");
    assert_eq!(go.best, "a2a3");
    assert_eq!(go.extra("style").as_deref(), Some("off reason=forced"));
}

#[test]
fn stop_depth_and_wall_clock_searches_work() {
    let mut s = Session::mcts(&pack(1));
    s.stop_at_once = true;
    let go = s.go("infinite");
    assert!(go.nodes() < 2048, "{}", go.nodes());
    assert!(s.legal().contains(&go.best));
    s.stop_at_once = false;
    let go = s.go("movetime 60");
    assert!(go.nodes() > 0);
    assert!(matches!(go.extra("stop").as_deref(), Some("time") | Some("depth")));
    // go depth d: 2^(d + 3) playouts.
    for (d, playouts) in [(1u32, 16u64), (2, 32), (4, 128)] {
        s.send("ucinewgame");
        s.send(&format!("position fen {MIDDLEGAME}"));
        let go = s.go(&format!("depth {d}"));
        assert_eq!((go.playout_field("playouts"), go.extra("stop").as_deref()), (playouts, Some("depth")));
        s.send("ucinewgame");
        assert_eq!(s.go(&format!("depth {d}")).stable(), go.stable());
    }
    let go = s.go("nodes 1000 depth 100");
    assert_eq!(go.nodes(), 1000);
}

#[test]
fn infinite_stop_and_movetime_answer_in_time() {
    use std::time::{Duration, Instant};
    // Through the real executable: stop after 100 ms, movetime 200.
    let mut child = Command::new(env!("CARGO_BIN_EXE_cec-engine"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .expect("engine binary starts");
    let mut stdin = child.stdin.take().unwrap();
    let stdout = child.stdout.take().unwrap();
    let (tx, rx) = std::sync::mpsc::channel::<String>();
    let reader = thread::spawn(move || {
        use std::io::BufRead;
        for line in std::io::BufReader::new(stdout).lines().map_while(Result::ok) {
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    let wait_best = |rx: &std::sync::mpsc::Receiver<String>, limit: Duration| {
        let start = Instant::now();
        loop {
            let left = limit.checked_sub(start.elapsed()).expect("bestmove in time");
            let line = rx.recv_timeout(left).expect("bestmove in time");
            if line.starts_with("bestmove") {
                return start.elapsed();
            }
        }
    };
    writeln!(stdin, "setoption name Profile value {{\"family\": \"mcts\", \"abilities\": {{\"opening\": 1}}}}").unwrap();
    writeln!(stdin, "position fen {MIDDLEGAME}").unwrap();
    writeln!(stdin, "go infinite").unwrap();
    thread::sleep(Duration::from_millis(100));
    let t = Instant::now();
    writeln!(stdin, "stop").unwrap();
    wait_best(&rx, Duration::from_millis(2000));
    assert!(t.elapsed() < Duration::from_millis(400), "{:?}", t.elapsed());
    writeln!(stdin, "go movetime 200").unwrap();
    let took = wait_best(&rx, Duration::from_millis(3000));
    assert!(took < Duration::from_millis(600), "{took:?}");
    writeln!(stdin, "quit").unwrap();
    drop(stdin);
    reader.join().unwrap();
    assert!(child.wait().unwrap().success());
}

#[test]
fn a_small_hash_bounds_the_tree() {
    let mut s = Session::mcts(STANDARD);
    s.send("setoption name Hash value 1");
    s.send(&format!("position fen {MIDDLEGAME}"));
    let go = s.go("nodes 2000000");
    assert_eq!(go.nodes(), 2_000_000);
    assert!(go.playout_field("treebytes") <= 4 << 20, "{}", go.playout_field("treebytes"));
    assert_eq!(go.playout_field("treefull"), 1);
    let again = s.go("nodes 2000000");
    s.send("ucinewgame");
    let fresh = s.go("nodes 2000000");
    assert_eq!(fresh.stable(), go.stable(), "a full tree is deterministic");
    assert!(s.legal().contains(&again.best));
}
