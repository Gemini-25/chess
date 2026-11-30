//! Unit tests of the human family (docs/m3-families.md 5.10).

use super::search::{HumanConfig, HumanTree, RunState};
use super::select::{phase, select, CheapCtx, Width, HUM_MAX_CHECKS};
use super::*;
use crate::family::alphabeta::search::Outcome;
use crate::family::common::report;
use crate::family::{EngineOptions, Score, SearchInfo, SilentMonitor, MATE_BOUND};
use crate::limits::{ClockInfo, ClockUnit, Limits};
use crate::movegen::{generate_legal, MoveList};

const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";

/// A position 16 plies into a game (beyond every opening book).
fn deep_game() -> Position {
    let mut pos = Position::startpos();
    for uci in "e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7".split(' ') {
        let m = pos.parse_uci_move(uci).unwrap();
        pos.make_move(m);
    }
    pos
}

fn profile(members: &str) -> Profile {
    let sep = if members.trim().is_empty() { "" } else { ", " };
    Profile::from_json(&format!("{{\"family\": \"human\"{sep}{members}}}")).unwrap()
}

fn options() -> EngineOptions {
    EngineOptions { base_budget: 2000, ..EngineOptions::default() }
}

fn run(h: &mut Human, p: &Profile, pos: &Position, limits: &Limits) -> SearchResult {
    let options = options();
    let request = SearchRequest { position: pos, limits, profile: p, options: &options };
    h.search(&request, &mut SilentMonitor)
}

fn extra<'r>(r: &'r SearchResult, key: &str) -> Option<&'r str> {
    r.extras.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str())
}

fn assert_legal_line(pos: &Position, r: &SearchResult) {
    let best = r.best_move.expect("a move");
    assert!(pos.legal_moves().contains(best));
    assert_eq!(r.pv.first(), Some(&best));
    let mut p = pos.clone();
    for &m in &r.pv {
        assert!(p.legal_moves().contains(m), "illegal pv move {m}");
        p.make_move(m);
    }
}

/// A plain search of the human tree with `tweak` applied to its settings.
fn tree_search(
    pos: &Position,
    members: &str,
    nodes: u64,
    tweak: impl Fn(&mut HumanConfig),
) -> (Outcome, RunState) {
    let e = profile(members).effective();
    let opts = options();
    let setup = PlayerSetup::for_player(&e, &opts, false);
    let params = human_params(&setup, e.vision);
    let eval = EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights).for_player(pos.side_to_move());
    let noise = Noise::new(opts.seed, pos.side_to_move(), params.eval_noise_cp, params.root_noise_cp);
    let mut cfg = HumanConfig::new(quiet_candidates(e.vision), setup.pack_level, nodes, true);
    tweak(&mut cfg);
    let input = SearchInput {
        position: pos,
        eval: &eval,
        params,
        noise,
        budget: Budget::fixed(nodes),
        max_depth: crate::limits::MAX_DEPTH,
        deadline: None,
        report: false,
        style: true,
        searchmoves: None,
    };
    let mut tables = Tables::new();
    let mut run = RunState::default();
    let out = search_with(&input, &mut tables, &mut SilentMonitor, HumanTree { cfg, run: &mut run });
    (out, run)
}

/// The root candidates of `pos` for vision `vision` (the moves a human
/// root keeps, without a table move).
fn root_candidates(pos: &Position, vision: u8) -> Vec<Move> {
    let eval = EvalParams::standard();
    let history = crate::family::alphabeta::ordering::History::new();
    let ctx = CheapCtx {
        pst: &eval.pst,
        phase: phase(pos),
        history: &history,
        killers: [Move::NULL; 2],
        bare_king: select::bare_king_rules(&eval),
    };
    let mut list = MoveList::new();
    generate_legal(pos, &mut list);
    let width = Width { k: quiet_candidates(vision) + select::HUM_ROOT_EXTRA, max_checks: HUM_MAX_CHECKS, all: false };
    select(pos, &list, &ctx, width, Move::NULL).candidates().to_vec()
}

#[test]
fn registered_under_its_name() {
    let f = crate::family::create(NAME).expect("human is registered");
    assert_eq!(f.name(), "human");
    assert!(crate::family::FAMILY_NAMES.contains(&"human"));
    assert!(f.supports_searchmoves());
}

