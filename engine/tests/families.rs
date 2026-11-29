//! The common bundle of every league family (docs/m3-families.md 11.1):
//! the same checks for "alphabeta", "human", "knowledge", "mcts" and
//! "planner" through the UCI layer. Each family's own test file goes
//! deeper; this file makes sure no family misses a rule the others keep.

use std::sync::Arc;

use cec_engine::family::common::report;
use cec_engine::rng::SplitMix64;
use cec_engine::uci::{CaptureBuffer, Engine, Flow, Shared};

const FAMILIES: [&str; 5] = ["alphabeta", "human", "knowledge", "mcts", "planner"];
const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";
const ENDGAME: &str = "8/5pk1/6p1/1p5p/1P3P1P/5KP1/8/8 w - - 0 40";
const STANDARD: &str = r#""abilities": {"opening": 1}"#;
const CALM: &str = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#;

struct Session {
    engine: Engine,
    out: CaptureBuffer,
    shared: Arc<Shared>,
    seq: u64,
}

impl Session {
    fn new() -> Session {
        let out = CaptureBuffer::new();
        let shared = Arc::new(Shared::new());
        let engine = Engine::new(Box::new(out.clone()), Arc::clone(&shared));
        Session { engine, out, shared, seq: 0 }
    }

    fn with(family: &str, members: &str) -> Session {
        let mut s = Session::new();
        let sep = if members.trim().is_empty() { "" } else { ", " };
        let out = s.send(&format!("setoption name Profile value {{\"family\": \"{family}\"{sep}{members}}}"));
        assert!(out.is_empty(), "{family}: profile not accepted cleanly: {out:?}");
        assert_eq!(s.engine.family_name(), family);
        s
    }

    fn send(&mut self, line: &str) -> Vec<String> {
        self.seq += 1;
        if matches!(cec_engine::uci::command_word(line), Some("go") | Some("perft")) {
            self.shared.note_job(self.seq);
        }
        let flow = self.engine.handle_line(self.seq, line);
        assert_eq!(flow, Flow::Continue, "unexpected quit for {line:?}");
        self.out.take().lines().map(str::to_string).collect()
    }

    fn go(&mut self, args: &str) -> Go {
        Go::parse(self.send(&format!("go {args}")))
    }

    fn legal(&mut self) -> Vec<String> {
        let out = self.send("legal");
        out[0].split(' ').skip(1).map(str::to_string).collect()
    }
}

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

    fn field(&self, key: &str) -> Option<&str> {
        let mut it = self.info.split_whitespace();
        while let Some(tok) = it.next() {
            if tok == key {
                return it.next();
            }
        }
        None
    }

    fn nodes(&self) -> u64 {
        self.field("nodes").and_then(|v| v.parse().ok()).expect("nodes")
    }

    fn score(&self) -> String {
        let toks: Vec<&str> = self.info.split_whitespace().collect();
        let i = toks.iter().position(|&t| t == "score").expect("score");
        format!("{} {}", toks[i + 1], toks[i + 2])
    }

    fn pv(&self) -> Vec<String> {
        let toks: Vec<&str> = self.info.split_whitespace().collect();
        match toks.iter().position(|&t| t == "pv") {
            Some(i) => toks[i + 1..].iter().map(|s| s.to_string()).collect(),
            None => Vec::new(),
        }
    }

    fn extras(&self) -> Vec<(String, String)> {
        self.lines
            .iter()
            .filter_map(|l| l.strip_prefix("info string "))
            .filter_map(|l| l.split_once('=').map(|(k, v)| (k.to_string(), v.to_string())))
            .collect()
    }

    /// The output without the volatile `time`/`nps` values.
    fn stable(&self) -> Vec<String> {
        self.lines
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

    /// The stable output without the family's own lines (to compare
    /// families on a book move or the referee).
    fn shared_lines(&self) -> Vec<String> {
        self.stable()
            .into_iter()
            .filter(|l| !l.starts_with("info string family=") && !l.starts_with("info string plan="))
            .collect()
    }
}

