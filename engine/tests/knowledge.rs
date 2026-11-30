//! Tests of the "knowledge" family (heavy evaluation, shallow search)
//! through the UCI layer and the real executable: node caps, determinism,
//! legality, mates, book moves, the referee, info lines, the evaluation,
//! abilities, personality, talent and the family pack (docs/m3-families.md
//! 6.9).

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

    fn knowledge(members: &str) -> Session {
        Session::with("knowledge", members)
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

    fn evalnodes(&self) -> u64 {
        self.extra("evalnodes").expect("evalnodes line").parse().unwrap()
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
    let mut s = Session::knowledge(STANDARD);
    let go = s.go("nodes 500");
    assert_eq!(go.extra("family").as_deref(), Some("knowledge"));
    let err = s.ask(r#"setoption name Profile value {"family": "nobody"}"#);
    assert!(err.contains("available: baseline, alphabeta, human, knowledge"), "{err}");
    assert_eq!(s.engine.family_name(), "knowledge");
}

// ----- node budgets ------------------------------------------------------------------

#[test]
fn go_nodes_is_an_exact_hard_cap() {
    let profiles = [STANDARD.to_string(), ALL_20.to_string(), ALL_1.to_string(), pack(1), pack(2), pack(3)];
    for members in &profiles {
        let mut s = Session::knowledge(members);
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
                assert!(go.evalnodes() <= n);
            }
        }
    }
}