#[test]
fn node_caps_are_exact_at_every_pack_level() {
    for level in 0..=3u8 {
        let p = profile(&format!(r#""abilities": {{"opening": 1}}, "talent": {{"pack_level": {level}}}"#));
        for fen in [MIDDLEGAME, KIWIPETE] {
            let pos = Position::from_fen(fen).unwrap();
            for n in [0u64, 1, 2, 3, 7, 50, 700, 2000, 20_000] {
                let mut h = Human::new();
                let r = run(&mut h, &p, &pos, &Limits::nodes(n));
                assert_eq!(r.nodes, n, "pack {level}, {n} nodes on {fen}");
                assert_legal_line(&pos, &r);
                assert_eq!(extra(&r, "stop"), Some("nodes"), "pack {level} n {n}");
                assert_eq!(report::check(&r.extras), Ok(()), "{:?}", r.extras);
                if level >= 1 {
                    let check = extra(&r, "hcheck").expect("hcheck line");
                    let used: u64 = check.split("hchecknodes=").nth(1).unwrap().split(' ').next().unwrap().parse().unwrap();
                    assert!(used >= n - main_search_cap(n, level), "{check}");
                } else {
                    assert_eq!(extra(&r, "hcheck"), None);
                }
            }
        }
    }
}

#[test]
fn the_node_clock_allowance_is_used_in_full() {
    let pos = deep_game();
    for level in 0..=3u8 {
        for habit in [-200, 0, 200] {
            let p = profile(&format!(
                r#""personality": {{"budget_habit": {habit}}}, "talent": {{"pack_level": {level}}}"#
            ));
            for (remaining, inc) in [(600_000i64, 10_000i64), (40_000, 0), (30, 0), (1, 0), (0, 0)] {
                let h0 = Human::new();
                let allowance = h0.node_allowance(&p, remaining, inc);
                assert_eq!(allowance, move_allowance(remaining, inc, habit));
                let limits = Limits {
                    clock: Some(ClockInfo { unit: ClockUnit::Nodes, remaining, increment: inc, movestogo: None }),
                    ..Limits::nodes(allowance)
                };
                let mut h = Human::new();
                let r = run(&mut h, &p, &pos, &limits);
                assert_eq!(r.nodes, allowance, "pack {level} habit {habit} remaining {remaining}");
            }
        }
    }
}

#[test]
fn a_single_legal_move_is_not_checked_and_saves_the_budget() {
    // The queen on f7 can only be taken by the king.
    let pos = Position::from_fen("r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4").unwrap();
    let p = profile(r#""abilities": {"opening": 1}, "talent": {"pack_level": 2}"#);
    let allowance = move_allowance(600_000, 10_000, 0);
    let limits = Limits {
        clock: Some(ClockInfo { unit: ClockUnit::Nodes, remaining: 600_000, increment: 10_000, movestogo: None }),
        ..Limits::nodes(allowance)
    };
    let mut h = Human::new();
    let r = run(&mut h, &p, &pos, &limits);
    assert_eq!(r.best_move.unwrap().to_uci(), "e8f7");
    assert!(r.nodes > 0 && r.nodes <= allowance / 4, "{}", r.nodes);
    assert_eq!(extra(&r, "hcheck"), Some("ok hchecknodes=0 hfrom=- hcheckdepth=0"));
    // A fixed budget is used in full, by the main search alone.
    let r = run(&mut Human::new(), &p, &pos, &Limits::nodes(3000));
    assert_eq!(r.nodes, 3000);
    assert_eq!(extra(&r, "hcheck"), Some("ok hchecknodes=0 hfrom=- hcheckdepth=0"));
}

#[test]
fn info_strings_follow_the_shared_vocabulary() {
    let pos = deep_game();
    let italian =
        Position::from_fen("r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 14").unwrap();
    let mut kinds = std::collections::BTreeSet::new();
    let players = [
        r#""abilities": {"mental": 3}, "personality": {"aggression": 200, "trade": -150}"#,
        r#""abilities": {"opening": 1}, "personality": {"aggression": -200, "materialism": 200}, "talent": {"style_window_cp": 50, "pack_level": 1}"#,
        r#""abilities": {"opening": 1}, "personality": {"aggression": 200, "structure": -200}, "talent": {"style_window_cp": 50}"#,
        r#""talent": {"stage": 3, "pack_level": 3, "style_window_cp": 50}, "personality": {"structure": 200}"#,
        r#""abilities": {"opening": 1}, "personality": {"structure": 200, "trade": 200}, "talent": {"style_window_cp": 50}"#,
        r#""referee": true, "talent": {"pack_level": 3}"#,
        r#""referee": true"#,
    ];
    for members in players {
        let p = profile(members);
        for (start, limits) in [
            (Position::startpos(), Limits::nodes(3000)),
            (pos.clone(), Limits::nodes(3000)),
            (pos.clone(), Limits::nodes(0)),
            (pos.clone(), Limits::depth(3)),
            (Position::from_fen(MIDDLEGAME).unwrap(), Limits::nodes(3000)),
            (Position::from_fen("rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4").unwrap(), Limits::nodes(8000)),
            (italian.clone(), Limits::nodes(8000)),
            (italian.clone(), Limits::nodes(20_000)),
        ] {
            let mut h = Human::new();
            h.game.set_last_score(Some(-400));
            let r = run(&mut h, &p, &start, &limits);
            assert_eq!(report::check(&r.extras), Ok(()), "{members}: {:?}", r.extras);
            assert_eq!(extra(&r, "family"), Some("human"));
            let referee = members.contains("referee");
            let book = extra(&r, "book").is_some();
            assert_eq!(extra(&r, "hsel").is_some(), !referee && !book, "{members}: {:?}", r.extras);
            if referee || book {
                assert_eq!(extra(&r, "hcheck"), None);
            }
            for (k, v) in &r.extras {
                let v0 = v.split(' ').next().unwrap();
                kinds.insert(if k == "style" || k == "hcheck" { format!("{k}={v0}") } else { k.clone() });
            }
        }
    }
    for k in ["family", "tilt", "stop", "style=pick", "style=best", "book", "qnodes", "stylenodes", "hsel", "hcheck=ok"] {
        assert!(kinds.contains(k), "no {k} line in {kinds:?}");
    }
}

/// Records the info lines of the iterations.
struct Recorder(Vec<SearchInfo>);

impl SearchMonitor for Recorder {
    fn should_stop(&self, _nodes: u64) -> bool {
        false
    }

    fn on_info(&mut self, info: &SearchInfo) {
        self.0.push(info.clone());
    }
}

#[test]
fn the_candidate_pass_stays_in_the_first_quarter_of_the_allowance() {
    let pos = Position::from_fen(MIDDLEGAME).unwrap();
    for level in [0u8, 1, 3] {
        let p = profile(&format!(r#""abilities": {{"opening": 1}}, "talent": {{"pack_level": {level}}}"#));
        for n in [2000u64, 20_000] {
            let options = options();
            let limits = Limits::nodes(n);
            let request = SearchRequest { position: &pos, limits: &limits, profile: &p, options: &options };
            let mut rec = Recorder(Vec::new());
            let r = Human::new().search(&request, &mut rec);
            let style = extra(&r, "style").unwrap();
            if let Some(d) = style.split("depth=").nth(1) {
                let d: u32 = d.split(' ').next().unwrap().parse().unwrap();
                let at = rec.0.iter().find(|i| i.depth == d).expect("iteration of the pass");
                // The pass ran right after this iteration: it started within
                // the quarter of the whole allowance.
                assert!(at.nodes <= n / 4, "pack {level}: depth {d} ended at {} of {n}", at.nodes);
            }
            let style_nodes: u64 = extra(&r, "stylenodes").unwrap().parse().unwrap();
            assert!(style_nodes < n, "{style_nodes}");
        }
    }
}

#[test]
fn the_quiet_check_limit_keeps_check_heavy_endgames_deep() {
    let fens = [
        "6k1/5r2/8/8/8/8/1Q6/1R4K1 w - - 0 1",
        "8/8/3k4/8/2r5/8/1QR5/6K1 w - - 0 1",
        "r5k1/8/8/8/8/8/5Q2/3R2K1 w - - 0 1",
        "8/6k1/8/8/r7/8/Q7/4R1K1 w - - 0 1",
        "5k2/1q6/8/8/8/8/Q7/4R1K1 w - - 0 1",
    ];
    let mut limited = 0;
    let mut unlimited = 0;
    for fen in fens {
        let pos = Position::from_fen(fen).unwrap();
        let (a, _) = tree_search(&pos, r#""abilities": {"opening": 1}"#, 20_000, |_| {});
        let (b, _) = tree_search(&pos, r#""abilities": {"opening": 1}"#, 20_000, |c| c.max_checks = usize::MAX);
        assert!(a.depth >= 3, "{fen}: depth {}", a.depth);
        limited += a.depth;
        unlimited += b.depth;
    }
    assert!(limited > unlimited, "limited {limited}, unlimited {unlimited}");
}

#[test]
fn the_human_reads_deeper_than_alpha_beta_with_the_same_nodes() {
    let fens = [
        MIDDLEGAME,
        "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4",
        "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",
        "r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4",
        "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 7",
        "r2q1rk1/pp1nbppp/2p1pn2/3p1b2/2PP4/1PN1PN2/PB2BPPP/R2Q1RK1 b - - 2 9",
        "2r2rk1/pp1bqppp/2n1pn2/3p4/3P4/P1NBPN2/1P2QPPP/R4RK1 w - - 3 13",
        "r4rk1/1pp1qppp/p1np1n2/4p1B1/2B1P1b1/2NP1N2/PPP2PPP/R2Q1RK1 w - - 0 9",
        KIWIPETE,
        "r1b2rk1/ppp2ppp/2n1p3/3p2q1/3P4/3BPQ2/PPP2PPP/RN3RK1 b - - 1 10",
    ];
    let human = profile(r#""abilities": {"opening": 1}"#);
    let ab = Profile::from_json(r#"{"family": "alphabeta", "abilities": {"opening": 1}}"#).unwrap();
    let (mut dh, mut da) = (0, 0);
    for fen in fens {
        let pos = Position::from_fen(fen).unwrap();
        dh += run(&mut Human::new(), &human, &pos, &Limits::nodes(20_000)).depth;
        let options = options();
        let limits = Limits::nodes(20_000);
        let request = SearchRequest { position: &pos, limits: &limits, profile: &ab, options: &options };
        da += crate::family::alphabeta::AlphaBeta::new().search(&request, &mut SilentMonitor).depth;
    }
    assert!(dh > da, "human {dh}, alpha-beta {da}");
}

/// White to move; black threatens mate in one, and only the quiet moves
/// listed hold (the referee sees no mate after them at a million nodes).
/// None of them is a root candidate of vision 1. Found by a generator of
/// random positions (python-chess, development only).
const GUARD_POSITIONS: [(&str, &[&str]); 3] = [
    ("8/1k6/1p3P2/3q4/p6B/8/2P2PPP/4n1K1 w - - 0 1", &["g1f1", "f2f3"]),
    ("8/8/4N3/pP3p2/2q5/P7/k2n1PPP/6K1 w - - 0 1", &["h2h3", "h2h4"]),
    ("4Nk2/2b5/6p1/q2p2P1/8/8/4PPPP/6K1 w - - 0 1", &["g2g3", "g2g4"]),
];

const VISION_1: &str = r#""abilities": {"opening": 1, "vision": 1}"#;

#[test]
fn the_root_mate_guard_finds_the_dropped_defence() {
    for (fen, saving) in GUARD_POSITIONS {
        let pos = Position::from_fen(fen).unwrap();
        let roots: Vec<String> = root_candidates(&pos, 1).iter().map(|m| m.to_uci()).collect();
        assert!(saving.iter().all(|s| !roots.iter().any(|r| r == s)), "{fen}: {roots:?}");
        let (out, run) = tree_search(&pos, VISION_1, 20_000, |_| {});
        assert!(run.mate_guard_done, "{fen}");
        assert!(saving.contains(&out.best_move.to_uci().as_str()), "{fen}: {}", out.best_move);
        assert!(out.score > -MATE_BOUND, "{fen}: {}", out.score);
        assert_eq!(out.root_moves.len(), pos.legal_moves().len());
        // Without the guard the player sees nothing but mates.
        let (blind, _) = tree_search(&pos, VISION_1, 20_000, |c| c.mate_guard = false);
        assert!(blind.score <= -MATE_BOUND, "{fen}: {}", blind.score);
        // Through the family: no mate reported, the defence played.
        let r = run_default(&profile(VISION_1), &pos, 20_000);
        assert!(matches!(r.score, Score::Cp(_)), "{fen}: {:?}", r.score);
        assert!(saving.contains(&r.best_move.unwrap().to_uci().as_str()));
        assert_eq!(extra(&r, "hsel").unwrap().split("hroot=").nth(1).unwrap(), format!("{0}/{0}", pos.legal_moves().len()));
    }
}

#[test]
fn the_tree_mate_guard_reports_no_mate_that_is_not_there() {
    for (fen, saving) in GUARD_POSITIONS {
        let pos = Position::from_fen(fen).unwrap();
        for guard in [true, false] {
            let e = profile(VISION_1).effective();
            let opts = options();
            let setup = PlayerSetup::for_player(&e, &opts, false);
            let params = human_params(&setup, e.vision);
            let eval = EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights)
                .for_player(pos.side_to_move());
            let mut cfg = HumanConfig::new(quiet_candidates(e.vision), 0, u64::MAX, true);
            cfg.mate_guard = guard;
            let input = SearchInput {
                position: &pos,
                eval: &eval,
                params,
                noise: Noise::SILENT,
                budget: Budget::fixed(200_000),
                max_depth: 4,
                deadline: None,
                report: false,
                style: false,
                searchmoves: None,
            };
            let mut tables = Tables::new();
            let mut run = RunState::default();
            let mut monitor = SilentMonitor;
            let mut s = Searcher::with_tree(&input, &mut tables, &mut monitor, HumanTree { cfg, run: &mut run });
            // The position as an inner node (ply 1) searched to depth 3.
            let v = s.human_negamax(3, 1, -INFINITY, INFINITY, true, true, crate::types::NO_SQUARE);
            assert!(!s.stopped());
            if guard {
                assert!(v > -MATE_BOUND, "{fen}: {v}");
                let line: Vec<String> = s.pv[1][..s.pv_len[1]].iter().map(|m| m.to_uci()).collect();
                assert!(saving.contains(&line[0].as_str()), "{fen}: {line:?}");
            } else {
                assert!(v <= -MATE_BOUND, "{fen}: without the guard {v}");
            }
        }
    }
}

fn run_default(p: &Profile, pos: &Position, nodes: u64) -> SearchResult {
    let options = EngineOptions::default();
    let limits = Limits::nodes(nodes);
    let request = SearchRequest { position: pos, limits: &limits, profile: p, options: &options };
    Human::new().search(&request, &mut SilentMonitor)
}

#[test]
fn the_check_replaces_a_refuted_move() {
    // Found by a scan of self-play positions: at 20,000 nodes the main
    // search of the standard player prefers b8e8, which the check refutes.
    let pos = Position::from_fen("1r3rk1/p1pb2p1/1p2p2p/3p2q1/Pn1PPp2/2NB1Q2/1PP2PPP/2R1R1K1 b - - 5 19").unwrap();
    let plain = run_default(&profile(r#""abilities": {"opening": 1}"#), &pos, 20_000);
    assert_eq!(plain.best_move.unwrap().to_uci(), "b8e8");
    let p = profile(r#""abilities": {"opening": 1}, "talent": {"pack_level": 1}"#);
    let options = EngineOptions::default();
    let limits = Limits::nodes(20_000);
    let request = SearchRequest { position: &pos, limits: &limits, profile: &p, options: &options };
    let mut h = Human::new();
    let r = h.search(&request, &mut SilentMonitor);
    let check = extra(&r, "hcheck").unwrap();
    assert!(check.starts_with("demoted "), "{check}");
    let from = check.split("hfrom=").nth(1).unwrap().split(' ').next().unwrap();
    let best = r.best_move.unwrap();
    assert_ne!(best.to_uci(), from, "{check}");
    assert_eq!(r.pv.first(), Some(&best));
    assert_legal_line(&pos, &r);
    assert_eq!(r.nodes, 20_000);
    // The style line is the record of the choice: the move it chose is the
    // demoted one.
    let style = extra(&r, "style").unwrap();
    if let Some(b) = style.split("best=").nth(1) {
        assert_ne!(b.split(' ').next().unwrap(), best.to_uci());
    }
    // The next move's mental state judges by the check's score.
    let reported = match r.score {
        Score::Cp(v) => v,
        Score::Mate(_) => panic!("unexpected mate"),
    };
    assert_eq!(h.game.last_score(), Some(reported));
    // Pack level 0 never checks.
    assert_eq!(extra(&plain, "hcheck"), None);
}

#[test]
fn glass_mental_breaks_at_minus_sixty_and_tilt_uses_the_last_score() {
    let pos = deep_game();
    let limits = Limits::nodes(300);
    let glass = profile(r#""talent": {"stage": 1, "flaw": "glass_mental"}"#);
    let sound = profile(r#""talent": {"stage": 1}"#);
    let ordinary = profile(r#""abilities": {"mental": 5}"#);
    for (p, last, expect) in [
        (&glass, -59, None),
        (&glass, -60, Some("score")),
        (&sound, -500, None),
        (&ordinary, -149, None),
        (&ordinary, -150, Some("score")),
    ] {
        let mut h = Human::new();
        h.game.set_last_score(Some(last));
        let r = run(&mut h, p, &pos, &limits);
        assert_eq!(extra(&r, "tilt"), expect, "last score {last}");
        assert_eq!(r.nodes, 300);
    }
}