/// A random profile of `family` (abilities, personality, pack 0..3).
fn random_members(rng: &mut SplitMix64) -> String {
    let ab = ["calc", "vision", "focus", "mental", "endgame", "positional", "memory"];
    let abilities: Vec<String> = ab.iter().map(|a| format!("\"{a}\": {}", 1 + rng.next_u64() % 20)).collect();
    let pack = rng.next_u64() % 4;
    let aggression = (rng.next_u64() % 401) as i64 - 200;
    format!(
        r#""abilities": {{"opening": 1, {}}}, "personality": {{"aggression": {aggression}}}, "talent": {{"stage": 0, "pack_level": {pack}}}"#,
        abilities.join(", ")
    )
}

/// 1, 11: `go nodes N` is an exact cap, the move and the line are legal,
/// the info strings keep the vocabulary; every pack level.
#[test]
fn every_family_keeps_the_node_cap_and_the_move_contract() {
    let mut rng = SplitMix64::new(20_261_129);
    for family in FAMILIES {
        for round in 0..3 {
            let members = if round == 0 { STANDARD.to_string() } else { random_members(&mut rng) };
            let mut s = Session::with(family, &members);
            for fen in [MIDDLEGAME, KIWIPETE, ENDGAME] {
                for n in [0u64, 1, 2, 50, 5000] {
                    s.send("ucinewgame");
                    s.send(&format!("position fen {fen}"));
                    let legal = s.legal();
                    let go = s.go(&format!("nodes {n}"));
                    assert!(go.nodes() <= n, "{family} {members} {fen} nodes {n}: {}", go.nodes());
                    if n >= 5000 {
                        assert_eq!(go.nodes(), n, "{family} {members} {fen}: the allowance is used in full");
                    }
                    assert!(legal.contains(&go.best), "{family} {fen} nodes {n}: {}", go.best);
                    let pv = go.pv();
                    assert_eq!(pv.first(), Some(&go.best), "{family} {fen} nodes {n}: {pv:?}");
                    assert_eq!(report::check(&go.extras()), Ok(()), "{family} {fen} nodes {n}");
                }
            }
        }
    }
}

/// 3, 4: the same input gives the same output (fresh sessions, after
/// ucinewgame); full focus and mental do not depend on the seed, noise
/// does.
#[test]
fn every_family_is_deterministic_and_seeded() {
    for family in FAMILIES {
        let run = |members: &str, seed: u64| {
            let mut s = Session::with(family, members);
            s.send(&format!("setoption name Seed value {seed}"));
            let mut out = Vec::new();
            for fen in [MIDDLEGAME, KIWIPETE] {
                s.send(&format!("position fen {fen}"));
                out.extend(s.go("nodes 3000").stable());
            }
            s.send("ucinewgame");
            s.send(&format!("position fen {MIDDLEGAME}"));
            out.extend(s.go("nodes 3000").stable());
            out
        };
        assert_eq!(run(CALM, 1), run(CALM, 1), "{family}");
        assert_eq!(run(CALM, 1), run(CALM, 999), "{family}: no noise, no seed effect");
        let noisy = r#""abilities": {"opening": 1, "focus": 1, "mental": 1}"#;
        assert_eq!(run(noisy, 5), run(noisy, 5), "{family}");
        assert_ne!(run(noisy, 5), run(noisy, 6), "{family}: noise follows the seed");
    }
}

/// 5: a book move is the same for every family (but the family and plan
/// lines), costs no node and carries the book line.
#[test]
fn book_moves_do_not_depend_on_the_family() {
    for members in [r#""abilities": {"opening": 20}"#, r#""talent": {"stage": 3, "pack_level": 3}"#] {
        let mut outs: Vec<Vec<String>> = Vec::new();
        for family in FAMILIES {
            let mut s = Session::with(family, members);
            s.send("setoption name BaseBudget value 1000");
            s.send("position startpos moves e2e4 e7e5");
            let go = s.go("nodes 5000");
            assert_eq!(go.nodes(), 0, "{family}");
            let n = go.lines.len();
            assert!(go.lines[n - 3].starts_with("info string book=1 realnodes="), "{family}: {:?}", go.lines);
            outs.push(go.shared_lines());
        }
        for (i, family) in FAMILIES.iter().enumerate() {
            assert_eq!(outs[i], outs[0], "{family} {members}");
        }
    }
}

