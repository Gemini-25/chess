//! Tests of the "planner" family (a plan chosen from the position, an
//! alpha-beta search that prefers it) through the UCI layer and the real
//! executable: node caps, determinism, legality, mates, book moves, the
//! referee, info lines, the plan line, abilities, personality, talent, the
//! family pack, game continuity and stops (docs/m3-families.md 8.11,
//! 11.1).

use std::io::{Read, Write};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::thread;

use cec_engine::eval::plan::{fits, PlanId, Target as PlanTarget};
use cec_engine::family::alphabeta::time::move_allowance;
use cec_engine::position::Position;
use cec_engine::types::parse_square;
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

    fn planner(members: &str) -> Session {
        Session::with("planner", members)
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

    /// The value of `key` on the plan line (`plan`: the plan name).
    fn plan_field(&self, key: &str) -> String {
        let line = format!("plan={}", self.extra("plan").expect("plan line"));
        line.split(' ')
            .find_map(|t| t.strip_prefix(&format!("{key}=")).map(str::to_string))
            .unwrap_or_else(|| panic!("{key} missing in {line}"))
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
/// Black's isolated d-pawn, no rooks: the plan is `weak_pawn` on d5.
const IQP: &str = "3q2k1/pp3ppp/2n1bn2/3p4/8/2N1BN2/PP3PPP/3Q2K1 w - - 0 15";
const STANDARD: &str = r#""abilities": {"opening": 1}"#;
const ALL_20: &str = r#""abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 1, "endgame": 20, "positional": 20, "memory": 20}"#;
const ALL_1: &str = r#""abilities": {"calc": 1, "vision": 1, "focus": 1, "mental": 1, "opening": 1, "endgame": 1, "positional": 1, "memory": 1}"#;

fn pack(level: u8) -> String {
    format!(r#""abilities": {{"opening": 1}}, "talent": {{"pack_level": {level}}}"#)
}

// ----- registration ----------------------------------------------------------------

#[test]
fn the_family_is_registered() {
    let mut s = Session::planner(STANDARD);
    let go = s.go("nodes 500");
    assert_eq!(go.extra("family").as_deref(), Some("planner"));
    let err = s.ask(r#"setoption name Profile value {"family": "nobody"}"#);
    assert!(err.contains("available: baseline, alphabeta, human, knowledge, mcts, planner"), "{err}");
    assert_eq!(s.engine.family_name(), "planner");
}

// ----- node budgets ------------------------------------------------------------------

#[test]
fn go_nodes_is_an_exact_hard_cap() {
    let profiles = [STANDARD.to_string(), ALL_20.to_string(), ALL_1.to_string(), pack(1), pack(2), pack(3)];
    for members in &profiles {
        let mut s = Session::planner(members);
        for fen in [cec_engine::START_FEN, KIWIPETE, MIDDLEGAME, IQP] {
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
                assert_eq!(report::check(&go.extras()), Ok(()), "{:?}", go.extras());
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
        s.profile_of("planner", &members);
        s.send(&format!("setoption name Seed value {}", rng.next_u64()));
        s.send(&format!("setoption name Hash value {}", 1 + rng.below(16)));
        let fen = [KIWIPETE, MIDDLEGAME, ENDGAME, cec_engine::START_FEN, IQP][round % 5];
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
            let mut s = Session::planner(&format!(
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
    for level in [0u8, 2] {
        let mut s = Session::planner(&pack(level));
        s.send("setoption name NodeClock value true");
        s.send("position fen r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4");
        let go = s.go("wtime 600000 btime 600000 winc 0 binc 0");
        assert!(go.nodes() <= move_allowance(600_000, 0, 0) / 4, "{}", go.nodes());
        assert_eq!(go.best, "e8f7");
    }
}

#[test]
fn small_trees_and_positions_without_moves() {
    let mut s = Session::planner(&pack(2));
    s.send("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1");
    let go = s.go("nodes 100000");
    assert!(go.nodes() > 0 && go.nodes() < 100_000);
    assert_eq!(go.extra("stop").as_deref(), Some("depth"));
    assert_eq!(go.plan_field("plan"), "none");
    s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    let go = s.go("nodes 1000");
    assert_eq!((go.nodes(), go.best.as_str(), go.score().as_str()), (0, "0000", "cp 0"));
    s.send("position fen 7k/6Q1/6K1/8/8/8/8/8 b - - 0 1");
    let go = s.go("nodes 1000");
    assert_eq!((go.nodes(), go.best.as_str(), go.score().as_str()), (0, "0000", "mate 0"));
    // Contempt moves the value of a stalemate.
    s.profile_of("planner", r#""abilities": {"opening": 1}, "personality": {"contempt": 200}"#);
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
    let mut a = Session::planner(noisy);
    let mut b = Session::planner(noisy);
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
    c.profile_of("planner", noisy);
    c.send("setoption name Hash value 16");
    assert_eq!(self_play(&mut c, MIDDLEGAME, 24, 2500), ga);
}

#[test]
fn full_focus_and_mental_do_not_depend_on_the_seed() {
    let calm = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}, "talent": {"pack_level": 2}"#;
    let mut a = Session::planner(calm);
    let mut b = Session::planner(calm);
    a.send("setoption name Seed value 1");
    b.send("setoption name Seed value 999");
    assert_eq!(self_play(&mut a, KIWIPETE, 10, 3000), self_play(&mut b, KIWIPETE, 10, 3000));
}

#[test]
fn the_state_is_cleared_by_ucinewgame() {
    let mut s = Session::planner(&pack(2));
    s.send(&format!("position fen {MIDDLEGAME}"));
    let first = s.go("nodes 8000").stable();
    s.send(&format!("position fen {KIWIPETE}"));
    s.go("nodes 8000");
    s.send("ucinewgame");
    s.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(s.go("nodes 8000").stable(), first);
    // A whole game again after ucinewgame: the same plan lines.
    let plans = |s: &mut Session| -> Vec<String> {
        self_play(s, ITALIAN, 12, 2000).into_iter().filter(|l| l.starts_with("info string plan")).collect()
    };
    let one = plans(&mut s);
    assert_eq!(one.len(), 24, "{one:?}");
    assert_eq!(plans(&mut s), one);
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
        "setoption name Profile value {\"family\": \"planner\", \"abilities\": {\"focus\": 5, \"mental\": 5}, \"talent\": {\"pack_level\": 2}}\n",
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
    script.push_str("setoption name Profile value {\"family\": \"planner\", \"abilities\": {\"opening\": 1}, \"talent\": {\"pack_level\": 3}}\n");
    script.push_str(&format!("position fen {MIDDLEGAME}\ngo nodes 30000\neval\n"));
    script.push_str("isready\nquit\n");
    let a = strip_volatile(&run_script(&script));
    let b = strip_volatile(&run_script(&script));
    assert_eq!(a, b);
    assert_eq!(a.iter().filter(|l| l.starts_with("bestmove")).count(), 11);
    assert!(a.iter().any(|l| l.contains("book=1")));
    assert_eq!(a.iter().filter(|l| l.starts_with("info string plan=")).count(), 11);
    assert!(a.iter().any(|l| l.contains("plancheck=")));
}

// ----- legality ------------------------------------------------------------------------

#[test]
fn random_playouts_stay_legal() {
    let mut rng = SplitMix64::new(10);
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
        let mut s = Session::planner(&members);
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
                assert!(go.extra("plan").is_some());
                go.best
            };
            moves.push(mv);
        }
    }
}

#[test]
fn positions_that_break_the_game_are_handled() {
    // A game of twenty moves, then without ucinewgame a shorter one and
    // another line: each is treated as the first move of a new game.
    let mut s = Session::planner(&pack(2));
    let game = "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5a4 g8f6 e1g1 f8e7 f1e1 b7b5 a4b3 d7d6 c2c3 e8g8 h2h3 c6a5 b3c2 c7c5";
    s.send(&format!("position startpos moves {game}"));
    let go = s.go("nodes 3000");
    assert!(s.legal().contains(&go.best));
    let short: Vec<&str> = game.split(' ').take(8).collect();
    for moves in [short.join(" "), "d2d4 d7d5 c2c4 e7e6".to_string()] {
        s.send(&format!("position startpos moves {moves}"));
        let go = s.go("nodes 3000");
        assert!(s.legal().contains(&go.best));
        assert_eq!(go.plan_field("planage"), "0", "{moves}");
        let change = go.plan_field("planchange");
        assert_eq!(change == "1", go.plan_field("plan") != "none", "{moves}");
    }
    s.send(&format!("position fen {KIWIPETE}"));
    let go = s.go("nodes 3000");
    assert!(s.legal().contains(&go.best));
}

// ----- mates and draws -------------------------------------------------------------------

#[test]
fn short_mates_are_found_and_reported() {
    for members in [STANDARD.to_string(), ALL_1.to_string(), pack(1), pack(3)] {
        let mut s = Session::planner(&members);
        s.send("position fen 6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1");
        let go = s.go("nodes 3000");
        assert_eq!((go.best.as_str(), go.score().as_str()), ("a1a8", "mate 1"), "{members}");
        s.send("position fen 7k/8/5K1Q/8/8/8/8/8 b - - 0 1");
        assert_eq!(s.go("nodes 3000").score(), "mate -1", "{members}");
        // Mate in two by a quiet king move (1.Kb6 or 1.Kc7).
        s.send("position fen k7/8/2K5/8/8/8/8/7R w - - 0 1");
        let go = s.go("nodes 20000");
        assert_eq!(go.score(), "mate 2", "{members}");
        assert!(["c6b6", "c6c7"].contains(&go.best.as_str()), "{members}: {}", go.best);
    }
    // Mates in two of the tactical suite at 100,000 nodes. A reported mate
    // is never shorter than the real one.
    let suite = include_str!("data/tactics.epd");
    for (members, need) in [(STANDARD.to_string(), 9), (r#""abilities": {"opening": 1, "vision": 20}, "talent": {"pack_level": 2}"#.to_string(), 9)] {
        let mut s = Session::planner(&members);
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
    let mut s = Session::planner(ALL_20);
    // One move before the 50-move rule every quiet move draws; a move
    // that fits the plan keeps its root bonus (the planner's own view).
    s.send("position fen 7k/8/8/8/8/8/R7/K7 w - - 99 80");
    let go = s.go("nodes 5000");
    let fit = go.plan_field("planfit") == "1";
    assert_eq!(go.score(), if fit { "cp 20" } else { "cp 0" }, "{:?}", go.extra("plan"));
    s.send("position fen 6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1 moves d1e1 g8f8 e1d1 f8g8 d1e1 g8f8 e1d1 f8g8");
    let go = s.go("nodes 5000");
    let cp: i32 = go.score().strip_prefix("cp ").unwrap().parse().unwrap();
    assert!(cp > 300, "{cp}");
    assert_ne!(go.best, "d1e1");
}

/// Regression (reports/m3-verification.md): the pack's check search A
/// (shallower than the plan search B) overruled a mate B had found.
#[test]
fn the_check_never_overrules_a_mate_of_the_plan_search() {
    for (fen, want, mate) in [
        ("r7/2p5/p1P2k2/P4P2/3p1pp1/1n6/5Pr1/3K4 b - - 0 36", "d4d3", "mate 2"),
        ("8/5kp1/8/4n2p/7P/3B1p2/2P3r1/5N1K b - - 5 51", "e5g4", "mate 3"),
    ] {
        for level in 1..=3u8 {
            let mut s = Session::planner(&format!(r#""abilities": {{"opening": 1}}, "talent": {{"stage": 0, "pack_level": {level}}}"#));
            s.send(&format!("position fen {fen}"));
            let go = s.go("nodes 20000");
            assert_eq!((go.best.as_str(), go.score().as_str()), (want, mate), "pack {level} {fen}");
            assert!(!go.extra("plancheck").unwrap().starts_with("overruled"), "pack {level} {fen}");
        }
    }
}

/// Regression (reports/m3-verification.md): a root move that fits the plan
/// and draws at once by the rules got the 20 cp root bonus, so the
/// planner's draw value was DrawScore + 20.
#[test]
fn an_immediate_draw_gets_no_plan_bonus() {
    for draw in [0, 40, -40] {
        let mut s = Session::planner(r#""abilities": {"focus": 20, "mental": 20, "opening": 1}"#);
        s.send(&format!("setoption name DrawScore value {draw}"));
        s.send("position fen 8/8/8/4k3/8/8/8/K2Q4 b - - 99 120");
        let go = s.go("nodes 20000");
        assert_eq!(go.score(), format!("cp {draw}"), "DrawScore {draw}: {}", go.best);
    }
}

// ----- book moves and the referee ------------------------------------------------------

#[test]
fn book_moves_are_free_and_family_independent() {
    for members in [
        r#""abilities": {"opening": 20}"#.to_string(),
        r#""abilities": {"opening": 15}, "personality": {"aggression": 150}, "talent": {"style_window_cp": 40}"#.to_string(),
        r#""talent": {"stage": 2, "pack_level": 2}"#.to_string(),
        r#""talent": {"stage": 3, "pack_level": 3}"#.to_string(),
    ] {
        let mut p = Session::planner(&members);
        let mut a = Session::with("alphabeta", &members);
        for s in [&mut p, &mut a] {
            s.send("setoption name BaseBudget value 1000");
        }
        for moves in ["", " moves e2e4", " moves e2e4 e7e5 g1f3"] {
            let mut outs = Vec::new();
            for s in [&mut p, &mut a] {
                s.send(&format!("position startpos{moves}"));
                let go = s.go("nodes 5000");
                assert_eq!(go.nodes(), 0);
                let n = go.lines.len();
                assert!(go.lines[n - 3].starts_with("info string book=1 realnodes="), "{:?}", go.lines);
                assert_eq!(go.extra("plancheck"), None);
                assert_eq!(report::check(&go.extras()), Ok(()));
                outs.push(
                    without_family(&go.lines).into_iter().filter(|l| !l.starts_with("info string plan=")).collect::<Vec<_>>(),
                );
            }
            assert_eq!(outs[0], outs[1], "{members} {moves}");
            // The planner still chooses and reports its plan.
            p.send(&format!("position startpos{moves}"));
            let go = p.go("nodes 5000");
            assert!(go.extra("plan").is_some(), "{members} {moves}");
        }
    }
}

#[test]
fn the_referee_is_alpha_beta_whatever_the_family() {
    for referee in [r#""referee": true"#, r#""referee": true, "talent": {"pack_level": 2}"#] {
        let mut p = Session::planner(referee);
        let mut a = Session::with("alphabeta", referee);
        p.send("setoption name Seed value 5");
        p.send("setoption name DrawScore value 50");
        for fen in [MIDDLEGAME, KIWIPETE, ENDGAME] {
            let mut outs = Vec::new();
            for s in [&mut p, &mut a] {
                s.send(&format!("position fen {fen}"));
                let go = s.go("nodes 20000");
                assert_eq!(go.extra("family").as_deref(), Some(s.engine.family_name()));
                assert_eq!(go.extra("plan"), None);
                assert_eq!(go.extra("style"), None);
                outs.push(without_family(&go.lines));
                outs.push(s.send("eval"));
                outs.push(s.send("eval trace"));
            }
            assert_eq!(outs[0..3], outs[3..6], "{referee} {fen}");
        }
    }
}

// ----- info lines, evaluation, personality, mental ----------------------------------------

#[test]
fn info_lines_follow_the_vocabulary() {
    for (members, keys) in [
        (STANDARD.to_string(), vec!["family", "stop", "style", "plan", "qnodes", "stylenodes"]),
        (pack(3), vec!["family", "stop", "style", "plan", "plancheck", "qnodes", "stylenodes"]),
    ] {
        let mut s = Session::planner(&members);
        s.send(&format!("position fen {MIDDLEGAME}"));
        let go = s.go("nodes 20000");
        let got: Vec<String> = go.extras().into_iter().map(|(k, _)| k).collect();
        assert_eq!(got, keys, "{members}");
        assert_eq!(report::check(&go.extras()), Ok(()));
        // plan=<name> plantarget=<target> planage=<n> planchange=<0|1> planfit=<0|1>
        let line = go.lines.iter().find(|l| l.starts_with("info string plan=")).unwrap();
        let toks: Vec<&str> = line.trim_start_matches("info string ").split(' ').collect();
        let names = [
            "none", "kingside_attack", "queenside_advance", "central_break", "weak_pawn", "open_file", "trade_down",
            "outpost", "consolidate",
        ];
        assert!(names.contains(&toks[0].strip_prefix("plan=").unwrap()), "{line}");
        let target = toks[1].strip_prefix("plantarget=").unwrap();
        let square = |s: &str| s.len() == 2 && ('a'..='h').contains(&s.as_bytes()[0].into()) && ('1'..='8').contains(&s.as_bytes()[1].into());
        assert!(
            target == "-"
                || target.strip_prefix("sq:").is_some_and(square)
                || target.strip_prefix("file:").is_some_and(|f| f.len() == 1 && ('a'..='h').contains(&f.as_bytes()[0].into()))
                || target == "wing:q"
                || target == "wing:k",
            "{line}"
        );
        assert!(toks[2].strip_prefix("planage=").unwrap().parse::<u32>().is_ok());
        assert!(["planchange=0", "planchange=1"].contains(&toks[3]) && ["planfit=0", "planfit=1"].contains(&toks[4]));
        assert_eq!(toks.len(), 5);
    }
    // With a tilt line.
    let mut s = Session::planner(r#""abilities": {"opening": 1, "mental": 3}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position fen {MIDDLEGAME}"));
    s.go("wtime 60000 btime 60000");
    let go = s.go("wtime 9000 btime 60000");
    let keys: Vec<String> = go.extras().into_iter().map(|(k, _)| k).collect();
    assert_eq!(keys, ["family", "tilt", "stop", "style", "plan", "qnodes", "stylenodes"]);
}

#[test]
fn the_plan_line_follows_the_game() {
    // One player per colour, like the league. White keeps `weak_pawn` on
    // d5 while the knights shuffle; the age counts its own moves.
    let mut s = Session::planner(r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#);
    let shuffle = ["f3g5", "f6g4", "g5f3", "g4f6"];
    let mut moves: Vec<&str> = Vec::new();
    for round in 0..6usize {
        let list = if moves.is_empty() { String::new() } else { format!(" moves {}", moves.join(" ")) };
        s.send(&format!("position fen {IQP}{list}"));
        let go = s.go("nodes 2000");
        assert_eq!(go.plan_field("plan"), "weak_pawn", "round {round}");
        assert_eq!(go.plan_field("plantarget"), "sq:d5");
        assert_eq!(go.plan_field("planage"), round.to_string());
        assert_eq!(go.plan_field("planchange"), if round == 0 { "1" } else { "0" });
        moves.extend_from_slice(&shuffle[(round % 2) * 2..(round % 2) * 2 + 2]);
    }
    // The pawn falls: a new plan at once.
    moves.extend_from_slice(&["c3d5", "f6d5"]);
    s.send(&format!("position fen {IQP} moves {}", moves.join(" ")));
    let go = s.go("nodes 2000");
    assert_ne!(go.plan_field("plan"), "weak_pawn");
    assert_eq!((go.plan_field("planage"), go.plan_field("planchange")), ("0".to_string(), "1".to_string()));
}

#[test]
fn eval_has_no_plan_term() {
    let mut p = Session::planner(STANDARD);
    let mut a = Session::with("alphabeta", STANDARD);
    for fen in [MIDDLEGAME, KIWIPETE, IQP] {
        p.send(&format!("position fen {fen}"));
        a.send(&format!("position fen {fen}"));
        assert_eq!(p.ask("eval"), a.ask("eval"));
        assert_eq!(p.send("eval trace"), a.send("eval trace"));
    }
}

#[test]
fn the_style_choice_stays_in_the_window() {
    let fens = [
        MIDDLEGAME,
        "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4",
        ITALIAN,
        "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",
        IQP,
    ];
    let mut picks = 0;
    let mut picked_fit = [0; 2];
    for members in [
        r#""abilities": {"opening": 1}, "personality": {"structure": 200, "trade": 200}, "talent": {"style_window_cp": 35}"#,
        r#""abilities": {"opening": 1}, "personality": {"aggression": -200, "materialism": 200}, "talent": {"style_window_cp": 20}"#,
        r#""abilities": {"opening": 1}, "personality": {"aggression": 200}, "talent": {"style_window_cp": 30, "pack_level": 1}"#,
    ] {
        let mut s = Session::planner(members);
        for fen in fens {
            for n in [3000u64, 8000, 20_000] {
                s.send("ucinewgame");
                s.send(&format!("position fen {fen}"));
                let go = s.go(&format!("nodes {n}"));
                let style = go.extra("style").unwrap();
                if style.starts_with("pick") && go.extra("plancheck").as_deref().is_none_or(|c| !c.starts_with("overruled")) {
                    picks += 1;
                    picked_fit[(go.plan_field("planfit") == "1") as usize] += 1;
                    let window: i32 = field(&style.replace('=', " "), "window").unwrap().parse().unwrap();
                    let bestcp: i32 = field(&style.replace('=', " "), "bestcp").unwrap().parse().unwrap();
                    let cp: i32 = go.score().strip_prefix("cp ").unwrap().parse().unwrap();
                    assert!(cp >= bestcp - window && cp <= bestcp, "{members} {fen}: {style} {cp}");
                }
            }
        }
    }
    println!("picks {picks}, played move fits the plan / not: {} / {}", picked_fit[1], picked_fit[0]);
    assert!(picks > 0);
    // A neutral player always plays its best move.
    let mut s = Session::planner(STANDARD);
    for fen in fens {
        s.send(&format!("position fen {fen}"));
        assert!(!s.go("nodes 8000").extra("style").unwrap().starts_with("pick"));
    }
}

/// The target of a plan line, as `eval::plan` has it.
fn parse_target(text: &str) -> PlanTarget {
    if let Some(sq) = text.strip_prefix("sq:") {
        PlanTarget::Square(parse_square(sq).unwrap())
    } else if let Some(f) = text.strip_prefix("file:") {
        PlanTarget::File(f.as_bytes()[0] - b'a')
    } else if text == "wing:q" {
        PlanTarget::QueenWing
    } else {
        PlanTarget::None
    }
}

#[test]
fn picked_moves_stay_in_the_window_of_the_bonus_scale() {
    // 200 personality picks from self-play: the played move's reported
    // score (root bonus included) is within [bestcp - window, bestcp],
    // also when only one of the best move and the played move fits the
    // plan (so only one of them carries the bonus).
    let members = r#""abilities": {"opening": 1}, "personality": {"aggression": 200, "trade": 200, "structure": -200}, "talent": {"style_window_cp": 35}"#;
    let mut s = Session::planner(members);
    let starts = [cec_engine::START_FEN, ITALIAN, MIDDLEGAME, KIWIPETE, IQP, "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4"];
    let (mut picks, mut one_sided, mut seen) = (0, 0, 0);
    'games: for round in 0..80 {
        let start = starts[round % starts.len()];
        s.send("ucinewgame");
        s.send(&format!("setoption name Seed value {round}"));
        let mut moves: Vec<String> = Vec::new();
        for _ in 0..70 {
            let list = if moves.is_empty() { String::new() } else { format!(" moves {}", moves.join(" ")) };
            s.send(&format!("position fen {start}{list}"));
            if s.ask("status") != "status ongoing" {
                break;
            }
            let go = s.go("nodes 3000");
            seen += 1;
            let style = go.extra("style").unwrap();
            if style.starts_with("pick") {
                let window: i32 = field(&style.replace('=', " "), "window").unwrap().parse().unwrap();
                let bestcp: i32 = field(&style.replace('=', " "), "bestcp").unwrap().parse().unwrap();
                let best = field(&style.replace('=', " "), "best").unwrap().to_string();
                let cp: i32 = go.score().strip_prefix("cp ").unwrap().parse().unwrap();
                assert!(cp >= bestcp - window && cp <= bestcp, "{start}{list}: {style} {cp}");
                picks += 1;
                if let Some(plan) = PlanId::from_name(&go.plan_field("plan")) {
                    let target = parse_target(&go.plan_field("plantarget"));
                    let mut pos = Position::from_fen(start).unwrap();
                    for m in &moves {
                        let mv = pos.parse_uci_move(m).unwrap();
                        pos.make_move(mv);
                    }
                    let fit_best = fits(plan, target, &pos, pos.parse_uci_move(&best).unwrap());
                    let fit_played = fits(plan, target, &pos, pos.parse_uci_move(&go.best).unwrap());
                    assert_eq!(fit_played, go.plan_field("planfit") == "1");
                    one_sided += (fit_best != fit_played) as usize;
                }
                if picks >= 200 {
                    break 'games;
                }
            }
            moves.push(go.best.clone());
        }
    }
    println!("{picks} picks in {seen} moves, {one_sided} with only one side fitting the plan");
    assert!(picks >= 200, "{picks} picks in {seen} moves");
    assert!(one_sided >= 5, "{one_sided}");
}

#[test]
fn a_bad_score_shakes_a_player_without_mental_strength() {
    let lost = "6k1/5ppp/8/8/8/8/q4PPP/6K1 w - - 0 1";
    let mut s = Session::planner(r#""abilities": {"opening": 1, "mental": 4, "focus": 20}"#);
    s.send(&format!("position fen {lost}"));
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    assert_eq!(s.go("nodes 3000").extra("tilt").as_deref(), Some("score"));
    s.send("ucinewgame");
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    let mut calm = Session::planner(r#""abilities": {"opening": 1, "mental": 20, "focus": 20}"#);
    calm.send(&format!("position fen {lost}"));
    calm.go("nodes 3000");
    assert!(calm.go("nodes 3000").extra("tilt").is_none());
    let mut b = Session::planner(r#""abilities": {"opening": 1, "mental": 4}"#);
    b.send("setoption name NodeClock value true");
    b.send(&format!("position fen {MIDDLEGAME}"));
    assert!(b.go("wtime 60000 btime 60000 winc 100 binc 100").extra("tilt").is_none());
    assert_eq!(b.go("wtime 11999 btime 60000 winc 100 binc 100").extra("tilt").as_deref(), Some("budget"));
}

// ----- abilities, talent, pack -----------------------------------------------------------

/// Bestmoves and final lines of a profile over a few positions.
fn fingerprint(members: &str, nodes: u64) -> Vec<String> {
    let mut s = Session::planner(members);
    let mut out = Vec::new();
    for fen in [MIDDLEGAME, KIWIPETE, ENDGAME, ITALIAN, IQP] {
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
    // Opening knowledge sets the number of book moves; mental the tilt
    // (tested above); calc and diligence are not engine levers.
    let mut s = Session::planner(r#""abilities": {"opening": 20}"#);
    s.send("position startpos moves e2e4 e7e5");
    assert!(s.go("nodes 3000").extra("book").is_some());
    s.profile_of("planner", r#""abilities": {"opening": 1}"#);
    assert!(s.go("nodes 3000").extra("book").is_none());
}

#[test]
fn focus_moves_the_plan_choice() {
    // With noise in the plan choice, some seed picks another plan in one of
    // these positions; without noise the plan never depends on the seed.
    let plans = |members: &str, seed: u64| -> Vec<String> {
        let mut s = Session::planner(members);
        s.send(&format!("setoption name Seed value {seed}"));
        let mut out = Vec::new();
        for fen in [MIDDLEGAME, KIWIPETE, ITALIAN, IQP, "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9"] {
            s.send("ucinewgame");
            s.send(&format!("position fen {fen}"));
            out.push(s.go("nodes 500").plan_field("plan"));
        }
        out
    };
    let calm = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#;
    let base = plans(calm, 1);
    assert!((2..6).all(|seed| plans(calm, seed) == base));
    let noisy = r#""abilities": {"opening": 1, "focus": 1}"#;
    assert!((1..12).any(|seed| plans(noisy, seed) != base), "focus 1 never changes the plan");
}

#[test]
fn every_personality_axis_changes_the_play() {
    let base = fingerprint(STANDARD, 6000);
    for axis in ["aggression", "materialism", "structure", "trade"] {
        for v in [-200, 200] {
            let members = format!(
                r#""abilities": {{"opening": 1}}, "personality": {{"{axis}": {v}}}, "talent": {{"style_window_cp": 50}}"#
            );
            assert_ne!(fingerprint(&members, 6000), base, "{axis} {v} changes nothing");
        }
    }
    let mut s = Session::planner(r#""abilities": {"opening": 1}, "personality": {"budget_habit": 200}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(s.go("wtime 300000 btime 300000").nodes(), move_allowance(300_000, 0, 200));
    assert_ne!(move_allowance(300_000, 0, 200), move_allowance(300_000, 0, 0));
}

#[test]
fn an_awakened_talent_plays_like_all_twenty_except_its_flaw() {
    let all20 = r#""abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 20, "endgame": 20, "positional": 20, "memory": 20, "diligence": 20}"#;
    let moves = " moves e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7 h2h3 h7h6";
    let run = |members: &str| {
        let mut s = Session::planner(members);
        s.send("setoption name Seed value 3");
        s.send(&format!("position startpos{moves}"));
        s.go("nodes 8000").stable()
    };
    assert_eq!(run(r#""talent": {"stage": 1}"#), run(&format!(r#"{all20}, "talent": {{"style_window_cp": 25}}"#)));
    assert_eq!(run(r#""talent": {"stage": 2, "style_window_cp": 20}"#), run(all20));
    let flawed = r#""talent": {"stage": 2, "style_window_cp": 20, "flaw": "endgame"}"#;
    let all20_endgame3 = all20.replace(r#""endgame": 20"#, r#""endgame": 3"#);
    assert_eq!(run(flawed), run(&all20_endgame3));
    assert_eq!(run(r#""abilities": {"opening": 1}, "talent": {"stage": 0, "pack_level": 0}"#), run(STANDARD));
    assert_eq!(run(r#""abilities": {"opening": 1}, "talent": {"stage": 0, "flaw": "endgame"}"#), run(STANDARD));
    // A talent with pack levels: stage 3 with pack 3 is all 20 with pack 3.
    assert_eq!(
        run(r#""talent": {"stage": 3, "pack_level": 3, "style_window_cp": 20}"#),
        run(&format!(r#"{all20}, "talent": {{"pack_level": 3}}"#))
    );
    // The budget binge flaw spends a fifteenth of the remaining budget.
    let mut s = Session::planner(r#""talent": {"stage": 1, "flaw": "budget_binge"}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position startpos{moves}"));
    assert_eq!(s.go("wtime 300000 btime 300000").nodes(), 20_000);
    // Glass mental: shaken (at -60 cp), while an awakened talent without
    // the flaw never is. Sixteen plies of history: beyond every book.
    let lost = "6k1/5ppp/8/8/8/8/1q3PPP/6K1 w - - 0 1 moves g1f1 b2f6 f1e2 f6f4 e2d1 f4g3 d1e2 g3h4 e2e3 h4d8 e3f3 d8b6 f3f4 b6c6 f4g5 c6c4";
    for (flaw, tilt) in [(r#", "flaw": "glass_mental""#, Some("score")), ("", None)] {
        let mut g = Session::planner(&format!(r#""talent": {{"stage": 1{flaw}}}"#));
        g.send(&format!("position fen {lost}"));
        assert!(g.go("nodes 3000").extra("book").is_none());
        assert_eq!(g.go("nodes 3000").extra("tilt").as_deref(), tilt, "{flaw}");
    }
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
    // Pack 2 and 3 read the opponent's plan; pack 1 does not.
    let mut s = Session::planner(&pack(1));
    s.send(&format!("position fen {IQP}"));
    assert_eq!(s.go("nodes 3000").extra("plancheck").map(|c| c.ends_with("oppplan=-")), Some(true));
    for level in [2u8, 3] {
        let mut s = Session::planner(&pack(level));
        s.send(&format!("position fen {IQP}"));
        let check = s.go("nodes 3000").extra("plancheck").unwrap();
        assert!(!check.ends_with("oppplan=-"), "pack {level}: {check}");
    }
}

#[test]
fn the_check_overrules_a_wrong_plan_move() {
    // The chosen move of the plan search loses to the check here; the
    // final line is the check's and the style line stays as it was.
    // 10,000 nodes: the check gets 1/8 of them (1,250), as it got 1/4 of
    // 5,000 before the check share became 125 permille (decision 11,
    // 2026-12-01).
    let fen = "r2qkb1r/ppp1pppp/2n2n2/3p1b2/3P4/2N1PN2/PPP2PPP/R1BQKB1R w KQkq - 1 5";
    let members = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}, "talent": {"pack_level": 1}"#;
    let mut s = Session::planner(members);
    s.send(&format!("position fen {fen}"));
    let go = s.go("nodes 10000");
    assert_eq!(go.extra("plancheck").as_deref(), Some("overruled oppplan=-"));
    assert_eq!(go.nodes(), 10000);
    assert_eq!(go.pv().first(), Some(&go.best));
    assert!(go.extra("style").is_some());
    // The next move does not choose the banned plan.
    let plan = go.plan_field("plan");
    s.send(&format!("position fen {fen} moves {} a7a6", go.best));
    let next = s.go("nodes 10000");
    assert_ne!(next.plan_field("plan"), plan);
}

// ----- searchmoves, stop, wall clock -----------------------------------------------------

#[test]
fn searchmoves_restricts_the_root() {
    for level in [0u8, 1] {
        let mut s = Session::planner(&pack(level));
        s.send(&format!("position fen {MIDDLEGAME}"));
        let go = s.go("nodes 5000 searchmoves a2a3 h2h3");
        assert!(["a2a3", "h2h3"].contains(&go.best.as_str()), "pack {level}: {}", go.best);
        assert_eq!(go.nodes(), 5000);
        let go = s.go("nodes 3000 searchmoves a2a3");
        assert_eq!(go.best, "a2a3");
        assert_eq!(go.extra("style").as_deref(), Some("off reason=forced"));
    }
}

#[test]
fn stop_depth_and_wall_clock_searches_work() {
    let mut s = Session::planner(&pack(1));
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
    s.send("ucinewgame");
    assert_eq!(s.go("depth 4").stable(), go.stable());
}

#[test]
fn a_large_search_with_one_mib_of_hash_ends() {
    let mut s = Session::planner(r#""abilities": {"opening": 1, "memory": 20}, "talent": {"pack_level": 1}"#);
    s.send("setoption name Hash value 1");
    s.send("setoption name BaseBudget value 1000000");
    s.send(&format!("position fen {MIDDLEGAME}"));
    let go = s.go("nodes 300000");
    assert_eq!(go.nodes(), 300_000);
    assert!(s.legal().contains(&go.best));
}
