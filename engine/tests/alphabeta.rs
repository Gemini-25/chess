//! In-process tests of the "alphabeta" family through the UCI layer:
//! profiles, node budgets, determinism, referee mode, opening knowledge,
//! the personality choice, talent (stage, flaws, family pack), contempt,
//! the mental drop and robustness against bad profiles.

use std::sync::Arc;

#[path = "support/mirror.rs"]
mod mirror;

use cec_engine::family::alphabeta::params::{book_moves, BOOK_BUDGET_FACTOR};
use cec_engine::family::alphabeta::time::move_allowance;
use cec_engine::rng::SplitMix64;
use cec_engine::uci::{CaptureBuffer, Engine, Flow, Shared};

struct Session {
    engine: Engine,
    out: CaptureBuffer,
    shared: Arc<Shared>,
    seq: u64,
    /// When set, every `go` is followed by a `stop` that was read before
    /// the command started.
    stop_at_once: bool,
}

impl Session {
    fn new() -> Session {
        let out = CaptureBuffer::new();
        let shared = Arc::new(Shared::new());
        let engine = Engine::new(Box::new(out.clone()), Arc::clone(&shared));
        Session { engine, out, shared, seq: 0, stop_at_once: false }
    }

    /// A session with an alphabeta profile given as the inner JSON members,
    /// for example `"abilities": {"opening": 1}`.
    fn with_profile(members: &str) -> Session {
        let mut s = Session::new();
        s.profile(members);
        s
    }

    fn profile(&mut self, members: &str) {
        let sep = if members.trim().is_empty() { "" } else { ", " };
        let out = self.send(&format!(
            "setoption name Profile value {{\"family\": \"alphabeta\"{sep}{members}}}"
        ));
        assert!(out.is_empty(), "profile not accepted cleanly: {out:?}");
        assert_eq!(self.engine.family_name(), "alphabeta");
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

    /// Runs a `go` and returns its parsed result.
    fn go(&mut self, args: &str) -> Go {
        let lines = self.send(&format!("go {args}"));
        Go::parse(lines)
    }
}

/// The output of one `go`.
#[derive(Clone, Debug)]
struct Go {
    lines: Vec<String>,
    /// The final info line.
    info: String,
    best: String,
}

impl Go {
    fn parse(lines: Vec<String>) -> Go {
        let n = lines.len();
        assert!(n >= 2, "go output too short: {lines:?}");
        let best = lines[n - 1]
            .strip_prefix("bestmove ")
            .unwrap_or_else(|| panic!("last line is {:?}", lines[n - 1]))
            .to_string();
        let info = lines[n - 2].clone();
        assert!(info.starts_with("info depth "), "line before bestmove: {info:?}");
        for line in &lines {
            assert!(!line.contains("internal error"), "{line}");
        }
        Go { lines, info, best }
    }

    fn nodes(&self) -> u64 {
        nodes_of(&self.info)
    }

    fn score(&self) -> String {
        let toks: Vec<&str> = self.info.split_whitespace().collect();
        let i = toks.iter().position(|&t| t == "score").expect("score field");
        format!("{} {}", toks[i + 1], toks[i + 2])
    }

    fn cp(&self) -> i32 {
        let s = self.score();
        let v = s.strip_prefix("cp ").unwrap_or_else(|| panic!("no cp score: {s}"));
        v.parse().unwrap()
    }

    fn extra(&self, key: &str) -> Option<String> {
        let prefix = format!("info string {key}=");
        self.lines.iter().find_map(|l| l.strip_prefix(&prefix).map(str::to_string))
    }