/// 6: a referee profile answers like the alpha-beta referee whatever its
/// family, its seed and its draw value.
#[test]
fn the_referee_is_the_same_for_every_family() {
    for referee in [r#""referee": true"#, r#""referee": true, "talent": {"pack_level": 3}"#] {
        let mut reference = Vec::new();
        for (i, family) in FAMILIES.iter().enumerate() {
            let mut s = Session::with(family, referee);
            s.send(&format!("setoption name Seed value {}", 3 + i));
            s.send(&format!("setoption name DrawScore value {}", 25 * i));
            let mut out = Vec::new();
            for fen in [MIDDLEGAME, ENDGAME] {
                s.send(&format!("position fen {fen}"));
                out.extend(s.go("nodes 4000").shared_lines());
            }
            if i == 0 {
                reference = out;
            } else {
                assert_eq!(out, reference, "{family} {referee}");
            }
        }
    }
}

/// 7, 13: no legal move (mate, stalemate), a mate in one found and
/// reported, draws by repetition and the fifty-move rule known.
#[test]
fn every_family_knows_mates_and_draws() {
    for family in FAMILIES {
        let mut s = Session::with(family, CALM);
        s.send("position fen 7k/6Q1/6K1/8/8/8/8/8 b - - 0 1");
        let out = s.send("go nodes 1000");
        assert_eq!(out.last().map(String::as_str), Some("bestmove 0000"), "{family}: {out:?}");
        assert!(out.iter().any(|l| l.contains("score mate 0")), "{family}: {out:?}");
        s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
        let out = s.send("go nodes 1000");
        assert!(out.iter().any(|l| l.contains("score cp 0")), "{family} stalemate: {out:?}");
        // Mate in one.
        s.send("ucinewgame");
        s.send("position fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1");
        let go = s.go("nodes 20000");
        assert_eq!((go.best.as_str(), go.score().as_str()), ("d1d8", "mate 1"), "{family}");
        // Every move draws by the fifty-move rule.
        s.send("ucinewgame");
        s.send("position fen 8/8/8/4k3/8/8/8/K2Q4 b - - 99 120");
        let go = s.go("nodes 5000");
        assert_eq!(go.score(), "cp 0", "{family}: fifty-move draw");
    }
}

/// 14: `searchmoves` restricts the root.
#[test]
fn searchmoves_restricts_every_family() {
    for family in FAMILIES {
        let mut s = Session::with(family, STANDARD);
        s.send(&format!("position fen {MIDDLEGAME}"));
        for only in ["a2a3", "h2h3 a2a4"] {
            let go = s.go(&format!("nodes 4000 searchmoves {only}"));
            assert!(only.split(' ').any(|m| m == go.best), "{family}: {} not in {only}", go.best);
        }
    }
}

/// 18: positions that do not continue the last game (shorter, another
/// line, another start) need no ucinewgame and cause no error.
#[test]
fn broken_game_continuations_are_handled() {
    for family in FAMILIES {
        let mut s = Session::with(family, r#""abilities": {"opening": 1}, "talent": {"pack_level": 2}"#);
        for line in [
            "position startpos moves e2e4 e7e5 g1f3 b8c6 f1b5",
            "position startpos moves e2e4 e7e5",
            "position startpos moves d2d4 d7d5 c2c4",
            &format!("position fen {ENDGAME}"),
            "position startpos moves e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5a4",
        ] {
            s.send(line);
            let legal = s.legal();
            let go = s.go("nodes 3000");
            assert!(legal.contains(&go.best), "{family} {line}: {}", go.best);
        }
    }
}
