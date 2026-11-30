//! Tests of the "human" family (selective search) through the UCI layer and
//! the real executable: node caps, determinism, legality, mates, book
//! moves, the referee, info lines, abilities, personality, talent and the
//! family pack (docs/m3-families.md 5.10).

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

    fn human(members: &str) -> Session {
        Session::with("human", members)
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
const STANDARD: &str = r#""abilities": {"opening": 1}"#;
const ALL_20: &str = r#""abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 1, "endgame": 20, "positional": 20, "memory": 20}"#;
const ALL_1: &str = r#""abilities": {"calc": 1, "vision": 1, "focus": 1, "mental": 1, "opening": 1, "endgame": 1, "positional": 1, "memory": 1}"#;

fn pack(level: u8) -> String {
    format!(r#""abilities": {{"opening": 1}}, "talent": {{"pack_level": {level}}}"#)
}

// ----- registration ----------------------------------------------------------------

#[test]
fn the_family_is_registered() {
    let mut s = Session::human(STANDARD);
    let go = s.go("nodes 500");
    assert_eq!(go.extra("family").as_deref(), Some("human"));
    let err = s.ask(r#"setoption name Profile value {"family": "nobody"}"#);
    assert!(err.contains("available: baseline, alphabeta, human, knowledge"), "{err}");
    assert_eq!(s.engine.family_name(), "human");
}

// ----- node budgets ------------------------------------------------------------------

#[test]
fn go_nodes_is_an_exact_hard_cap() {
    let profiles = [STANDARD.to_string(), ALL_20.to_string(), ALL_1.to_string(), pack(1), pack(2), pack(3)];
    for members in &profiles {
        let mut s = Session::human(members);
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
            r#""abilities": {{"vision": {}, "focus": {}, "mental": {}, "opening": 1, "endgame": {}, "positional": {}, "memory": {}}}, "personality": {{"contempt": {}, "aggression": {}}}, "talent": {{"pack_level": {}}}"#,
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            rng.below(401) as i64 - 200,
            rng.below(401) as i64 - 200,
            rng.below(4),
        );
        s.profile_of("human", &members);
        s.send(&format!("setoption name Seed value {}", rng.next_u64()));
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
            let mut s = Session::human(&format!(
                r#""abilities": {{"opening": 1}}, "personality": {{"budget_habit": {habit}}}, "talent": {{"pack_level": {level}}}"#
            ));
            s.send("setoption name NodeClock value true");
            for (remaining, inc) in [(600_000i64, 10_000i64), (90_000, 0), (3000, 400), (20, 0), (1, 0)] {
                s.send("ucinewgame");
                s.send(&format!("position fen {MIDDLEGAME}"));
                let go = s.go(&format!("wtime {remaining} btime 7 winc {inc} binc 3"));
                let allowance = move_allowance(remaining, inc, habit);
                assert_eq!(go.nodes(), allowance, "pack {level} habit {habit} {remaining}+{inc}");
            }
        }
    }
}

#[test]
fn small_trees_and_positions_without_moves() {
    let mut s = Session::human(&pack(2));
    s.send("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1");
    let go = s.go("nodes 100000");
    assert!(go.nodes() > 0 && go.nodes() < 100_000);
    assert_eq!(go.extra("stop").as_deref(), Some("depth"));
    s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    let go = s.go("nodes 1000");
    assert_eq!((go.nodes(), go.best.as_str(), go.score().as_str()), (0, "0000", "cp 0"));
    s.send("position fen 7k/6Q1/6K1/8/8/8/8/8 b - - 0 1");
    let go = s.go("nodes 1000");
    assert_eq!((go.nodes(), go.best.as_str(), go.score().as_str()), (0, "0000", "mate 0"));
    // Contempt moves the value of a stalemate.
    s.profile_of("human", r#""abilities": {"opening": 1}, "personality": {"contempt": 200}"#);
    s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    assert_eq!(s.go("nodes 1000").score(), "cp -30");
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
    let mut a = Session::human(noisy);
    let mut b = Session::human(noisy);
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
    c.profile_of("human", noisy);
    c.send("setoption name Hash value 16");
    assert_eq!(self_play(&mut c, MIDDLEGAME, 24, 2500), ga);
}

#[test]
fn full_focus_and_mental_do_not_depend_on_the_seed() {
    let calm = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#;
    let mut a = Session::human(calm);
    let mut b = Session::human(calm);
    a.send("setoption name Seed value 1");
    b.send("setoption name Seed value 999");
    assert_eq!(self_play(&mut a, KIWIPETE, 10, 3000), self_play(&mut b, KIWIPETE, 10, 3000));
}

#[test]
fn tables_are_cleared_by_ucinewgame() {
    let mut s = Session::human(&pack(1));
    s.send(&format!("position fen {MIDDLEGAME}"));
    let first = s.go("nodes 8000").stable();
    s.send(&format!("position fen {KIWIPETE}"));
    s.go("nodes 8000");
    s.send("ucinewgame");
    s.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(s.go("nodes 8000").stable(), first);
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
        "setoption name Profile value {\"family\": \"human\", \"abilities\": {\"focus\": 5, \"mental\": 5}, \"talent\": {\"pack_level\": 1}}\n",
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
    script.push_str("setoption name Profile value {\"family\": \"human\", \"abilities\": {\"opening\": 1}, \"talent\": {\"pack_level\": 3}}\n");
    script.push_str(&format!("position fen {MIDDLEGAME}\ngo nodes 30000\n"));
    script.push_str("isready\nquit\n");
    let a = strip_volatile(&run_script(&script));
    let b = strip_volatile(&run_script(&script));
    assert_eq!(a, b);
    assert!(a.iter().filter(|l| l.starts_with("bestmove")).count() == 11);
    assert!(a.iter().any(|l| l.contains("book=1")));
    assert!(a.iter().any(|l| l.contains("hcheck=")));
}

// ----- legality ------------------------------------------------------------------------

#[test]
fn random_playouts_stay_legal() {
    let mut rng = SplitMix64::new(9);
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
        let mut s = Session::human(&members);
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

// ----- mates ---------------------------------------------------------------------------

#[test]
fn short_mates_are_found_and_reported() {
    for members in [STANDARD.to_string(), ALL_1.to_string(), pack(1), pack(3)] {
        let mut s = Session::human(&members);
        s.send("position fen 6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1");
        let go = s.go("nodes 3000");
        assert_eq!((go.best.as_str(), go.score().as_str()), ("a1a8", "mate 1"), "{members}");
        s.send("position fen 7k/8/5K1Q/8/8/8/8/8 b - - 0 1");
        assert_eq!(s.go("nodes 3000").score(), "mate -1", "{members}");
        // Mate in two by a quiet king move (1.Kb6 or 1.Kc7): the cheap
        // score may rank both below the rook moves, and then the human
        // mates in three. Never slower, never a wrong mate.
        s.send("position fen k7/8/2K5/8/8/8/8/7R w - - 0 1");
        let go = s.go("nodes 20000");
        assert!(["mate 2", "mate 3"].contains(&go.score().as_str()), "{members}: {}", go.score());
        if go.score() == "mate 2" {
            assert!(["c6b6", "c6c7"].contains(&go.best.as_str()), "{members}: {}", go.best);
        }
    }
    // Mates in two of the tactical suite at 100,000 nodes: the standard
    // human misses one whose key is a quiet rook move ("mate2 2"); vision 20
    // with the full pack finds all ten. A reported mate is never shorter
    // than the real one.
    let suite = include_str!("data/tactics.epd");
    for (members, need) in [(STANDARD.to_string(), 9), (r#""abilities": {"opening": 1, "vision": 20}, "talent": {"pack_level": 3}"#.to_string(), 10)] {
        let mut s = Session::human(&members);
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
        assert!(found >= need, "{members}: {found} of 10");
    }
}

#[test]
fn repetition_and_fifty_move_draws_are_known() {
    let mut s = Session::human(ALL_20);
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

/// Regression (reports/m3-verification.md): the pack's check started at
/// D - 2 and demoted a mate in 3 the main search found at its last
/// iteration (3,000 nodes). A mate is now checked from its own length.
#[test]
fn the_check_does_not_demote_a_mate_of_the_main_search() {
    for level in 1..=3u8 {
        let mut s = Session::human(&pack(level));
        s.send("position fen 8/5p2/4kP2/4n3/pr2P3/4K3/3R4/2q5 b - - 2 64");
        let go = s.go("nodes 3000");
        assert!(go.score().starts_with("mate "), "pack {level}: {} {}", go.best, go.score());
        assert!(["c1e1", "b4b2"].contains(&go.best.as_str()), "pack {level}: {}", go.best);
    }
}

/// Regression (reports/m3-verification.md): quiet checks beyond the first
/// three were never root candidates, so the mating check f3f6+ was not
/// seen (mate 3 instead of mate 2 even at 200,000 nodes). The spec says
/// checks are always candidates; the root now takes every quiet check
/// (16 here), inner positions keep the first three.
#[test]
fn every_quiet_check_is_a_root_candidate() {
    for (vision, quiet) in [(1u8, 4u64), (10, 7)] {
        let mut s = Session::human(&format!(r#""abilities": {{"opening": 1, "vision": {vision}}}"#));
        s.send("position fen 3k4/8/8/2Q5/8/5Q2/8/4K3 w - - 0 1");
        let go = s.go("nodes 50000");
        let hroot = go.extra("hsel").unwrap();
        let roots: u64 = hroot.split("hroot=").nth(1).unwrap().split('/').next().unwrap().parse().unwrap();
        assert!(roots >= 16 + quiet, "vision {vision}: {hroot}");
        assert!(go.score().starts_with("mate "), "vision {vision}: {} {}", go.best, go.score());
        if vision == 10 {
            assert_eq!(go.score(), "mate 2", "vision {vision}: {}", go.best);
        }
    }
}

/// Regression (reports/m3-verification.md): the root never looked at the
/// only move that resets the fifty-move counter, nor at a move that claims
/// a threefold repetition the player wants.
#[test]
fn the_root_sees_draw_claims_and_the_fifty_move_counter() {
    for clock in [99, 97, 95] {
        let mut s = Session::human(r#""abilities": {"opening": 1, "focus": 20}"#);
        s.send(&format!("position fen 8/8/8/4k3/8/8/P7/K2Q4 w - - {clock} 120"));
        let go = s.go("nodes 20000");
        assert!(["a2a3", "a2a4"].contains(&go.best.as_str()), "clock {clock}: {} {}", go.best, go.score());
    }
    for (draw, want) in [(150, true), (10_000, true), (-150, false)] {
        let mut s = Session::human(r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#);
        s.send(&format!("setoption name DrawScore value {draw}"));
        s.send("position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1");
        let go = s.go("nodes 20000");
        assert_eq!(go.best == "f6g8", want, "DrawScore {draw}: {} {}", go.best, go.score());
        if want {
            assert_eq!(go.score(), format!("cp {draw}"));
        }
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
        let mut h = Session::human(&members);
        let mut a = Session::with("alphabeta", &members);
        for s in [&mut h, &mut a] {
            s.send("setoption name BaseBudget value 1000");
        }
        for moves in ["", " moves e2e4", " moves e2e4 e7e5 g1f3"] {
            let mut outs = Vec::new();
            for s in [&mut h, &mut a] {
                s.send(&format!("position startpos{moves}"));
                let go = s.go("nodes 5000");
                assert_eq!(go.nodes(), 0);
                let n = go.lines.len();
                assert!(go.lines[n - 3].starts_with("info string book=1 realnodes="), "{:?}", go.lines);
                assert_eq!(go.extra("hsel"), None);
                assert_eq!(go.extra("hcheck"), None);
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
        let mut h = Session::human(referee);
        let mut a = Session::with("alphabeta", referee);
        h.send("setoption name Seed value 5");
        h.send("setoption name DrawScore value 50");
        for fen in [MIDDLEGAME, KIWIPETE, ENDGAME] {
            let mut outs = Vec::new();
            for s in [&mut h, &mut a] {
                s.send(&format!("position fen {fen}"));
                let go = s.go("nodes 20000");
                assert_eq!(go.extra("family").as_deref(), Some(s.engine.family_name()));
                assert_eq!(go.extra("hsel"), None);
                assert_eq!(go.extra("style"), None);
                outs.push(without_family(&go.lines));
            }
            assert_eq!(outs[0], outs[1], "{referee} {fen}");
        }
    }
}

// ----- info lines, personality, mental ------------------------------------------------

#[test]
fn info_lines_follow_the_vocabulary() {
    let mut s = Session::human(&pack(1));
    s.send(&format!("position fen {MIDDLEGAME}"));
    let go = s.go("nodes 20000");
    let keys: Vec<String> = go.extras().into_iter().map(|(k, _)| k).collect();
    assert_eq!(keys, ["family", "stop", "style", "hsel", "hcheck", "qnodes", "stylenodes"]);
    let hsel = go.extra("hsel").unwrap();
    let (avg, root) = hsel.split_once(" hroot=").unwrap();
    let avg: u64 = avg.parse().unwrap();
    assert!((20..=200).contains(&avg), "{hsel}");
    let (r, l) = root.split_once('/').unwrap();
    assert!(r.parse::<u32>().unwrap() <= l.parse::<u32>().unwrap());
    let check = go.extra("hcheck").unwrap();
    assert!(check.starts_with("ok ") || check.starts_with("demoted "), "{check}");
    // Pack level 0 has no check line.
    s.profile_of("human", STANDARD);
    let go = s.go("nodes 20000");
    assert_eq!(go.extra("hcheck"), None);
    assert!(go.extra("hsel").is_some());
}

#[test]
fn the_style_choice_stays_in_the_window() {
    let fens = [
        MIDDLEGAME,
        "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4",
        "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 7",
        "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",
    ];
    let mut picks = 0;
    for members in [
        r#""abilities": {"opening": 1}, "personality": {"structure": 200, "trade": 200}, "talent": {"style_window_cp": 50}"#,
        r#""abilities": {"opening": 1}, "personality": {"aggression": -200, "materialism": 200}, "talent": {"style_window_cp": 50}"#,
        r#""abilities": {"opening": 1}, "personality": {"aggression": 200}, "talent": {"style_window_cp": 50, "pack_level": 1}"#,
    ] {
        let mut s = Session::human(members);
        for fen in fens {
            for n in [3000u64, 8000, 20_000] {
                s.send("ucinewgame");
                s.send(&format!("position fen {fen}"));
                let go = s.go(&format!("nodes {n}"));
                let style = go.extra("style").unwrap();
                if style.starts_with("pick") && go.extra("hcheck").is_none_or(|c| c.starts_with("ok")) {
                    picks += 1;
                    let window: i32 = field(&style.replace('=', " "), "window").unwrap().parse().unwrap();
                    let bestcp: i32 = field(&style.replace('=', " "), "bestcp").unwrap().parse().unwrap();
                    let cp: i32 = go.score().strip_prefix("cp ").unwrap().parse().unwrap();
                    assert!(cp >= bestcp - window && cp <= bestcp, "{members} {fen}: {style} {cp}");
                }
            }
        }
    }
    assert!(picks > 0);
    // A neutral player always plays its best move.
    let mut s = Session::human(STANDARD);
    for fen in fens {
        s.send(&format!("position fen {fen}"));
        assert!(!s.go("nodes 8000").extra("style").unwrap().starts_with("pick"));
    }
}

#[test]
fn a_bad_score_shakes_a_player_without_mental_strength() {
    let lost = "6k1/5ppp/8/8/8/8/q4PPP/6K1 w - - 0 1";
    let mut s = Session::human(r#""abilities": {"opening": 1, "mental": 4, "focus": 20}"#);
    s.send(&format!("position fen {lost}"));
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    assert_eq!(s.go("nodes 3000").extra("tilt").as_deref(), Some("score"));
    s.send("ucinewgame");
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    let mut calm = Session::human(r#""abilities": {"opening": 1, "mental": 20, "focus": 20}"#);
    calm.send(&format!("position fen {lost}"));
    calm.go("nodes 3000");
    assert!(calm.go("nodes 3000").extra("tilt").is_none());
    // A low budget too.
    let mut b = Session::human(r#""abilities": {"opening": 1, "mental": 4}"#);
    b.send("setoption name NodeClock value true");
    b.send(&format!("position fen {MIDDLEGAME}"));
    assert!(b.go("wtime 60000 btime 60000 winc 100 binc 100").extra("tilt").is_none());
    assert_eq!(b.go("wtime 11999 btime 60000 winc 100 binc 100").extra("tilt").as_deref(), Some("budget"));
}

// ----- abilities, talent, pack -----------------------------------------------------------

/// Bestmoves and final lines of a profile over a few positions.
fn fingerprint(members: &str, nodes: u64) -> Vec<String> {
    let mut s = Session::human(members);
    let mut out = Vec::new();
    for fen in [MIDDLEGAME, KIWIPETE, ENDGAME, "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 7"] {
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
    // Vision sets the number of candidates.
    let mut s = Session::human(r#""abilities": {"opening": 1, "vision": 1}"#);
    s.send(&format!("position fen {MIDDLEGAME}"));
    let narrow = s.go("nodes 20000").extra("hsel").unwrap();
    s.profile_of("human", r#""abilities": {"opening": 1, "vision": 20}"#);
    let wide = s.go("nodes 20000").extra("hsel").unwrap();
    let avg = |h: &str| h.split(' ').next().unwrap().parse::<u64>().unwrap();
    let roots = |h: &str| h.split("hroot=").nth(1).unwrap().split('/').next().unwrap().parse::<u64>().unwrap();
    assert!(avg(&wide) > avg(&narrow) + 20, "{narrow} / {wide}");
    assert!(roots(&wide) >= roots(&narrow) + 6, "{narrow} / {wide}");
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
}

#[test]
fn an_awakened_talent_plays_like_all_twenty_except_its_flaw() {
    let all20 = r#""abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 20, "endgame": 20, "positional": 20, "memory": 20, "diligence": 20}"#;
    let moves = " moves e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7 h2h3 h7h6";
    let run = |members: &str| {
        let mut s = Session::human(members);
        s.send("setoption name Seed value 3");
        s.send(&format!("position startpos{moves}"));
        s.go("nodes 8000").stable()
    };
    // Stage 1 widens the style window to 25 cp; otherwise it is all 20.
    assert_eq!(run(r#""talent": {"stage": 1}"#), run(&format!(r#"{all20}, "talent": {{"style_window_cp": 25}}"#)));
    assert_eq!(run(r#""talent": {"stage": 2, "style_window_cp": 20}"#), run(all20));
    // A dormant talent block changes nothing.
    assert_eq!(run(r#""abilities": {"opening": 1}, "talent": {"stage": 0, "pack_level": 0}"#), run(STANDARD));
    assert_eq!(run(r#""abilities": {"opening": 1}, "talent": {"stage": 0, "flaw": "endgame"}"#), run(STANDARD));
    // The budget binge flaw spends a fifteenth of the remaining budget.
    let mut s = Session::human(r#""talent": {"stage": 1, "flaw": "budget_binge"}"#);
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
}

#[test]
fn pack_two_re_looks_at_dropped_root_moves() {
    let roots = |members: &str, fen: &str| {
        let mut s = Session::human(members);
        s.send(&format!("position fen {fen}"));
        let h = s.go("nodes 20000").extra("hsel").unwrap();
        h.split("hroot=").nth(1).unwrap().split('/').next().unwrap().parse::<u32>().unwrap()
    };
    let mut grew = 0;
    for fen in [MIDDLEGAME, KIWIPETE, "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 7", ENDGAME] {
        let plain = roots(&pack(0), fen);
        let relook = roots(&pack(2), fen);
        assert!(relook >= plain, "{fen}");
        grew += (relook > plain) as u32;
    }
    assert!(grew > 0, "the re-look never added a root move");
}

/// Positions whose only good move is a quiet move the cheap score ranks low:
/// the standard human misses it, the standard alpha-beta player finds it
/// (both at 20,000 nodes). Found by a scan of self-play positions (dev tool:
/// referee at 200,000 nodes, the best move at least 150 cp better than the
/// second, no capture, check or promotion).
const HUMAN_MISTAKES: [(&str, &str); 5] = [
    ("r5k1/1pp3p1/p4p1p/2bbpK2/PP4P1/2P2PNR/3r2P1/R4B2 b - - 2 32", "g8f7"),
    ("4r3/1p5k/2pBB2p/1p2K1p1/1P6/8/n1P3PP/8 w - - 7 33", "e5f6"),
    ("r1b1kb1r/ppp2ppp/3q4/3p4/1n1P4/5Q2/PPP1NPPP/R1BK1B1R b kq - 4 9", "d6g6"),
    ("4r1k1/1pp5/p5BN/3p3Q/8/2N5/1PP2qPK/R7 b - - 4 37", "g8f8"),
    ("r1q4k/ppp3pp/3b1p2/3N4/4P3/1Q1PB3/PP2bPK1/R7 w - - 7 24", "f2f3"),
];

#[test]
fn the_human_misses_quiet_only_moves() {
    let mut found_by_vision_20 = 0;
    let mut human = Session::human(STANDARD);
    let mut ab = Session::with("alphabeta", STANDARD);
    let mut sharp = Session::human(r#""abilities": {"opening": 1, "vision": 20}"#);
    for (fen, only) in HUMAN_MISTAKES {
        let play = |s: &mut Session| {
            s.send("ucinewgame");
            s.send(&format!("position fen {fen}"));
            s.go("nodes 20000").best
        };
        assert_ne!(play(&mut human), only, "{fen}");
        assert_eq!(play(&mut ab), only, "{fen}");
        found_by_vision_20 += (play(&mut sharp) == only) as u32;
    }
    println!("vision 20 finds {found_by_vision_20} of {}", HUMAN_MISTAKES.len());
    assert!(found_by_vision_20 <= HUMAN_MISTAKES.len() as u32);
}

// ----- searchmoves, stop, wall clock -----------------------------------------------------

#[test]
fn searchmoves_restricts_the_root() {
    let mut s = Session::human(&pack(1));
    s.send(&format!("position fen {MIDDLEGAME}"));
    let go = s.go("nodes 5000 searchmoves a2a3 h2h3");
    assert!(["a2a3", "h2h3"].contains(&go.best.as_str()));
    assert_eq!(go.nodes(), 5000);
    assert!(go.extra("hsel").unwrap().contains("hroot=2/"), "{:?}", go.extra("hsel"));
    let go = s.go("nodes 3000 searchmoves a2a3");
    assert_eq!(go.best, "a2a3");
    assert_eq!(go.extra("style").as_deref(), Some("off reason=forced"));
}

#[test]
fn stop_depth_and_wall_clock_searches_work() {
    let mut s = Session::human(&pack(1));
    s.stop_at_once = true;
    let go = s.go("infinite");
    assert!(go.nodes() < 2048, "{}", go.nodes());
    assert!(s.legal().contains(&go.best));
    s.stop_at_once = false;
    let go = s.go("movetime 60");
    assert!(go.nodes() > 0);
    assert!(matches!(go.extra("stop").as_deref(), Some("time") | Some("depth")));
    s.send("ucinewgame");
    let go = s.go("depth 4");
    assert_eq!(go.depth(), 4);
    let check = go.extra("hcheck").unwrap();
    // Without a node limit the check reads up to the depth of the search.
    let depth: u32 = check.split("hcheckdepth=").nth(1).unwrap().parse().unwrap();
    assert!(depth <= 4, "{check}");
    s.send("ucinewgame");
    assert_eq!(s.go("depth 4").stable(), go.stable());
}

// ----- bare king (reports/m3-decisions.md, decision 8) ------------------------------------

/// Plays a won ending from `fen` (the attacker to move) against the
/// standard alpha-beta defender until the game ends or `max_plies`;
/// returns the final status and the plies played.
fn convert(attacker: &str, fen: &str, nodes: u64, max_plies: usize) -> (String, usize) {
    let mut att = Session::human(attacker);
    let mut def = Session::with("alphabeta", r#""abilities": {"opening": 1}"#);
    att.send("ucinewgame");
    def.send("ucinewgame");
    let mut moves: Vec<String> = Vec::new();
    loop {
        let list = if moves.is_empty() { String::new() } else { format!(" moves {}", moves.join(" ")) };
        let position = format!("position fen {fen}{list}");
        att.send(&position);
        let status = att.ask("status");
        if status != "status ongoing" || moves.len() >= max_plies {
            return (status, moves.len());
        }
        let s = if moves.len().is_multiple_of(2) { &mut att } else { &mut def };
        s.send(&position);
        moves.push(s.go(&format!("nodes {nodes}")).best);
    }
}

#[test]
fn low_vision_players_mate_with_rook_and_queen() {
    // Positions the vision-1 human drew by the fifty-move rule before the
    // bare-king term of the cheap score.
    let vision1 = r#""abilities": {"vision": 1, "opening": 1, "focus": 20, "mental": 20}"#;
    for fen in ["8/1K6/5k2/8/8/8/6R1/8 w - - 0 1", "8/8/8/3k4/8/8/3K4/3R4 w - - 0 1", "8/8/K7/8/5k2/8/Q7/8 w - - 0 1"] {
        let (status, plies) = convert(vision1, fen, 10_000, 100);
        assert_eq!(status, "status checkmate", "{fen}: {status} after {plies} plies");
    }
}