#[test]
fn node_caps_hold_for_random_profiles() {
    let mut rng = SplitMix64::new(20_261_129);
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
        s.profile_of("knowledge", &members);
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
            let mut s = Session::knowledge(&format!(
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
    let mut s = Session::knowledge(STANDARD);
    s.send("setoption name NodeClock value true");
    s.send("position fen r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4");
    let go = s.go("wtime 600000 btime 600000 winc 0 binc 0");
    assert!(go.nodes() <= move_allowance(600_000, 0, 0) / 4, "{}", go.nodes());
    assert_eq!(go.best, "e8f7");
}

#[test]
fn small_trees_and_positions_without_moves() {
    let mut s = Session::knowledge(&pack(2));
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
    s.profile_of("knowledge", r#""abilities": {"opening": 1}, "personality": {"contempt": 200}"#);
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
    let mut a = Session::knowledge(noisy);
    let mut b = Session::knowledge(noisy);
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
    c.profile_of("knowledge", noisy);
    c.send("setoption name Hash value 16");
    assert_eq!(self_play(&mut c, MIDDLEGAME, 24, 2500), ga);
}

#[test]
fn full_focus_and_mental_do_not_depend_on_the_seed() {
    let calm = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#;
    let mut a = Session::knowledge(calm);
    let mut b = Session::knowledge(calm);
    a.send("setoption name Seed value 1");
    b.send("setoption name Seed value 999");
    assert_eq!(self_play(&mut a, KIWIPETE, 10, 3000), self_play(&mut b, KIWIPETE, 10, 3000));
}

#[test]
fn tables_and_the_cache_are_cleared_by_ucinewgame() {
    let mut s = Session::knowledge(&pack(1));
    s.send(&format!("position fen {MIDDLEGAME}"));
    let first = s.go("nodes 8000").stable();
    s.send(&format!("position fen {KIWIPETE}"));
    s.go("nodes 8000");
    s.send("ucinewgame");
    s.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(s.go("nodes 8000").stable(), first);
    // The size of the evaluation cache (Hash) does not change the play of
    // a small base budget, whose transposition table is far below Hash.
    let game = |hash: u32| {
        let mut s = Session::knowledge(STANDARD);
        s.send("setoption name BaseBudget value 2000");
        s.send(&format!("setoption name Hash value {hash}"));
        self_play(&mut s, ITALIAN, 16, 3000)
    };
    assert_eq!(game(1), game(16));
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
        "setoption name Profile value {\"family\": \"knowledge\", \"abilities\": {\"focus\": 5, \"mental\": 5}, \"talent\": {\"pack_level\": 1}}\n",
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
    script.push_str("setoption name Profile value {\"family\": \"knowledge\", \"abilities\": {\"opening\": 1}, \"talent\": {\"pack_level\": 3}}\n");
    script.push_str(&format!("position fen {MIDDLEGAME}\ngo nodes 30000\neval\n"));
    script.push_str("isready\nquit\n");
    let a = strip_volatile(&run_script(&script));
    let b = strip_volatile(&run_script(&script));
    assert_eq!(a, b);
    assert_eq!(a.iter().filter(|l| l.starts_with("bestmove")).count(), 11);
    assert!(a.iter().any(|l| l.contains("book=1")));
    assert!(a.iter().any(|l| l.contains("evalnodes=")));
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
        let mut s = Session::knowledge(&members);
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

// ----- mates and draws -------------------------------------------------------------------

#[test]
fn short_mates_are_found_and_reported() {
    for members in [STANDARD.to_string(), ALL_1.to_string(), pack(1), pack(3)] {
        let mut s = Session::knowledge(&members);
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
    for (members, need) in [(STANDARD.to_string(), 8), (r#""abilities": {"opening": 1, "vision": 20}, "talent": {"pack_level": 3}"#.to_string(), 9)] {
        let mut s = Session::knowledge(&members);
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
    let mut s = Session::knowledge(ALL_20);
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

// ----- book moves and the referee ------------------------------------------------------

#[test]
fn book_moves_are_free_and_family_independent() {
    for members in [
        r#""abilities": {"opening": 20}"#.to_string(),
        r#""abilities": {"opening": 15}, "personality": {"aggression": 150}, "talent": {"style_window_cp": 40}"#.to_string(),
        r#""talent": {"stage": 3, "pack_level": 3}"#.to_string(),
    ] {
        let mut k = Session::knowledge(&members);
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
                assert_eq!(go.extra("evalnodes"), None);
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
        let mut k = Session::knowledge(referee);
        let mut a = Session::with("alphabeta", referee);
        k.send("setoption name Seed value 5");
        k.send("setoption name DrawScore value 50");
        for fen in [MIDDLEGAME, KIWIPETE, ENDGAME] {
            let mut outs = Vec::new();
            for s in [&mut k, &mut a] {
                s.send(&format!("position fen {fen}"));
                let go = s.go("nodes 20000");
                assert_eq!(go.extra("family").as_deref(), Some(s.engine.family_name()));
                assert_eq!(go.extra("evalnodes"), None);
                assert_eq!(go.extra("style"), None);
                outs.push(without_family(&go.lines));
                // The referee's evaluation is the alpha-beta one, too.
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
    for members in [STANDARD.to_string(), pack(3)] {
        let mut s = Session::knowledge(&members);
        s.send(&format!("position fen {MIDDLEGAME}"));
        let go = s.go("nodes 20000");
        let keys: Vec<String> = go.extras().into_iter().map(|(k, _)| k).collect();
        assert_eq!(keys, ["family", "stop", "style", "evalnodes", "qnodes", "stylenodes"], "{members}");
        assert_eq!(report::check(&go.extras()), Ok(()));
        let evalnodes = go.evalnodes();
        assert!(evalnodes > 0 && evalnodes < go.nodes(), "{evalnodes}");
    }
    // With a tilt line.
    let mut s = Session::knowledge(r#""abilities": {"opening": 1, "mental": 3}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position fen {MIDDLEGAME}"));
    s.go("wtime 60000 btime 60000");
    let go = s.go("wtime 9000 btime 60000");
    let keys: Vec<String> = go.extras().into_iter().map(|(k, _)| k).collect();
    assert_eq!(keys, ["family", "tilt", "stop", "style", "evalnodes", "qnodes", "stylenodes"]);
}

#[test]
fn eval_shows_the_heavy_evaluation() {
    let mut k = Session::knowledge(STANDARD);
    let mut a = Session::with("alphabeta", STANDARD);
    for fen in [MIDDLEGAME, KIWIPETE, ITALIAN] {
        k.send(&format!("position fen {fen}"));
        a.send(&format!("position fen {fen}"));
        let trace = k.send("eval trace");
        let value = k.ask("eval");
        assert_eq!(trace.last(), Some(&value));
        // (The Italian position is symmetric: both evaluations are the
        // tempo.)
        if fen != ITALIAN {
            assert_ne!(value, a.ask("eval"), "{fen}");
        }
        // Positional sense 10: seven heavy terms, each with both colours.
        let heavy: Vec<&String> = trace.iter().filter(|l| l.starts_with("trace heavy ")).collect();
        assert_eq!(heavy.len(), 7, "{trace:?}");
        assert!(heavy.iter().all(|l| l.contains(" white ") && l.contains(" black ")));
        assert!(trace.iter().any(|l| l.starts_with("trace group threats ")));
    }
    k.profile_of("knowledge", r#""abilities": {"opening": 1, "positional": 20}"#);
    let trace = k.send("eval trace");
    assert_eq!(trace.iter().filter(|l| l.starts_with("trace heavy ")).count(), 12);
    k.profile_of("knowledge", r#""abilities": {"opening": 1, "positional": 1}"#);
    let trace = k.send("eval trace");
    assert_eq!(trace.iter().filter(|l| l.starts_with("trace heavy ")).count(), 2);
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
        let mut s = Session::knowledge(members);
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
                }
            }
        }
    }
    assert!(picks > 0);
    // A neutral player always plays its best move.
    let mut s = Session::knowledge(STANDARD);
    for fen in fens {
        s.send(&format!("position fen {fen}"));
        assert!(!s.go("nodes 8000").extra("style").unwrap().starts_with("pick"));
    }
}

#[test]
fn a_bad_score_shakes_a_player_without_mental_strength() {
    let lost = "6k1/5ppp/8/8/8/8/q4PPP/6K1 w - - 0 1";
    let mut s = Session::knowledge(r#""abilities": {"opening": 1, "mental": 4, "focus": 20}"#);
    s.send(&format!("position fen {lost}"));
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    assert_eq!(s.go("nodes 3000").extra("tilt").as_deref(), Some("score"));
    s.send("ucinewgame");
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    let mut calm = Session::knowledge(r#""abilities": {"opening": 1, "mental": 20, "focus": 20}"#);
    calm.send(&format!("position fen {lost}"));
    calm.go("nodes 3000");
    assert!(calm.go("nodes 3000").extra("tilt").is_none());
    // A low budget too.
    let mut b = Session::knowledge(r#""abilities": {"opening": 1, "mental": 4}"#);
    b.send("setoption name NodeClock value true");
    b.send(&format!("position fen {MIDDLEGAME}"));
    assert!(b.go("wtime 60000 btime 60000 winc 100 binc 100").extra("tilt").is_none());
    assert_eq!(b.go("wtime 11999 btime 60000 winc 100 binc 100").extra("tilt").as_deref(), Some("budget"));
}

// ----- abilities, talent, pack -----------------------------------------------------------

/// Bestmoves and final lines of a profile over a few positions.
fn fingerprint(members: &str, nodes: u64) -> Vec<String> {
    let mut s = Session::knowledge(members);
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
    // Positional sense also sets the number of heavy terms (seen in the
    // ordering work: more terms, other keys).
    let mut s = Session::knowledge(r#""abilities": {"opening": 1, "positional": 1}"#);
    s.send(&format!("position fen {MIDDLEGAME}"));
    let low = s.go("nodes 20000").stable();
    s.profile_of("knowledge", r#""abilities": {"opening": 1, "positional": 20}"#);
    assert_ne!(s.go("nodes 20000").stable(), low);
    // Opening knowledge sets the number of book moves; mental the tilt
    // (tested above); calc and diligence are not engine levers.
    let mut s = Session::knowledge(r#""abilities": {"opening": 20}"#);
    s.send("position startpos moves e2e4 e7e5");
    assert!(s.go("nodes 3000").extra("book").is_some());
    s.profile_of("knowledge", r#""abilities": {"opening": 1}"#);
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
    let mut s = Session::knowledge(r#""abilities": {"opening": 1}, "personality": {"budget_habit": 200}"#);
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
        let mut s = Session::knowledge(members);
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
    // The budget binge flaw spends a fifteenth of the remaining budget.
    let mut s = Session::knowledge(r#""talent": {"stage": 1, "flaw": "budget_binge"}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position startpos{moves}"));
    assert_eq!(s.go("wtime 300000 btime 300000").nodes(), 20_000);
    // Glass mental (shaken at -60 cp) is a unit test of the family module.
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
fn pack_one_reads_quiet_checks_to_the_end() {
    // A mate in three of the tactical suite whose last move is a quiet
    // check beyond the horizon of a two-ply search: the quiescence search
    // of the pack sees it, the plain one does not. (Since the evaluation
    // ordering reaches the positions of depth 1, reports/m3-decisions.md
    // decision 6, a deeper search can lose it again: the vision limit of a
    // depth-1 position cuts the quiet check. "mate3 10",
    // 8/5kp1/8/4n2p/7P/3B1p2/2P3r1/5N1K b, is lost that way at every
    // depth; the plain alpha-beta ordering kept it.)
    for (fen, key, go) in [
        ("r1qk2N1/2p3Qp/1pnp4/5b2/1p1P4/4PP2/P6P/R4RK1 w - - 0 29", "g8f6", "depth 2"),
        ("r1qk2N1/2p3Qp/1pnp4/5b2/1p1P4/4PP2/P6P/R4RK1 w - - 0 29", "g8f6", "nodes 1500"),
    ] {
        let play = |level: u8| {
            let mut s = Session::knowledge(&format!(
                r#""abilities": {{"opening": 1, "focus": 20, "mental": 20}}, "talent": {{"pack_level": {level}}}"#
            ));
            s.send(&format!("position fen {fen}"));
            s.go(go)
        };
        let plain = play(0);
        let packed = play(1);
        assert_eq!((packed.best.as_str(), packed.score().as_str()), (key, "mate 3"), "{fen}");
        assert!(!plain.score().starts_with("mate"), "{fen}: {}", plain.score());
        assert_ne!(plain.best, key, "{fen}");
    }
}

#[test]
fn more_budget_reads_deeper() {
    let mut s = Session::knowledge(STANDARD);
    let mut small = 0;
    let mut large = 0;
    for fen in [MIDDLEGAME, KIWIPETE, ITALIAN, ENDGAME] {
        s.send("ucinewgame");
        s.send(&format!("position fen {fen}"));
        small += s.go("nodes 20000").depth();
        s.send("ucinewgame");
        large += s.go("nodes 80000").depth();
    }
    assert!(large >= small + 4, "{small} -> {large}");
}

// ----- searchmoves, stop, wall clock -----------------------------------------------------

#[test]
fn searchmoves_restricts_the_root() {
    let mut s = Session::knowledge(&pack(1));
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
    let mut s = Session::knowledge(&pack(1));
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
    // Depth 1 orders the root moves only, depth 2 the positions of depth
    // 1 as well.
    s.send("ucinewgame");
    s.send(&format!("position fen {KIWIPETE}"));
    let legal = s.legal().len() as u64;
    assert_eq!(s.go("depth 1").evalnodes(), legal);
    s.send("ucinewgame");
    assert!(s.go("depth 2").evalnodes() > legal);
}