    /// Everything except the wall-clock dependent fields.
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

fn nodes_of(info: &str) -> u64 {
    field(info, "nodes").and_then(|v| v.parse().ok()).expect("nodes field")
}

/// Removes the wall-clock dependent fields (`time`, `nps`) of info lines.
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

const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";
const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
const ENDGAME: &str = "8/5pk1/6p1/1p5p/1P3P1P/5KP1/8/8 w - - 0 40";

/// Positions with several reasonable moves, for the personality choice.
const STYLE_FENS: [&str; 10] = [
    cec_engine::START_FEN,
    MIDDLEGAME,
    "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4",
    "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",
    "r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4",
    "rnbqkbnr/pp1ppppp/8/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2",
    "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 7",
    "r2q1rk1/pp1nbppp/2p1pn2/3p1b2/2PP4/1PN1PN2/PB2BPPP/R2Q1RK1 b - - 2 9",
    "2r2rk1/pp1bqppp/2n1pn2/3p4/3P4/P1NBPN2/1P2QPPP/R4RK1 w - - 3 13",
    "r4rk1/1pp1qppp/p1np1n2/4p1B1/2B1P1b1/2NP1N2/PPP2PPP/R2Q1RK1 w - - 0 9",
];

/// Profiles that never use the opening book, so that a plain `position` +
/// `go` exercises the player's own search.
const STANDARD: &str = r#""abilities": {"opening": 1}"#;
const ALL_20: &str = r#""abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 1, "endgame": 20, "positional": 20, "memory": 20}"#;
const ALL_1: &str = r#""abilities": {"calc": 1, "vision": 1, "focus": 1, "mental": 1, "opening": 1, "endgame": 1, "positional": 1, "memory": 1}"#;
const REFEREE: &str = r#""referee": true, "abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 20, "endgame": 20, "positional": 20, "memory": 20}"#;

// ----- registration and options --------------------------------------------------

#[test]
fn family_is_registered_and_base_budget_is_an_option() {
    let mut s = Session::new();
    let uci = s.send("uci");
    assert!(uci.contains(
        &"option name BaseBudget type spin default 20000 min 100 max 100000000".to_string()
    ));
    assert_eq!(s.engine.options().base_budget, 20_000);
    assert!(s.send("setoption name BaseBudget value 35000").is_empty());
    assert_eq!(s.engine.options().base_budget, 35_000);
    assert_eq!(s.ask("setoption name BaseBudget value 5"), "info string BaseBudget clamped to 100");
    assert_eq!(s.engine.options().base_budget, 100);
    assert_eq!(
        s.ask("setoption name BaseBudget value 999999999999"),
        "info string BaseBudget clamped to 100000000"
    );
    assert_eq!(s.ask("setoption name BaseBudget value lots"), "info string setoption BaseBudget: invalid value");
    assert_eq!(s.engine.options().base_budget, 100_000_000);
    assert!(s.send("setoption name basebudget value 100").is_empty());

    s.profile(STANDARD);
    assert_eq!(s.engine.family_name(), "alphabeta");
    let go = s.go("nodes 500");
    assert_eq!(go.extra("family").as_deref(), Some("alphabeta"));
    // Back to the baseline.
    assert!(s.send(r#"setoption name Profile value {"family": "baseline"}"#).is_empty());
    assert_eq!(s.engine.family_name(), "baseline");
}

#[test]
fn profile_repairs_are_reported_as_info_strings() {
    let mut s = Session::new();
    let out = s.send(
        r#"setoption name Profile value {"family": "alphabeta", "abilities": {"vision": 25, "focus": "sharp"}, "talent": {"flaw": "lazy"}, "extra": [1, 2]}"#,
    );
    assert_eq!(
        out,
        vec![
            "info string profile: abilities.vision 25 clamped to 20".to_string(),
            "info string profile: abilities.focus is not an integer (\"sharp\"); using 10".to_string(),
            "info string profile: talent.flaw \"lazy\" is unknown; using none".to_string(),
        ]
    );
    // The profile is in force all the same.
    assert_eq!(s.engine.family_name(), "alphabeta");
    assert_eq!(s.engine.profile().abilities.vision, 20);
    assert_eq!(s.engine.profile().abilities.focus, 10);
}

#[test]
fn profile_from_a_file() {
    let path = std::env::temp_dir().join(format!("cec-ab-profile-{}.json", std::process::id()));
    std::fs::write(
        &path,
        r#"{"name": "file player", "family": "alphabeta", "abilities": {"opening": 1, "vision": 14}}"#,
    )
    .unwrap();
    let mut s = Session::new();
    assert!(s.send(&format!("setoption name Profile value {}", path.display())).is_empty());
    let _ = std::fs::remove_file(&path);
    assert_eq!(s.engine.family_name(), "alphabeta");
    assert_eq!(s.engine.profile().name, "file player");
    assert_eq!(s.engine.profile().abilities.vision, 14);
    s.send(&format!("position fen {KIWIPETE}"));
    let from_file = s.go("nodes 3000");

    let mut t = Session::with_profile(r#""abilities": {"opening": 1, "vision": 14}"#);
    t.send(&format!("position fen {KIWIPETE}"));
    assert_eq!(t.go("nodes 3000").stable(), from_file.stable());
}

// ----- node budgets -----------------------------------------------------------------

#[test]
fn go_nodes_is_an_exact_hard_cap() {
    for members in [STANDARD, ALL_20, ALL_1, REFEREE] {
        let mut s = Session::with_profile(members);
        for fen in [cec_engine::START_FEN, KIWIPETE, MIDDLEGAME] {
            s.send(&format!("position fen {fen}"));
            let legal = s.ask("legal");
            for n in [0u64, 1, 2, 3, 5, 10, 47, 100, 999, 1000, 1023, 1024, 1025, 4096, 20_000] {
                let go = s.go(&format!("nodes {n}"));
                // These positions have huge trees: the whole budget is
                // used, and never a single node more.
                assert_eq!(go.nodes(), n, "go nodes {n} on {fen} with {members}");
                assert!(legal.split(' ').any(|m| m == go.best), "illegal bestmove {}", go.best);
                for line in go.lines.iter().filter(|l| l.starts_with("info depth")) {
                    assert!(nodes_of(line) <= n);
                }
                assert_eq!(go.extra("stop").as_deref(), Some("nodes"));
            }
        }
    }
}

#[test]
fn node_caps_hold_for_random_limits_and_profiles() {
    let mut rng = SplitMix64::new(20_261_129);
    let mut s = Session::new();
    for round in 0..60 {
        let level = |rng: &mut SplitMix64| 1 + rng.below(20);
        let members = format!(
            r#""abilities": {{"vision": {}, "focus": {}, "mental": {}, "opening": 1, "endgame": {}, "positional": {}, "memory": {}}}, "personality": {{"contempt": {}, "aggression": {}}}"#,
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            level(&mut rng),
            rng.below(401) as i64 - 200,
            rng.below(401) as i64 - 200,
        );
        s.profile(&members);
        s.send(&format!("setoption name Seed value {}", rng.next_u64()));
        let fen = [KIWIPETE, MIDDLEGAME, ENDGAME, cec_engine::START_FEN][round % 4];
        s.send(&format!("position fen {fen}"));
        let legal = s.ask("legal");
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
        assert!(legal.split(' ').any(|m| m == go.best));
    }
}

#[test]
fn small_trees_end_below_the_cap() {
    let mut s = Session::with_profile(STANDARD);
    // K v K: every line is an immediate draw.
    s.send("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1");
    let go = s.go("nodes 100000");
    assert!(go.nodes() > 0 && go.nodes() < 100_000);
    assert_eq!(go.extra("stop").as_deref(), Some("depth"));
    assert_eq!(go.best.len(), 4);
    // No legal move: no search, no nodes.
    s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    let go = s.go("nodes 1000");
    assert_eq!((go.nodes(), go.best.as_str()), (0, "0000"));
    assert_eq!(go.score(), "cp 0");
    s.send("position fen 7k/6Q1/6K1/8/8/8/8/8 b - - 0 1");
    let go = s.go("nodes 1000");
    assert_eq!((go.nodes(), go.best.as_str(), go.score().as_str()), (0, "0000", "mate 0"));
}

#[test]
fn node_clock_allowance_follows_the_budget_habit() {
    for habit in [-200, -100, 0, 100, 200] {
        let mut s = Session::with_profile(&format!(
            r#""abilities": {{"opening": 1}}, "personality": {{"budget_habit": {habit}}}"#
        ));
        s.send("setoption name NodeClock value true");
        for (remaining, inc) in [(600_000i64, 10_000i64), (90_000, 0), (3000, 400), (200, 1000), (20, 0)] {
            for side_moves in ["", " moves e2e4"] {
                s.send("ucinewgame");
                s.send(&format!("position startpos{side_moves}"));
                // The other side's clock must not matter.
                let go = if side_moves.is_empty() {
                    s.go(&format!("wtime {remaining} btime 7 winc {inc} binc 3"))
                } else {
                    s.go(&format!("wtime 7 btime {remaining} winc 3 binc {inc}"))
                };
                let allowance = move_allowance(remaining, inc, habit);
                assert!(allowance <= remaining as u64);
                assert!(go.nodes() <= allowance, "habit {habit}: {} > {allowance}", go.nodes());
                // An ordinary move uses its whole allowance.
                assert_eq!(go.nodes(), allowance, "habit {habit}, {remaining} + {inc}");
                assert_eq!(go.extra("stop").as_deref(), Some("nodes"));
            }
        }
    }
    // The three corner values of the contract: k = 15, 30, 45.
    assert_eq!(move_allowance(900_000, 0, -200), 60_000);
    assert_eq!(move_allowance(900_000, 0, 0), 30_000);
    assert_eq!(move_allowance(900_000, 0, 200), 20_000);
}

#[test]
fn node_clock_edge_cases() {
    let mut s = Session::with_profile(STANDARD);
    s.send("setoption name NodeClock value true");
    // Nothing left: answer at once with a legal move.
    let go = s.go("wtime 0 btime 0 winc 500 binc 500");
    assert_eq!(go.nodes(), 0);
    assert!(s.ask("legal").split(' ').any(|m| m == go.best));
    // No clock for the mover: no budget.
    let go = s.go("btime 5000");
    assert_eq!(go.nodes(), 0);
    // `go nodes` together with the clock: the smaller cap wins.
    s.send("ucinewgame");
    let go = s.go("nodes 77 wtime 900000 btime 900000");
    assert_eq!(go.nodes(), 77);
    let go = s.go("nodes 100000 wtime 3000 btime 3000 winc 50 binc 50");
    assert_eq!(go.nodes(), 150);
    // The baseline keeps its own Milestone 1 rule next to it.
    s.send(r#"setoption name Profile value {"family": "baseline"}"#);
    let go = s.go("wtime 3000 btime 6000 winc 40 binc 0");
    assert_eq!(go.nodes(), 130);
}

#[test]
fn a_single_legal_move_costs_little() {
    let mut s = Session::with_profile(STANDARD);
    s.send("setoption name NodeClock value true");
    // The white queen gives check on f7 and can only be taken by the king.
    s.send("position fen r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4");
    assert_eq!(s.ask("legal"), "legal e8f7");
    let go = s.go("wtime 600000 btime 600000 winc 10000 binc 10000");
    let allowance = move_allowance(600_000, 10_000, 0);
    assert_eq!(go.best, "e8f7");
    assert!(go.nodes() > 0, "a forced move still gets a score");
    assert!(go.nodes() <= allowance / 4, "{} nodes for a forced move", go.nodes());
    assert!(matches!(go.extra("stop").as_deref(), Some("budget") | Some("nodes")));
    // With a fixed budget nothing can be saved, so nothing is cut.
    s.send("setoption name NodeClock value false");
    let go = s.go("nodes 3000");
    assert_eq!((go.best.as_str(), go.nodes()), ("e8f7", 3000));
}

// ----- determinism and noise ------------------------------------------------------

/// Plays `plies` plies of self-play with `go nodes` and returns everything
/// the engine printed (without wall-clock fields).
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
fn same_seed_same_game_and_other_seed_other_game() {
    let noisy = r#""abilities": {"opening": 1, "focus": 3, "mental": 3}"#;
    let mut a = Session::with_profile(noisy);
    let mut b = Session::with_profile(noisy);
    a.send("setoption name Seed value 11");
    b.send("setoption name Seed value 11");
    let first = self_play(&mut a, MIDDLEGAME, 16, 3000);
    assert_eq!(first, self_play(&mut b, MIDDLEGAME, 16, 3000));
    // The same session replays the same game after ucinewgame.
    assert_eq!(first, self_play(&mut a, MIDDLEGAME, 16, 3000));
    // Another seed plays differently (the profile has noise).
    let mut different = 0;
    for seed in [12u64, 13, 14, 15] {
        b.send(&format!("setoption name Seed value {seed}"));
        let other = self_play(&mut b, MIDDLEGAME, 16, 3000);
        assert_eq!(other, self_play(&mut b, MIDDLEGAME, 16, 3000));
        different += (other != first) as u32;
    }
    assert_eq!(different, 4, "seeds must change the play of a noisy profile");
}

#[test]
fn full_focus_does_not_depend_on_the_seed() {
    let calm = r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#;
    let mut a = Session::with_profile(calm);
    a.send("setoption name Seed value 1");
    let first = self_play(&mut a, MIDDLEGAME, 10, 3000);
    a.send("setoption name Seed value 987654321");
    assert_eq!(first, self_play(&mut a, MIDDLEGAME, 10, 3000));
}

#[test]
fn tables_are_cleared_by_ucinewgame() {
    let mut s = Session::with_profile(ALL_20);
    s.send(&format!("position fen {KIWIPETE}"));
    let first = s.go("nodes 5000").stable();
    // The second search starts from the filled table and differs ...
    let warm = s.go("nodes 5000").stable();
    assert_ne!(first, warm);
    // ... and after ucinewgame everything is as in the beginning.
    s.send("ucinewgame");
    assert_eq!(s.go("nodes 5000").stable(), first);
    // Option changes reset the tables as well.
    s.send("setoption name Hash value 16");
    assert_eq!(s.go("nodes 5000").stable(), first);
}

// ----- referee -----------------------------------------------------------------------

#[test]
fn referee_answers_are_a_pure_function_of_position_and_nodes() {
    let mut fresh = Session::with_profile(REFEREE);
    fresh.send(&format!("position fen {MIDDLEGAME} moves d1d2 a7a6"));
    let expect = fresh.go("nodes 6000").stable();

    let mut used = Session::with_profile(REFEREE);
    // Earlier searches of other positions, other seeds, other draw scores.
    used.send(&format!("position fen {KIWIPETE}"));
    used.go("nodes 9000");
    used.send("setoption name Seed value 424242");
    used.send("setoption name DrawScore value 55");
    used.send(&format!("position fen {MIDDLEGAME}"));
    used.go("nodes 3000");
    used.send(&format!("position fen {MIDDLEGAME} moves d1d2"));
    used.go("nodes 3000");
    used.send(&format!("position fen {MIDDLEGAME} moves d1d2 a7a6"));
    assert_eq!(used.go("nodes 6000").stable(), expect);
    // Asking again right away gives the same answer, too.
    assert_eq!(used.go("nodes 6000").stable(), expect);

    // Abilities and personality written into a referee profile do not
    // matter; the pack level is the only parameter.
    let mut odd = Session::with_profile(
        r#""referee": true, "abilities": {"vision": 2, "focus": 2, "memory": 2, "positional": 2}, "personality": {"aggression": 200, "contempt": 200}"#,
    );
    odd.send(&format!("position fen {MIDDLEGAME} moves d1d2 a7a6"));
    assert_eq!(odd.go("nodes 6000").stable(), expect);
}

#[test]
fn referee_sees_the_game_history() {
    // The same position with and without two earlier occurrences: with
    // them, going back to e1 would be a draw by repetition.
    let mut s = Session::with_profile(REFEREE);
    s.send("position fen 6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1");
    let plain = s.go("nodes 4000");
    s.send("position fen 6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1 moves d1e1 g8f8 e1d1 f8g8 d1e1 g8f8 e1d1 f8g8");
    let repeated = s.go("nodes 4000");
    assert_eq!((plain.nodes(), repeated.nodes()), (4000, 4000));
    assert!(plain.cp() > 300 && repeated.cp() > 300);
    assert_ne!(repeated.best, "d1e1");
}

#[test]
fn referee_never_uses_the_book_or_noise() {
    let mut s = Session::with_profile(REFEREE);
    s.send("position startpos");
    let go = s.go("nodes 2000");
    assert_eq!(go.nodes(), 2000);
    assert!(go.extra("book").is_none());
    assert!(go.extra("tilt").is_none());
}

// ----- opening knowledge ---------------------------------------------------------

#[test]
fn opening_knowledge_moves_are_free() {
    let mut s = Session::new();
    s.send("setoption name BaseBudget value 500");
    s.profile(r#""abilities": {"opening": 20}"#);
    assert_eq!(book_moves(20), 8);
    let mut moves: Vec<String> = Vec::new();
    // 16 plies of self-play from an opening position: 8 own moves each.
    let fen = "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4";
    for ply in 0..20 {
        let list = if moves.is_empty() { String::new() } else { format!(" moves {}", moves.join(" ")) };
        s.send(&format!("position fen {fen}{list}"));
        let go = s.go("nodes 300");
        let n = go.lines.len();
        if ply < 16 {
            // The book line comes directly before the final info line.
            assert_eq!(go.nodes(), 0, "ply {ply}");
            let book = &go.lines[n - 3];
            let real: u64 = book
                .strip_prefix("info string book=1 realnodes=")
                .unwrap_or_else(|| panic!("ply {ply}: no book line in {:?}", go.lines))
                .parse()
                .unwrap();
            // The opening tree is huge: the cap of 8 x B is used in full.
            assert_eq!(real, BOOK_BUDGET_FACTOR * 500);
            // No intermediate info lines with other node counts.
            assert_eq!(go.lines.iter().filter(|l| l.starts_with("info depth")).count(), 1);
        } else {
            assert_eq!(go.nodes(), 300, "ply {ply}");
            assert!(go.extra("book").is_none());
        }
        moves.push(go.best.clone());
    }
}

#[test]
fn book_length_follows_the_opening_ability() {
    for opening in [1u8, 3, 10, 20] {
        let mut s = Session::new();
        s.send("setoption name BaseBudget value 200");
        s.profile(&format!(r#""abilities": {{"opening": {opening}}}"#));
        let mut book_plies = 0;
        let mut moves: Vec<String> = Vec::new();
        for _ in 0..18 {
            let list = if moves.is_empty() { String::new() } else { format!(" moves {}", moves.join(" ")) };
            s.send(&format!("position startpos{list}"));
            let go = s.go("nodes 150");
            if go.extra("book").is_some() {
                assert_eq!(go.nodes(), 0);
                book_plies += 1;
            } else {
                assert_eq!(go.nodes(), 150);
            }
            moves.push(go.best.clone());
        }
        assert_eq!(book_plies, 2 * book_moves(opening), "opening {opening}");
    }
}

#[test]
fn book_moves_depend_on_nothing_but_position_personality_and_base_budget() {
    // A book move comes from a search with referee settings and 8 x B nodes
    // on empty tables: abilities, noise, the seed and whatever the player
    // searched before do not matter. Only the personality (the choice among
    // near-equal moves) and the style window do.
    let fen = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3";
    let mut player = Session::new();
    player.send("setoption name BaseBudget value 700");
    player.send("setoption name Seed value 99");
    player.profile(r#""abilities": {"opening": 20, "focus": 1, "vision": 1, "positional": 1, "memory": 1}"#);
    // Fill the player's tables first: the book search must not care.
    player.send(
        "position startpos moves e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7",
    );
    let own = player.go("nodes 4000");
    assert!(own.extra("book").is_none() && own.nodes() == 4000);
    player.send(&format!("position fen {fen}"));
    let book = player.go("nodes 100");
    assert_eq!(book.nodes(), 0);
    assert_eq!(
        book.extra("book").as_deref(),
        Some(format!("1 realnodes={}", BOOK_BUDGET_FACTOR * 700).as_str())
    );
    // The line before the book line tells what the personality did.
    let n = book.lines.len();
    assert!(book.lines[n - 4].starts_with("info string style="), "{:?}", book.lines);

    let mut perfect = Session::new();
    perfect.send("setoption name BaseBudget value 700");
    perfect.profile(r#""abilities": {"opening": 20, "focus": 20, "vision": 20, "positional": 20, "memory": 20, "endgame": 20, "mental": 20}"#);
    perfect.send(&format!("position fen {fen}"));
    let other = perfect.go("nodes 100000");
    assert_eq!(other.stable(), book.stable());

    // The referee's best move at the same budget is the book move, or (the
    // candidate pass costs the book search some depth) at least one of the
    // moves the book search considered.
    let mut referee = Session::new();
    referee.send("setoption name BaseBudget value 700");
    referee.profile(REFEREE);
    referee.send(&format!("position fen {fen}"));
    let judged = referee.go(&format!("nodes {}", BOOK_BUDGET_FACTOR * 700));
    assert!(judged.extra("style").is_none(), "the referee has no personality");
    assert!((judged.cp() - book.cp()).abs() <= 60, "{} v {}", judged.score(), book.score());
}

#[test]
fn book_moves_apply_the_personality() {
    // Over many opening positions a player with a pronounced taste must
    // sometimes pick another book move than the neutral player, always from
    // the same search (same real node count, same best move underneath).
    // (The book search uses the referee's evaluation, so here even the
    // axes that change a player's own evaluation act through the choice
    // alone.)
    let mut neutral = Session::new();
    let mut trader = Session::new();
    for s in [&mut neutral, &mut trader] {
        s.send("setoption name BaseBudget value 2000");
    }
    neutral.profile(r#""abilities": {"opening": 20}"#);
    trader.profile(
        r#""abilities": {"opening": 20}, "personality": {"aggression": 200, "structure": -200, "trade": 200}"#,
    );
    let mut picks = 0;
    for fen in STYLE_FENS {
        for s in [&mut neutral, &mut trader] {
            s.send(&format!("position fen {fen}"));
        }
        let a = neutral.go("nodes 1");
        let b = trader.go("nodes 1");
        assert_eq!((a.nodes(), b.nodes()), (0, 0));
        assert_eq!(a.extra("book"), b.extra("book"));
        let style = b.extra("style").expect("style line");
        if style.starts_with("pick ") {
            picks += 1;
            assert_ne!(a.best, b.best);
            assert!(style.contains(&format!(" best={} ", a.best)), "{style} v {}", a.best);
        } else {
            assert_eq!(a.stable(), b.stable());
        }
    }
    assert!(picks >= 1, "the personality showed in none of {} book moves", STYLE_FENS.len());
}

#[test]
fn book_search_is_skipped_without_any_budget() {
    let mut s = Session::with_profile(r#""abilities": {"opening": 20}"#);
    let go = s.go("nodes 0");
    assert_eq!(go.nodes(), 0);
    assert!(go.extra("book").is_none());
}

// ----- talent ---------------------------------------------------------------------

#[test]
fn an_awakened_talent_plays_like_the_perfect_player() {
    // (Stage 1 widens the style window to 25 cp; with the window of an
    // ordinary player the two are the same player.)
    let weak_but_awake = r#""abilities": {"calc": 3, "vision": 3, "focus": 3, "mental": 3, "opening": 3, "endgame": 3, "positional": 3, "memory": 3}, "talent": {"stage": 1, "style_window_cp": 20}"#;
    let perfect = r#""abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 20, "endgame": 20, "positional": 20, "memory": 20}"#;
    let mut a = Session::with_profile(weak_but_awake);
    let mut b = Session::with_profile(perfect);
    for s in [&mut a, &mut b] {
        s.send("setoption name BaseBudget value 300");
        s.send("setoption name Seed value 31337");
    }
    // 24 plies: the first 16 are book moves for both.
    assert_eq!(self_play(&mut a, cec_engine::START_FEN, 24, 2500), self_play(&mut b, cec_engine::START_FEN, 24, 2500));
}

#[test]
fn a_profile_without_talent_is_untouched_by_the_talent_rules() {
    let plain = r#""abilities": {"opening": 4, "focus": 6, "vision": 7, "mental": 8}, "personality": {"contempt": 50}"#;
    let dormant = format!(
        r#"{plain}, "talent": {{"stage": 0, "pack_level": 0, "flaw": "glass_mental", "style_window_cp": 20}}"#
    );
    let mut a = Session::with_profile(plain);
    let mut b = Session::with_profile(&dormant);
    for s in [&mut a, &mut b] {
        s.send("setoption name BaseBudget value 300");
        s.send("setoption name Seed value 8");
    }
    assert_eq!(self_play(&mut a, MIDDLEGAME, 14, 2500), self_play(&mut b, MIDDLEGAME, 14, 2500));
}

// ----- personality choice -------------------------------------------------------

/// `key=value` of a style line such as
/// `pick window=20 candidates=3 depth=4 best=e2e4 bestcp=31`.
fn style_field(style: &str, key: &str) -> Option<String> {
    style.split_whitespace().find_map(|tok| tok.strip_prefix(&format!("{key}=")).map(str::to_string))
}

#[test]
fn the_style_choice_never_leaves_the_window() {
    let personalities = [
        r#""personality": {"aggression": 200}"#,
        r#""personality": {"aggression": -200}"#,
        r#""personality": {"materialism": 200}"#,
        r#""personality": {"materialism": -200}"#,
        r#""personality": {"structure": 200}"#,
        r#""personality": {"structure": -200}"#,
        r#""personality": {"trade": 200}"#,
        r#""personality": {"trade": -200}"#,
        r#""personality": {"aggression": 200, "materialism": -200, "structure": -200, "trade": -200}"#,
        r#""personality": {"aggression": 150, "trade": 120}, "abilities": {"opening": 1, "focus": 3}"#,
        r#""personality": {"aggression": 200}, "talent": {"stage": 1}"#,
        r#""personality": {"materialism": -200}, "talent": {"stage": 3}"#,
        r#""personality": {"trade": 200}, "talent": {"stage": 0, "style_window_cp": 50}"#,
    ];
    let mut picks = 0;
    let mut searches = 0;
    for (i, members) in personalities.iter().enumerate() {
        let opening = if members.contains("abilities") { "" } else { r#", "abilities": {"opening": 1}"# };
        let mut s = Session::with_profile(&format!("{members}{opening}"));
        s.send(&format!("setoption name Seed value {}", 100 + i));
        let expect_window = match i {
            10 => 25,
            11 => 35,
            12 => 50,
            _ => 20,
        };
        for fen in STYLE_FENS {
            for limit in ["nodes 2500", "nodes 9000", "depth 4"] {
                s.send("ucinewgame");
                s.send(&format!("position fen {fen}"));
                let legal = s.ask("legal");
                let go = s.go(limit);
                searches += 1;
                assert!(legal.split(' ').any(|m| m == go.best));
                let style = go.extra("style").unwrap_or_else(|| panic!("no style line: {:?}", go.lines));
                // The reported line always starts with the move played.
                assert_eq!(field(&go.info, "pv"), Some(go.best.as_str()), "{:?}", go.lines);
                if let Some(rest) = style.strip_prefix("off ") {
                    assert!(
                        ["reason=score", "reason=depth", "reason=mate"].contains(&rest),
                        "{style}"
                    );
                    continue;
                }
                let window: i32 = style_field(&style, "window").unwrap().parse().unwrap();
                assert_eq!(window, expect_window, "{members}");
                if style.starts_with("pick ") {
                    picks += 1;
                    let best = style_field(&style, "best").unwrap();
                    let best_cp: i32 = style_field(&style, "bestcp").unwrap().parse().unwrap();
                    let candidates: usize = style_field(&style, "candidates").unwrap().parse().unwrap();
                    assert!(candidates >= 1);
                    assert_ne!(best, go.best, "a pick is another move than the best");
                    assert!(legal.split(' ').any(|m| m == best));
                    // The played move's own score is inside the window.
                    assert!(
                        go.cp() >= best_cp - window && go.cp() <= best_cp,
                        "{} played at {} cp, best {best} at {best_cp} cp, window {window} ({members}, {fen}, {limit})",
                        go.best,
                        go.cp()
                    );
                    assert!(best_cp.abs() <= 200, "no choice beyond 2 pawns: {best_cp}");
                } else {
                    assert!(style.starts_with("best "), "{style}");
                }
            }
        }
    }
    // (46 picks when the test was written.)
    assert!(picks >= 25, "only {picks} picks in {searches} searches");
}

#[test]
fn neutral_and_styled_profiles_differ_only_by_the_choice() {
    // The trade axis does not touch the evaluation, so a trader and a
    // neutral player run the very same search; only the move they play in
    // the end (and its reported score and line) may differ.
    let mut neutral = Session::with_profile(r#""abilities": {"opening": 1, "focus": 7}"#);
    let mut trader =
        Session::with_profile(r#""abilities": {"opening": 1, "focus": 7}, "personality": {"trade": 200}"#);
    let mut keeper =
        Session::with_profile(r#""abilities": {"opening": 1, "focus": 7}, "personality": {"trade": -200}"#);
    let mut picks = 0;
    for fen in STYLE_FENS {
        for limit in ["nodes 700", "nodes 6000", "nodes 20000", "depth 5"] {
            let mut results = Vec::new();
            for s in [&mut neutral, &mut trader, &mut keeper] {
                s.send("ucinewgame");
                s.send(&format!("position fen {fen}"));
                results.push(s.go(limit));
            }
            let plain = &results[0];
            let plain_style = plain.extra("style").expect("the neutral player runs the pass too");
            assert!(!plain_style.starts_with("pick "), "a neutral player never picks: {plain_style}");
            for styled in &results[1..] {
                assert_eq!(styled.nodes(), plain.nodes(), "{fen} {limit}");
                let style = styled.extra("style").unwrap();
                if style.starts_with("pick ") {
                    picks += 1;
                    // Same search underneath: the best move the trader
                    // passed over is the neutral player's move, and
                    // everything printed before the style line agrees.
                    assert_eq!(style_field(&style, "best").as_deref(), Some(plain.best.as_str()));
                    assert_eq!(
                        style.replacen("pick ", "best ", 1).split(" best=").next(),
                        Some(plain_style.as_str())
                    );
                    let cut = |go: &Go| {
                        let i = go.lines.iter().position(|l| l.starts_with("info string style=")).unwrap();
                        strip_volatile(&go.lines[..i])
                    };
                    assert_eq!(cut(styled), cut(plain));
                    assert_eq!(styled.extra("qnodes"), plain.extra("qnodes"));
                    assert_ne!(styled.best, plain.best);
                } else {
                    assert_eq!(styled.stable(), plain.stable(), "{fen} {limit}");
                }
            }
        }
    }
    assert!(picks >= 5, "only {picks} picks");
}

#[test]
fn the_choice_is_off_in_decided_positions() {
    let mut s = Session::with_profile(r#""abilities": {"opening": 1}, "personality": {"aggression": 200, "trade": 200}"#);
    // A rook up: far beyond two pawns.
    s.send("position fen 6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1");
    let go = s.go("nodes 4000");
    assert!(go.cp() > 200);
    assert_eq!(go.extra("style").as_deref(), Some("off reason=score"));
    // A rook down.
    s.send("position fen 3r2k1/5ppp/8/8/8/7P/5PP1/6K1 w - - 0 1");
    let go = s.go("nodes 4000");
    assert!(go.cp() < -200);
    assert_eq!(go.extra("style").as_deref(), Some("off reason=score"));
    // A mate in sight.
    s.send("position fen 6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1");
    let go = s.go("nodes 3000");
    assert_eq!(go.score(), "mate 1");
    assert_eq!(go.extra("style").as_deref(), Some("off reason=mate"));
    // One legal move.
    s.send("position fen r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4");
    assert_eq!(s.go("nodes 3000").extra("style").as_deref(), Some("off reason=forced"));
    // No budget at all: nothing was compared.
    s.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(s.go("nodes 0").extra("style").as_deref(), Some("off reason=depth"));
    // The referee never chooses and prints no style line.
    let mut r = Session::with_profile(r#""referee": true, "personality": {"aggression": 200}"#);
    r.send(&format!("position fen {MIDDLEGAME}"));
    assert!(r.go("nodes 4000").extra("style").is_none());
}

// ----- flaws ----------------------------------------------------------------------

#[test]
fn flaw_endgame_changes_the_endgame_knowledge_only() {
    let sound = r#""talent": {"stage": 2, "style_window_cp": 20}"#;
    let flawed = r#""talent": {"stage": 2, "style_window_cp": 20, "flaw": "endgame"}"#;
    let dormant = r#""abilities": {"endgame": 20, "positional": 20}, "talent": {"stage": 0, "flaw": "endgame"}"#;
    let mut a = Session::with_profile(sound);
    let mut b = Session::with_profile(flawed);
    let mut c = Session::with_profile(dormant);
    // King and rook against king: only the sound talent knows the mating
    // rule, and the dormant talent's flaw does nothing.
    a.send("position fen 8/8/4k3/8/8/4K3/R7/8 w - - 0 1");
    b.send("position fen 8/8/4k3/8/8/4K3/R7/8 w - - 0 1");
    c.send("position fen 8/8/4k3/8/8/4K3/R7/8 w - - 0 1");
    let (ea, eb, ec) = (a.ask("eval"), b.ask("eval"), c.ask("eval"));
    assert_ne!(ea, eb);
    assert_eq!(ea, ec);
    // A middlegame is judged the same by both.
    for s in [&mut a, &mut b] {
        s.send(&format!("position fen {MIDDLEGAME}"));
    }
    assert_eq!(a.ask("eval"), b.ask("eval"));
    assert_eq!(a.go("nodes 3000").stable(), b.go("nodes 3000").stable());
    // In the endgame their searches part ways (16 plies into the game, so
    // that the move is not a book move, which would use full knowledge).
    for s in [&mut a, &mut b] {
        s.send("ucinewgame");
        s.send(
            "position fen 8/8/4k3/8/8/4K3/R7/8 w - - 0 1 moves e3f2 e6e7 f2e1 e7d6 e1d1 d6d5 a2a3 d5c6 a3a5 c6c7 d1c2 c7c6 c2b2 c6d7 a5a4 d7d6",
        );
    }
    let (sound_go, flawed_go) = (a.go("nodes 6000"), b.go("nodes 6000"));
    assert!(sound_go.extra("book").is_none() && flawed_go.extra("book").is_none());
    assert_ne!(sound_go.stable(), flawed_go.stable());
}

#[test]
fn flaw_budget_binge_spends_a_fifteenth_per_move() {
    let saver = r#""personality": {"budget_habit": 200}, "talent": {"stage": 2, "style_window_cp": 20}"#;
    let binge = r#""personality": {"budget_habit": 200}, "talent": {"stage": 2, "style_window_cp": 20, "flaw": "budget_binge"}"#;
    let dormant = r#""abilities": {"opening": 1}, "personality": {"budget_habit": 200}, "talent": {"stage": 0, "flaw": "budget_binge"}"#;
    for (members, k) in [(saver, 200), (binge, -200), (dormant, 200)] {
        let mut s = Session::with_profile(members);
        s.send("setoption name NodeClock value true");
        // Beyond the eight book moves of an awakened talent.
        s.send("position startpos moves e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7");
        let go = s.go("wtime 90000 btime 90000 winc 500 binc 500");
        assert_eq!(go.nodes(), move_allowance(90_000, 500, k), "{members}");
    }
    assert_eq!(move_allowance(90_000, 500, -200), 6500);
    assert_eq!(move_allowance(90_000, 500, 200), 2500);
}

#[test]
fn flaw_glass_mental_shakes_at_minus_thirty() {
    let slightly_worse = "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2NP4/PPP2PPP/R1BQ1RK1 w - - 0 7";
    let sound = r#""abilities": {"opening": 1}, "talent": {"stage": 1, "style_window_cp": 20}"#;
    let glass = r#""abilities": {"opening": 1}, "talent": {"stage": 1, "style_window_cp": 20, "flaw": "glass_mental"}"#;
    let dormant = r#""abilities": {"opening": 1, "mental": 20, "focus": 20}, "talent": {"stage": 0, "flaw": "glass_mental"}"#;
    let line = "position startpos moves e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7";
    let mut outputs = Vec::new();
    for members in [sound, glass, dormant] {
        let mut s = Session::with_profile(members);
        s.send("setoption name Seed value 5");
        // White is a knight down here: the own score is far below -30.
        s.send(&format!("position fen {slightly_worse}"));
        let first = s.go("nodes 3000");
        assert!(first.cp() <= -30, "{}", first.score());
        assert!(first.extra("tilt").is_none(), "the first search knows no earlier score");
        s.send(line);
        let second = s.go("nodes 3000");
        outputs.push((first.stable(), second.extra("tilt"), second.stable()));
    }
    // Until the score is known all three play the same ...
    assert_eq!(outputs[0].0, outputs[1].0);
    // ... then only the glass talent is shaken, and its play changes.
    assert_eq!(outputs[0].1, None);
    assert_eq!(outputs[1].1.as_deref(), Some("score"));
    assert_eq!(outputs[2].1, None);
    assert_ne!(outputs[0].2, outputs[1].2);
}

// ----- family pack -----------------------------------------------------------------

/// The perfect player's abilities (opening knowledge off) with a pack level.
fn pack_members(level: u8) -> String {
    format!(r#"{ALL_20}, "talent": {{"stage": 0, "pack_level": {level}}}"#)
}

#[test]
fn every_pack_level_keeps_node_caps_exact() {
    for level in 1..=3u8 {
        let profiles = [
            pack_members(level),
            // The pack together with limited vision and noise.
            format!(r#""abilities": {{"opening": 1, "vision": 4, "focus": 5, "memory": 3}}, "talent": {{"pack_level": {level}}}"#),
            format!(r#""referee": true, "talent": {{"pack_level": {level}}}"#),
        ];
        for members in &profiles {
            let mut s = Session::with_profile(members);
            s.send("setoption name Seed value 4242");
            for fen in [cec_engine::START_FEN, KIWIPETE, MIDDLEGAME] {
                s.send(&format!("position fen {fen}"));
                let legal = s.ask("legal");
                for n in [0u64, 1, 2, 3, 5, 10, 47, 100, 999, 1000, 1023, 1024, 1025, 4096, 20_000] {
                    let go = s.go(&format!("nodes {n}"));
                    assert_eq!(go.nodes(), n, "go nodes {n} on {fen} with {members}");
                    assert!(legal.split(' ').any(|m| m == go.best), "illegal bestmove {}", go.best);
                    for line in go.lines.iter().filter(|l| l.starts_with("info depth")) {
                        assert!(nodes_of(line) <= n);
                    }
                    assert_eq!(go.extra("stop").as_deref(), Some("nodes"));
                }
            }
            // The node clock: an ordinary move uses exactly its allowance.
            if !members.contains("referee") {
                s.send("setoption name NodeClock value true");
                s.send("ucinewgame");
                s.send(&format!("position fen {MIDDLEGAME}"));
                let go = s.go("wtime 240000 btime 240000 winc 4000 binc 4000");
                assert_eq!(go.nodes(), move_allowance(240_000, 4000, 0), "{members}");
            }
        }
    }
}

#[test]
fn every_pack_level_is_deterministic() {
    let mut games = Vec::new();
    for level in 0..=3u8 {
        // Noise and limited vision on purpose: the pack must be
        // reproducible with every kind of player.
        let members = format!(
            r#""abilities": {{"opening": 1, "vision": 12, "focus": 8, "mental": 6}}, "personality": {{"aggression": 120}}, "talent": {{"pack_level": {level}}}"#
        );
        let mut a = Session::with_profile(&members);
        let mut b = Session::with_profile(&members);
        for s in [&mut a, &mut b] {
            s.send("setoption name Seed value 2026");
        }
        let first = self_play(&mut a, MIDDLEGAME, 14, 4000);
        assert_eq!(first, self_play(&mut b, MIDDLEGAME, 14, 4000), "pack level {level}");
        // The same process replays the same game after ucinewgame.
        assert_eq!(first, self_play(&mut a, MIDDLEGAME, 14, 4000), "pack level {level}");
        // Another seed, another game (the profile has noise).
        b.send("setoption name Seed value 2027");
        assert_ne!(first, self_play(&mut b, MIDDLEGAME, 14, 4000), "pack level {level}");
        games.push(first);
    }
    // Every level is a different player.
    for i in 0..games.len() {
        for j in i + 1..games.len() {
            assert_ne!(games[i], games[j], "pack levels {i} and {j} play the same game");
        }
    }
}

#[test]
fn pack_level_zero_is_the_normal_search() {
    // A talent block that switches nothing on changes nothing.
    for plain in [STANDARD.to_string(), ALL_20.to_string()] {
        let with_block = format!(r#"{plain}, "talent": {{"stage": 0, "pack_level": 0, "flaw": "none"}}"#);
        let mut a = Session::with_profile(&plain);
        let mut b = Session::with_profile(&with_block);
        for s in [&mut a, &mut b] {
            s.send("setoption name Seed value 12");
        }
        assert_eq!(self_play(&mut a, KIWIPETE, 12, 5000), self_play(&mut b, KIWIPETE, 12, 5000));
    }
}

/// Fingerprints of the normal search (pack level 0): node count, score and
/// move of `go depth 5` in three positions for the standard player, the
/// perfect player and the referee. They were taken when the family pack
/// was added and guard the rule that pack code must never leak into a
/// search without the pack. A deliberate change of the normal search or of
/// the evaluation changes them; then (and only then) they are to be
/// replaced by the new values.
#[test]
fn normal_search_fingerprints() {
    /// (nodes, centipawns, best move) of one search.
    type Print = (u64, i32, &'static str);
    let fens = [cec_engine::START_FEN, KIWIPETE, MIDDLEGAME];
    let expect: [(&str, [Print; 3]); 3] = [
        (STANDARD, [(8915, 49, "g1f3"), (73794, 52, "e2a6"), (118191, 40, "f3g5")]),
        (ALL_20, [(16060, 42, "d2d4"), (96238, -27, "e2a6"), (183456, 50, "f3e5")]),
        (r#""referee": true"#, [(5786, 42, "d2d4"), (55214, -27, "e2a6"), (66351, 38, "f3e5")]),
    ];
    for (members, wants) in expect {
        // With and without a talent block that switches nothing on.
        for talent in ["", r#", "talent": {"stage": 0, "pack_level": 0}"#] {
            let mut s = Session::with_profile(&format!("{members}{talent}"));
            for (fen, want) in fens.iter().zip(wants) {
                s.send("ucinewgame");
                s.send(&format!("position fen {fen}"));
                let go = s.go("depth 5");
                assert_eq!((go.nodes(), go.cp(), go.best.as_str()), want, "{members} on {fen}");
            }
        }
    }
}

#[test]
fn the_pack_reads_deeper_with_the_same_nodes() {
    // The pack exists to read deeper with the same budget: summed over a few
    // middlegames every level completes more iterations than the normal
    // search does.
    let mut depths = Vec::new();
    for level in 0..=3u8 {
        let mut s = Session::with_profile(&pack_members(level));
        let mut total = 0u32;
        for fen in STYLE_FENS {
            s.send("ucinewgame");
            s.send(&format!("position fen {fen}"));
            let go = s.go("nodes 30000");
            total += field(&go.info, "depth").unwrap().parse::<u32>().unwrap();
        }
        depths.push(total);
    }
    assert!(depths[1] > depths[0], "{depths:?}");
    assert!(depths[2] > depths[1], "{depths:?}");
    assert!(depths[3] > depths[0], "{depths:?}");
}

#[test]
fn the_pack_keeps_mates_and_draws_exact() {
    for level in 1..=3u8 {
        let mut s = Session::with_profile(&pack_members(level));
        // Mate in one, mated in one, mate in two.
        s.send("position fen 6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1");
        let go = s.go("nodes 3000");
        assert_eq!((go.best.as_str(), go.score().as_str()), ("a1a8", "mate 1"), "level {level}");
        s.send("position fen 7k/8/5K1Q/8/8/8/8/8 b - - 0 1");
        assert_eq!(s.go("nodes 3000").score(), "mate -1", "level {level}");
        s.send("position fen k7/8/2K5/8/8/8/8/7R w - - 0 1");
        let go = s.go("nodes 20000");
        assert_eq!(go.score(), "mate 2", "level {level}");
        assert!(["c6b6", "c6c7"].contains(&go.best.as_str()), "level {level}: {}", go.best);
        // One move before the 50-move rule a won position is a draw unless
        // a pawn can move.
        s.send("position fen 7k/8/8/8/8/8/R7/K7 w - - 99 80");
        assert_eq!(s.go("nodes 5000").cp(), 0, "level {level}");
        s.send("position fen 7k/8/8/8/8/P7/R7/K7 w - - 99 80");
        let go = s.go("nodes 5000");
        assert!(go.cp() > 300 && go.best == "a3a4", "level {level}: {} {}", go.best, go.score());
        // Repetition: the winning side avoids the third occurrence.
        s.send("position fen 6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1 moves d1e1 g8f8 e1d1 f8g8 d1e1 g8f8 e1d1 f8g8");
        let go = s.go("nodes 5000");
        assert!(go.cp() > 300 && go.best != "d1e1", "level {level}");
        // K v K is a draw at once.
        s.send("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1");
        let go = s.go("nodes 100000");
        assert_eq!(go.cp(), 0);
        assert!(go.nodes() < 100_000);
    }
}

#[test]
fn the_referee_uses_the_pack_level_of_its_profile() {
    let question = format!("position fen {MIDDLEGAME} moves d1d2 a7a6");
    let mut answers = Vec::new();
    for level in 0..=3u8 {
        let members = format!(r#""referee": true, "talent": {{"pack_level": {level}}}"#);
        let mut fresh = Session::with_profile(&members);
        fresh.send(&question);
        let expect = fresh.go("nodes 8000");
        assert_eq!(expect.nodes(), 8000);
        assert!(expect.extra("style").is_none());
        // Still a pure function of position, node limit and pack level.
        let mut used = Session::with_profile(&members);
        used.send("setoption name Seed value 31");
        used.send(&format!("position fen {KIWIPETE}"));
        used.go("nodes 9000");
        used.send(&format!("position fen {MIDDLEGAME} moves d1d2"));
        used.go("nodes 3000");
        used.send(&question);
        assert_eq!(used.go("nodes 8000").stable(), expect.stable(), "level {level}");
        assert_eq!(used.go("nodes 8000").stable(), expect.stable(), "level {level}");
        answers.push(expect.stable());
    }
    // The level matters: every level searches a different tree.
    for i in 0..answers.len() {
        for j in i + 1..answers.len() {
            assert_ne!(answers[i], answers[j], "referee pack levels {i} and {j}");
        }
    }
    // Level 0 written out and no talent block at all are the same referee.
    let mut plain = Session::with_profile(r#""referee": true"#);
    plain.send(&question);
    assert_eq!(plain.go("nodes 8000").stable(), answers[0]);
}

// ----- contempt and draws -----------------------------------------------------------

#[test]
fn contempt_shifts_the_draw_score() {
    // K v K: every line is a draw, so the score is the draw value.
    for (contempt, option, expect) in
        [(0, 0, 0), (200, 0, -30), (-200, 0, 30), (100, 0, -15), (200, 40, 10), (-100, -20, -5)]
    {
        let mut s = Session::with_profile(&format!(
            r#""abilities": {{"opening": 1, "focus": 20}}, "personality": {{"contempt": {contempt}}}"#
        ));
        s.send(&format!("setoption name DrawScore value {option}"));
        for fen in ["8/8/4k3/8/8/4K3/8/8 w - - 0 1", "8/8/4k3/8/8/4K3/8/8 b - - 0 1"] {
            s.send(&format!("position fen {fen}"));
            assert_eq!(s.go("nodes 2000").cp(), expect, "contempt {contempt} DrawScore {option}");
        }
    }
    // The referee ignores both.
    let mut s = Session::with_profile(r#""referee": true, "personality": {"contempt": 200}"#);
    s.send("setoption name DrawScore value 500");
    s.send("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1");
    assert_eq!(s.go("nodes 2000").cp(), 0);
}

#[test]
fn search_knows_repetition_and_fifty_move_draws() {
    let mut s = Session::with_profile(ALL_20);
    // White is a rook down but can force a perpetual check... kept simple:
    // with one move to the 50-move rule a won position is a draw unless
    // White captures or moves a pawn.
    s.send("position fen 7k/8/8/8/8/8/R7/K7 w - - 99 80");
    let go = s.go("nodes 5000");
    assert_eq!(go.cp(), 0, "every quiet move ends the game as a draw");
    // With a pawn to push the win is kept.
    s.send("position fen 7k/8/8/8/8/P7/R7/K7 w - - 99 80");
    let go = s.go("nodes 5000");
    assert!(go.cp() > 300);
    assert_eq!(go.best, "a3a4");
    // A position that already occurred twice counts as a draw when it
    // would come up again: the winning side avoids the repetition.
    s.send("position fen 6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1 moves d1e1 g8f8 e1d1 f8g8 d1e1 g8f8 e1d1 f8g8");
    let go = s.go("nodes 5000");
    assert!(go.cp() > 300);
    assert_ne!(go.best, "d1e1");
}

#[test]
fn mate_scores_and_mating_moves() {
    for members in [STANDARD, ALL_20, ALL_1] {
        let mut s = Session::with_profile(members);
        // Mate in one.
        s.send("position fen 6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1");
        let go = s.go("nodes 3000");
        assert_eq!((go.best.as_str(), go.score().as_str()), ("a1a8", "mate 1"), "{members}");
        // Mated in one whatever Black plays.
        s.send("position fen 7k/8/5K1Q/8/8/8/8/8 b - - 0 1");
        let go = s.go("nodes 3000");
        assert_eq!(go.score(), "mate -1", "{members}");
        // Mate in two: 1.Kb6 Kb8 2.Rh8# or 1.Kc7 Ka7 2.Ra1#.
        s.send("position fen k7/8/2K5/8/8/8/8/7R w - - 0 1");
        let go = s.go("nodes 20000");
        assert_eq!(go.score(), "mate 2", "{members}");
        assert!(["c6b6", "c6c7"].contains(&go.best.as_str()), "{members}: {}", go.best);
    }
}

// ----- mental drop ---------------------------------------------------------------------

#[test]
fn a_bad_score_shakes_a_player_without_mental_strength() {
    let lost = "6k1/5ppp/8/8/8/8/q4PPP/6K1 w - - 0 1";
    let even = "6k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 1";
    let mut s = Session::with_profile(r#""abilities": {"opening": 1, "mental": 4, "focus": 20}"#);
    s.send(&format!("position fen {lost}"));
    let go = s.go("nodes 3000");
    assert!(go.cp() <= -150);
    // The first search of the game knows no earlier score.
    assert!(go.extra("tilt").is_none());
    // From now on the player is under pressure ...
    let go = s.go("nodes 3000");
    assert_eq!(go.extra("tilt").as_deref(), Some("score"));
    // ... until its own score recovers.
    s.send(&format!("position fen {even}"));
    assert_eq!(s.go("nodes 3000").extra("tilt").as_deref(), Some("score"));
    assert!(s.go("nodes 3000").extra("tilt").is_none());
    // ucinewgame forgets the score.
    s.send(&format!("position fen {lost}"));
    s.go("nodes 3000");
    s.send("ucinewgame");
    assert!(s.go("nodes 3000").extra("tilt").is_none());

    // Mental 20 is never shaken.
    let mut calm = Session::with_profile(r#""abilities": {"opening": 1, "mental": 20, "focus": 20}"#);
    calm.send(&format!("position fen {lost}"));
    calm.go("nodes 3000");
    assert!(calm.go("nodes 3000").extra("tilt").is_none());
}

#[test]
fn a_low_budget_shakes_a_player_without_mental_strength() {
    let mut s = Session::with_profile(r#""abilities": {"opening": 1, "mental": 4}"#);
    s.send("setoption name NodeClock value true");
    s.send(&format!("position fen {MIDDLEGAME}"));
    // The first clocked go of the game sets the base budget: 60000.
    assert!(s.go("wtime 60000 btime 60000 winc 100 binc 100").extra("tilt").is_none());
    assert!(s.go("wtime 12000 btime 60000 winc 100 binc 100").extra("tilt").is_none());
    // Below 20 % of the base.
    assert_eq!(
        s.go("wtime 11999 btime 60000 winc 100 binc 100").extra("tilt").as_deref(),
        Some("budget")
    );
    // A new game has a new base.
    s.send("ucinewgame");
    assert!(s.go("wtime 11999 btime 60000 winc 100 binc 100").extra("tilt").is_none());
    assert_eq!(
        s.go("wtime 2000 btime 60000 winc 100 binc 100").extra("tilt").as_deref(),
        Some("budget")
    );
}

// ----- stop, wall clock ----------------------------------------------------------------

#[test]
fn stop_and_wall_clock_searches_work() {
    let mut s = Session::with_profile(STANDARD);
    s.stop_at_once = true;
    let go = s.go("infinite");
    assert!(go.nodes() < 1024, "a pending stop is seen before the search starts");
    assert_eq!(go.extra("stop").as_deref(), Some("stop"));
    assert!(s.ask("legal").split(' ').any(|m| m == go.best));
    s.stop_at_once = false;
    let go = s.go("movetime 40");
    assert_eq!(go.extra("stop").as_deref(), Some("time"));
    assert!(go.nodes() > 0);
    let go = s.go("depth 4");
    assert_eq!(go.extra("stop").as_deref(), Some("depth"));
    assert_eq!(field(&go.info, "depth"), Some("4"));
    // A book move in wall-clock mode respects the clock as well.
    s.profile(r#""abilities": {"opening": 20}"#);
    s.send("setoption name BaseBudget value 100000000");
    let go = s.go("movetime 40");
    assert_eq!(go.nodes(), 0);
    assert!(go.extra("book").is_some());
    assert_eq!(go.extra("stop").as_deref(), Some("time"));
}

// ----- robustness ----------------------------------------------------------------------

/// A random JSON value: mostly the kinds of thing a broken profile holds.
fn random_value(rng: &mut SplitMix64, depth: u32) -> String {
    match rng.below(if depth >= 2 { 9 } else { 12 }) {
        0 => "null".to_string(),
        1 => "true".to_string(),
        2 => "false".to_string(),
        3 => format!("{}", rng.below(41) as i64 - 10),
        4 => format!("{}", rng.next_u64() as i64),
        5 => "3.5".to_string(),
        6 => "1e400".to_string(),
        7 => "\"glass_mental\"".to_string(),
        8 => format!("\"{}\"", ["none", "endgame", "budget_binge", "x", "", "alphabeta"][rng.below(6) as usize]),
        9 => format!("[{}]", random_value(rng, depth + 1)),
        10 => "{}".to_string(),
        _ => format!("{{\"stage\": {}}}", random_value(rng, depth + 1)),
    }
}

fn random_profile(rng: &mut SplitMix64) -> String {
    const BLOCKS: [(&str, &[&str]); 4] = [
        ("abilities", &["calc", "vision", "focus", "mental", "opening", "endgame", "positional", "memory", "diligence"]),
        ("personality", &["aggression", "materialism", "structure", "trade", "contempt", "budget_habit"]),
        ("talent", &["stage", "pack_level", "flaw", "style_window_cp"]),
        ("eval_weights", &["material", "mobility", "king_safety", "tempo", "nonsense"]),
    ];
    let mut members = vec!["\"family\": \"alphabeta\"".to_string()];
    for (block, keys) in BLOCKS {
        match rng.below(6) {
            0 => {}
            1 => members.push(format!("\"{block}\": {}", random_value(rng, 0))),
            _ => {
                let mut inner = Vec::new();
                for key in keys {
                    if rng.below(3) != 0 {
                        let value = if rng.below(2) == 0 {
                            // Often an integer near or beyond the legal range.
                            format!("{}", rng.below(700) as i64 - 300)
                        } else {
                            random_value(rng, 1)
                        };
                        inner.push(format!("\"{key}\": {value}"));
                    }
                }
                members.push(format!("\"{block}\": {{{}}}", inner.join(", ")));
            }
        }
    }
    if rng.below(2) == 0 {
        members.push(format!("\"referee\": {}", random_value(rng, 1)));
    }
    if rng.below(3) == 0 {
        members.push(format!("\"name\": {}", random_value(rng, 1)));
    }
    format!("{{{}}}", members.join(", "))
}

#[test]
fn fuzzed_profiles_never_break_the_engine() {
    let mut rng = SplitMix64::new(0xF022);
    let mut s = Session::new();
    s.send("setoption name BaseBudget value 100");
    let fens = [cec_engine::START_FEN, KIWIPETE, MIDDLEGAME, ENDGAME, "8/8/4k3/8/8/4K3/8/8 w - - 0 1"];
    for round in 0..300 {
        let profile = random_profile(&mut rng);
        let out = s.send(&format!("setoption name Profile value {profile}"));
        for line in &out {
            // Repairs are reported; nothing else may come out.
            assert!(line.starts_with("info string profile: "), "{line} for {profile}");
        }
        assert_eq!(s.engine.family_name(), "alphabeta", "{profile}");
        s.send(&format!("position fen {}", fens[round % fens.len()]));
        let legal = s.ask("legal");
        let go = if round % 5 == 0 {
            s.send("setoption name NodeClock value true");
            let go = s.go("wtime 9000 btime 9000 winc 150 binc 150");
            s.send("setoption name NodeClock value false");
            assert!(go.nodes() <= 9000);
            go
        } else {
            let go = s.go("nodes 250");
            assert!(go.nodes() <= 250);
            go
        };
        assert!(legal.split(' ').any(|m| m == go.best), "illegal {} for {profile}", go.best);
        // The evaluation command works with every profile, too.
        assert!(s.ask("eval").starts_with("eval "));
    }
}

#[test]
fn typed_profile_loading_never_panics_on_random_documents() {
    use cec_engine::profile::Profile;
    let mut rng = SplitMix64::new(77);
    for _ in 0..3000 {
        let text = random_profile(&mut rng);
        let profile = Profile::from_json(&text).unwrap_or_else(|e| panic!("{e}: {text}"));
        let e = profile.effective();
        for level in [e.vision, e.focus, e.mental, e.opening, e.endgame, e.positional, e.memory] {
            assert!((1..=20).contains(&level));
        }
        assert!(e.pack_level <= 3);
        assert!((20..=50).contains(&e.style_window_cp));
        assert!((-200..=200).contains(&e.personality.budget_habit));
        assert!(profile.notes.len() <= 64);
    }
    // Truncated and mangled documents are errors, never panics.
    let base = random_profile(&mut rng);
    for cut in 0..base.len() {
        if base.is_char_boundary(cut) {
            let _ = Profile::from_json(&base[..cut]);
        }
    }
}

// ----- regressions of the milestone 2 verification -------------------------------------
//
// One test per finding of reports/m2-verification.md that concerns the
// engine. Each failed on the build the verifiers examined.

/// Finding: profile integers beyond the 64-bit range were replaced by the
/// default instead of being clamped (contract item 2).
#[test]
fn oversized_profile_integers_are_clamped_with_a_note() {
    let mut s = Session::new();
    let out = s.send(
        r#"setoption name Profile value {"family":"alphabeta","abilities":{"vision":99999999999,"focus":99999999999999999999,"memory":-99999999999999999999},"personality":{"aggression":9223372036854775808},"talent":{"stage":18446744073709551616}}"#,
    );
    assert_eq!(
        out,
        vec![
            "info string profile: abilities.vision 99999999999 clamped to 20".to_string(),
            "info string profile: abilities.focus 99999999999999999999 clamped to 20".to_string(),
            "info string profile: abilities.memory -99999999999999999999 clamped to 1".to_string(),
            "info string profile: personality.aggression 9223372036854775808 clamped to 200".to_string(),
            "info string profile: talent.stage 18446744073709551616 clamped to 3".to_string(),
        ]
    );
    let p = s.engine.profile();
    assert_eq!((p.abilities.vision, p.abilities.focus, p.abilities.memory), (20, 20, 1));
    assert_eq!((p.personality.aggression, p.talent.stage), (200, 3));
    // The clamped profile plays exactly like the profile with the limits
    // written out.
    s.send(&format!("position fen {MIDDLEGAME}"));
    let clamped = s.go("nodes 4000").stable();
    let mut twin = Session::with_profile(
        r#""abilities":{"vision":20,"focus":20,"memory":1},"personality":{"aggression":200},"talent":{"stage":3}"#,
    );
    twin.send(&format!("position fen {MIDDLEGAME}"));
    assert_eq!(twin.go("nodes 4000").stable(), clamped);
}

/// Finding: the referee's answer depended on BaseBudget (its table was
/// sized by B), against contract item 7.
#[test]
fn referee_answers_do_not_depend_on_the_base_budget() {
    let question = format!("position fen {MIDDLEGAME} moves d1d2 a7a6");
    for level in [0u8, 2] {
        let members = format!(r#""referee": true, "talent": {{"pack_level": {level}}}"#);
        let mut answers = Vec::new();
        for base_budget in [100u64, 5_000, 20_000, 3_000_000] {
            let mut s = Session::with_profile(&members);
            assert!(s.send(&format!("setoption name BaseBudget value {base_budget}")).is_empty());
            s.send(&question);
            let go = s.go("nodes 40000");
            assert_eq!(go.nodes(), 40_000);
            answers.push(go.stable());
        }
        for other in &answers[1..] {
            assert_eq!(other, &answers[0], "pack level {level}");
        }
    }
    // A book move, on the other hand, is defined by BaseBudget (its node
    // cap is 8 x B), and stays so.
    let mut small = Session::with_profile(r#""abilities": {"opening": 20}"#);
    small.send("setoption name BaseBudget value 300");
    small.send("position startpos");
    assert_eq!(small.go("nodes 500").extra("book").as_deref(), Some("1 realnodes=2400"));
}

/// Finding: delta pruning of the pack quiescence search skipped captures
/// after which the evaluation jumps (the opponent's last piece falls), so
/// pack levels 1..3 missed them at shallow depth and gave another answer
/// for a position than for its mirror image.
#[test]
fn pack_delta_pruning_keeps_captures_of_the_last_piece() {
    // (position, its colour-flipped mirror, expected score, best move,
    // mirrored best move, profile)
    let referee = r#""referee": true"#;
    let player = r#""abilities": {"vision": 20, "focus": 20, "mental": 20, "opening": 1, "endgame": 9, "positional": 20, "memory": 20}"#;
    let cases = [
        // Qf6+ and the bishop falls: K+Q v K.
        ("8/8/3K3Q/8/8/5b2/1k6/8 w - - 40 1", "8/1K6/5B2/8/8/3k3q/8/8 b - - 40 1", "h6f6", "h3f3", referee),
        // Bd8+ wins the queen.
        ("8/2B5/4K3/6k1/1P5q/1P6/8/8 w - - 17 1", "8/8/1p6/1p5Q/6K1/4k3/2b5/8 b - - 17 1", "c7d8", "c2d1", player),
    ];
    for (fen, mirror, best, mirror_best, members) in cases {
        let mut plain = Session::with_profile(members);
        plain.send(&format!("position fen {fen}"));
        let want = plain.go("depth 1");
        assert_eq!(want.best, best, "{fen} without the pack");
        for level in 1..=3u8 {
            let with_pack = format!(r#"{members}, "talent": {{"pack_level": {level}}}"#);
            let mut s = Session::with_profile(&with_pack);
            s.send(&format!("position fen {fen}"));
            let go = s.go("depth 1");
            assert_eq!((go.best.as_str(), go.cp()), (best, want.cp()), "{fen} at pack level {level}");
            s.send(&format!("position fen {mirror}"));
            let go = s.go("depth 1");
            assert_eq!((go.best.as_str(), go.cp()), (mirror_best, want.cp()), "{mirror} at pack level {level}");
        }
    }
}

/// Finding: pack levels 2 and 3 missed a short forced mate in a won
/// position for many plies (reverse futility and futility pruning cut the
/// quiet moves the mate consists of): level 2 announced "mate 9" at 200,000
/// nodes where the mate is in 3.
#[test]
fn every_pack_level_finds_the_short_mate_in_a_won_position() {
    for level in 0..=3u8 {
        let members = format!(r#""referee": true, "talent": {{"pack_level": {level}}}"#);
        let mut s = Session::with_profile(&members);
        s.send("position fen 8/8/5K2/5N1k/7P/8/5P2/1R6 w - - 12 64");
        let go = s.go("nodes 200000");
        assert_eq!(go.score(), "mate 3", "pack level {level}: {}", go.info);
        assert_eq!(go.best, "f5e3", "pack level {level}");
        assert!(go.nodes() <= 200_000);
    }
}

/// Finding: the aggression axis was inverted on the defensive side: a
/// cautious player (-2) weighed an attack on its own king at half.
#[test]
fn aggression_is_the_players_own_view_of_the_two_kings() {
    // White is to move and under a heavy attack.
    let fen = "2kr3r/ppp2ppp/8/8/7q/5nb1/PPP2PP1/R1BQ1RK1 w - - 0 1";
    let eval_of = |aggression: i32, fen: &str| -> i32 {
        let members = format!(
            r#""abilities": {{"positional": 20, "endgame": 20}}, "personality": {{"aggression": {aggression}}}"#
        );
        let mut s = Session::with_profile(&members);
        s.send(&format!("position fen {fen}"));
        s.ask("eval").strip_prefix("eval ").unwrap().parse().unwrap()
    };
    let (timid, neutral, bold) = (eval_of(-200, fen), eval_of(0, fen), eval_of(200, fen));
    assert!(timid < neutral && neutral < bold, "{timid} {neutral} {bold}");
    // The mirrored position (Black to move, Black attacked) reads the same.
    let mirror = "r1bq1rk1/ppp2pp1/5NB1/7Q/8/8/PPP2PPP/2KR3R b - - 0 1";
    assert_eq!((eval_of(-200, mirror), eval_of(0, mirror), eval_of(200, mirror)), (timid, neutral, bold));
    // The trace names both weights of the king-attack group.
    let mut s = Session::with_profile(
        r#""abilities": {"positional": 20, "endgame": 20}, "personality": {"aggression": -200}"#,
    );
    s.send(&format!("position fen {fen}"));
    let trace = s.send("eval trace");
    let line = trace.iter().find(|l| l.starts_with("trace group king_attack ")).unwrap();
    assert!(line.contains(" weight 500 weight_black 1500 "), "{line}");
    // A whole search is judged by the player who is to move at the root:
    // the same position searched by its mirror twin gives the same score
    // (a player without noise and without the vision limit, at a depth
    // without reductions, so that nothing but the evaluation decides).
    for aggression in [-200, 0, 200] {
        let members = format!(
            r#""abilities": {{"opening": 1, "focus": 20, "mental": 20, "vision": 20}}, "personality": {{"aggression": {aggression}}}"#
        );
        let mut a = Session::with_profile(&members);
        let mut b = Session::with_profile(&members);
        for fen in STYLE_FENS.iter().copied().chain([fen]) {
            a.send(&format!("position fen {fen}"));
            b.send(&format!("position fen {}", mirror::mirror_fen(fen)));
            assert_eq!(a.go("depth 2").score(), b.go("depth 2").score(), "aggression {aggression} on {fen}");
        }
    }
}
