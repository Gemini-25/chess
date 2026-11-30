//! Unit tests of the knowledge family (docs/m3-families.md 6.9).

use super::pack::KN_QS_CHECK_PLIES;
use super::search::{OrderNodes, KN_CACHE_MAX_ENTRIES, KN_ORDER_MIN_DEPTH, KN_ORDER_STAGES, KN_ORDER_STAGES_DEEP};
use super::*;
use crate::family::alphabeta::search::{Searcher, INFINITY};
use crate::family::common::budget::Budget;
use crate::family::common::report;
use crate::family::common::tt::{score_to_tt, Bound};
use crate::family::{EngineOptions, SilentMonitor};
use crate::limits::{Limits, MAX_DEPTH};
use crate::movegen::{generate_legal, MoveList};
use crate::types::Color;

const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";

/// Ten middlegame positions (beyond every book).
const MIDDLEGAMES: [&str; 10] = [
    MIDDLEGAME,
    KIWIPETE,
    "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "r1b2rk1/2q1b1pp/p2ppn2/1p6/3QP3/1BN1B3/PPP3PP/R4RK1 w - - 0 15",
    "2kr3r/ppp2ppp/2n1bn2/2b1p3/4P3/2NP1N2/PPP1BPPP/R1B2RK1 w - - 5 9",
    "r1bq1rk1/ppp2ppp/2np1n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 7",
    "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4",
    "4rrk1/pp1n3p/3q2pQ/2p1pb2/2PP4/2P3N1/P2B2PP/4RRK1 b - - 7 19",
    "2r3k1/pp3ppp/2n1b3/3p4/3P4/2PB1N2/P4PPP/R5K1 b - - 4 20",
];

fn profile(family: &str, members: &str) -> Profile {
    let sep = if members.trim().is_empty() { "" } else { ", " };
    Profile::from_json(&format!("{{\"family\": \"{family}\"{sep}{members}}}")).unwrap()
}

fn standard() -> Profile {
    profile(NAME, r#""abilities": {"opening": 1}"#)
}

fn options() -> EngineOptions {
    EngineOptions { base_budget: 2000, ..EngineOptions::default() }
}

fn run_with(fam: &mut dyn Family, p: &Profile, pos: &Position, limits: &Limits, options: &EngineOptions) -> SearchResult {
    let request = SearchRequest { position: pos, limits, profile: p, options };
    fam.search(&request, &mut SilentMonitor)
}

fn run(k: &mut Knowledge, p: &Profile, pos: &Position, limits: &Limits) -> SearchResult {
    run_with(k, p, pos, limits, &options())
}

fn extra<'r>(r: &'r SearchResult, key: &str) -> Option<&'r str> {
    r.extras.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str())
}

fn evalnodes(r: &SearchResult) -> u64 {
    extra(r, "evalnodes").expect("evalnodes line").parse().unwrap()
}

fn pos(fen: &str) -> Position {
    Position::from_fen(fen).unwrap()
}

#[test]
fn pack_levels_switch_the_features_in_order() {
    let c: Vec<KnowledgeConfig> = (0..=3u8).map(KnowledgeConfig::for_level).collect();
    assert_eq!((c[0].order_min_depth, c[0].order_pv_min_depth), (1, 1));
    assert_eq!((c[1].order_min_depth, c[1].order_pv_min_depth), (1, 1));
    assert_eq!((c[2].order_min_depth, c[2].order_pv_min_depth), (3, 3));
    // Levels 0 and 1 drop the capture stage beyond depth 1; the pack's
    // levels 2 and 3 keep the three stages everywhere.
    assert_eq!(c.iter().map(|c| (c.stages, c.stages_deep)).collect::<Vec<_>>(), [(3, 1), (3, 1), (3, 3), (3, 3)]);
    assert_eq!((c[3].order_min_depth, c[3].order_pv_min_depth), (4, 2));
    assert_eq!(c.iter().map(|c| c.qs_check_plies).collect::<Vec<_>>(), KN_QS_CHECK_PLIES.to_vec());
    assert_eq!(c[0].qs_check_plies, 0, "pack 0 uses the alpha-beta quiescence search");
    assert!(!c[1].rfp && c[2].rfp && c[3].rfp);
    assert!(!c[1].single_reply_ext && c[2].single_reply_ext && c[3].single_reply_ext);
    assert!(!c[2].recapture_ext && c[3].recapture_ext && c[3].lmr_deep && !c[2].lmr_deep);
    assert!(c.iter().all(|c| c.order_nodes == OrderNodes::All && c.use_cache));
    assert_eq!(KnowledgeConfig::for_level(9), c[3]);
}

#[test]
fn search_parameters_are_those_of_alpha_beta_without_its_pack() {
    for vision in [1u8, 9, 10, 19, 20] {
        for pack_level in 0..=3u8 {
            let p = profile(NAME, &format!(r#""abilities": {{"vision": {vision}}}, "talent": {{"pack_level": {pack_level}}}"#));
            let e = p.effective();
            let setup = PlayerSetup::for_player(&e, &options(), false);
            let k = knowledge_params(&setup, e.vision);
            let ab = SearchParams::for_player(&e, &options(), false);
            assert_eq!(k.quiet_limit, ab.quiet_limit);
            assert_eq!(k.killer_slots, ab.killer_slots);
            assert_eq!((k.tt_entries, k.history_slots, k.pack_level), (ab.tt_entries, ab.history_slots, pack_level));
            assert!(!k.pack.any());
        }
    }
}

#[test]
fn the_cache_is_sized_by_hash_alone() {
    assert_eq!(EvalCache::entries_for(1), 16_384);
    assert_eq!(EvalCache::entries_for(2), 32_768);
    assert_eq!(EvalCache::entries_for(4), KN_CACHE_MAX_ENTRIES);
    assert_eq!(EvalCache::entries_for(1024), KN_CACHE_MAX_ENTRIES);
    let mut c = EvalCache::new();
    c.fit(16);
    assert_eq!(c.bytes(), 1 << 20, "at most 1 MiB");
    c.fit(1);
    assert!(c.bytes() <= 1 << 20 && c.bytes() == 16_384 * 16);
    // Entries are told apart by key, fifty-move counter and colour.
    c.store(77, 3, Color::White, 12);
    assert_eq!(c.probe(77, 3, Color::White), Some(12));
    assert_eq!(c.probe(77, 4, Color::White), None);
    assert_eq!(c.probe(77, 3, Color::Black), None);
    assert_eq!(c.probe(77 + 16_384, 3, Color::White), None);
    assert_eq!(c.used(), 1);
    c.clear();
    assert_eq!(c.used(), 0);
}

/// One game-like sequence of searches on one object: both colours, without
/// `ucinewgame` in between, so the same position meets players of both
/// colours.
fn sequence(k: &mut Knowledge, hash_mb: u32) -> Vec<SearchResult> {
    let options = EngineOptions { hash_mb, ..options() };
    let mut out = Vec::new();
    let mut p = pos(MIDDLEGAME);
    let noisy = profile(NAME, r#""abilities": {"opening": 1, "focus": 4, "positional": 17}, "personality": {"aggression": 180}"#);
    for ply in 0..12 {
        let r = run_with(k, &noisy, &p, &Limits::nodes(3000 + 250 * ply), &options);
        let best = r.best_move.unwrap();
        out.push(r);
        // The same position once more with the other colour to move (a
        // null move), so that the cache meets both players' keys.
        if !p.in_check() {
            let mut q = p.clone();
            q.make_null_move();
            let q = pos(&q.to_fen());
            out.push(run_with(k, &noisy, &q, &Limits::nodes(2000), &options));
        }
        p.make_move(best);
    }
    out
}

#[test]
fn the_evaluation_cache_never_changes_a_result() {
    let mut with = Knowledge::new();
    let mut without = Knowledge::new();
    without.core.use_cache = false;
    let a = sequence(&mut with, 16);
    let b = sequence(&mut without, 16);
    assert_eq!(a, b);
    assert!(with.core.cache.used() > 1000, "the cache was used");
    assert_eq!(without.core.cache.used(), 0);
    // Another cache size (Hash 1 has a quarter of the entries; the
    // transposition table of this small base budget is the same).
    let mut small = Knowledge::new();
    assert_eq!(sequence(&mut small, 1), a);
    assert_eq!(small.core.cache.len(), 16_384);
}

#[test]
fn evalnodes_count_the_ordering_and_are_part_of_the_nodes() {
    let mut k = Knowledge::new();
    let p = standard();
    for fen in [MIDDLEGAME, KIWIPETE] {
        let position = pos(fen);
        let legal = position.legal_moves().len() as u64;
        // Depth 1 orders no position below the root (the root's children
        // have depth 0): only the root moves are entered.
        k.new_game();
        let r = run(&mut k, &p, &position, &Limits::depth(1));
        assert_eq!(evalnodes(&r), legal, "{fen} depth 1");
        // From depth 2 on the positions of depth 1 are ordered as well.
        k.new_game();
        let r = run(&mut k, &p, &position, &Limits::depth(2));
        assert!(evalnodes(&r) > legal);
        for n in [5000u64, 20_000] {
            k.new_game();
            let r = run(&mut k, &p, &position, &Limits::nodes(n));
            assert_eq!(r.nodes, n);
            assert!(evalnodes(&r) <= r.nodes);
            assert!(evalnodes(&r) * 50 > r.nodes, "the ordering takes a real share: {} of {n}", evalnodes(&r));
        }
    }
}

#[test]
fn the_root_ordering_keeps_the_node_limit() {
    let position = pos(KIWIPETE);
    assert!(position.legal_moves().len() >= 30);
    let mut k = Knowledge::new();
    for n in [1u64, 2, 10, 47, 48, 49] {
        k.new_game();
        let r = run(&mut k, &standard(), &position, &Limits::nodes(n));
        assert_eq!(r.nodes, n);
        assert!(position.legal_moves().contains(r.best_move.unwrap()));
        assert_eq!(r.pv.first(), r.best_move.as_ref());
        assert_eq!(evalnodes(&r), n.min(position.legal_moves().len() as u64));
    }
}

/// A searcher of the knowledge tree on `fen` (standard player, no noise).
fn with_searcher<R>(fen: &str, f: impl FnOnce(&mut Searcher<'_, KnowledgeTree<'_>>) -> R) -> R {
    let position = pos(fen);
    let e = standard().effective();
    let setup = PlayerSetup::for_player(&e, &options(), false);
    let params = knowledge_params(&setup, e.vision);
    let (eval, heavy) = knowledge_eval(&e);
    let eval = eval.for_player(position.side_to_move());
    let input = SearchInput {
        position: &position,
        eval: &eval,
        params,
        noise: Noise::SILENT,
        budget: Budget::fixed(u64::MAX),
        max_depth: MAX_DEPTH,
        deadline: None,
        report: false,
        style: false,
        searchmoves: None,
    };
    let mut tables = Tables::new();
    let mut cache = EvalCache::new();
    cache.fit(16);
    let mut stats = RunStats::default();
    let mut monitor = SilentMonitor;
    let tree = KnowledgeTree::new(KnowledgeConfig::for_level(0), heavy, &mut cache, &mut stats);
    let mut s = Searcher::with_tree(&input, &mut tables, &mut monitor, tree);
    f(&mut s)
}

#[test]
fn stage_three_runs_only_when_nothing_cut_before() {
    let position = pos(MIDDLEGAME);
    let mut list = MoveList::new();
    generate_legal(&position, &mut list);
    let good_captures =
        list.iter().filter(|m| m.is_capture() && crate::eval::see(&position, **m) >= 0).count() as u64;
    let quiet = position.parse_uci_move("a2a3").unwrap();
    assert_eq!((KN_ORDER_MIN_DEPTH, KN_ORDER_STAGES, KN_ORDER_STAGES_DEEP), (1, 3, 1));
    with_searcher(MIDDLEGAME, |s| {
        // Depth 1 (three stages). A table move without a usable bound: it
        // is searched first and cuts a window everything beats, so
        // nothing is evaluated.
        s.tt.store(s.pos.key(), quiet, score_to_tt(0, 0), 0, Bound::Lower);
        let before = (s.tree.stats.evalnodes, s.nodes());
        let v = s.knowledge_negamax(1, 0, -INFINITY, -20_000, false, true, crate::types::NO_SQUARE, true);
        assert!(v > -20_000);
        assert_eq!(s.tree.stats.evalnodes, before.0, "a cut by the table move costs no evaluation");
        assert!(s.nodes() > before.1);
        // A window nothing reaches: every move but the table move and the
        // good captures is entered exactly once for the ordering (the
        // children have depth 0 and order nothing).
        let before = s.tree.stats.evalnodes;
        s.tt.store(s.pos.key(), quiet, score_to_tt(0, 0), 0, Bound::Lower);
        let v = s.knowledge_negamax(1, 0, 20_000, 20_001, false, true, crate::types::NO_SQUARE, false);
        assert!(v < 20_000);
        assert_eq!(s.tree.stats.evalnodes - before, list.len() as u64 - 1 - good_captures);
        // Depth 2 (one stage): every move is evaluated before the table
        // move is searched, even when the table move cuts.
        let before = s.tree.stats.evalnodes;
        s.tt.store(s.pos.key(), quiet, score_to_tt(0, 0), 0, Bound::Lower);
        let v = s.knowledge_negamax(2, 0, -INFINITY, -20_000, false, true, crate::types::NO_SQUARE, true);
        assert!(v > -20_000);
        assert!(s.tree.stats.evalnodes - before >= list.len() as u64);
        // Depth 0 is the quiescence search: no ordering.
        let before = s.tree.stats.evalnodes;
        s.knowledge_negamax(0, 0, 20_000, 20_001, false, true, crate::types::NO_SQUARE, false);
        assert_eq!(s.tree.stats.evalnodes, before);
    });
}

#[test]
fn a_shallower_search_than_alpha_beta_that_deepens_with_the_budget() {
    let search = |family: &str, fen: &str, nodes: u64| {
        let mut fam = crate::family::create(family).unwrap();
        let p = profile(family, r#""abilities": {"opening": 1}"#);
        run_with(fam.as_mut(), &p, &pos(fen), &Limits::nodes(nodes), &options())
    };
    let (mut kn, mut ab, mut kn4, mut evaluated) = (0, 0, 0, 0);
    for fen in MIDDLEGAMES {
        let r = search(NAME, fen, 20_000);
        kn += r.depth;
        evaluated += evalnodes(&r);
        ab += search("alphabeta", fen, 20_000).depth;
        kn4 += search(NAME, fen, 80_000).depth;
    }
    println!(
        "completed depth over ten middlegames at 20,000 nodes: knowledge {kn}, alpha-beta {ab}; knowledge at 80,000: {kn4}; \
         evaluation share {evaluated} of 200,000"
    );
    // Decision 6 (b): most of the budget goes into the evaluation and the
    // search is clearly shallower (the screening measured about one ply on
    // 150 game positions; these ten are a smaller sample).
    assert!(kn + 4 <= ab, "knowledge {kn}, alpha-beta {ab}");
    assert!(evaluated * 5 >= 200_000 * 2, "evaluation share {evaluated} of 200,000");
    assert!(kn4 >= kn + 10, "four times the budget: {kn} -> {kn4}");
}

#[test]
fn book_moves_and_the_referee_leave_the_family_state_alone() {
    let mut k = Knowledge::new();
    let ordinary = profile(NAME, r#""abilities": {"opening": 1}, "talent": {"pack_level": 3}"#);
    let opening = profile(NAME, r#""abilities": {"opening": 20}, "talent": {"pack_level": 3}"#);
    let deep = pos(MIDDLEGAME);
    // An ordinary move fills the tables and the cache.
    let r = run(&mut k, &ordinary, &deep, &Limits::nodes(5000));
    assert!(extra(&r, "book").is_none());
    let digest = |k: &Knowledge| (k.core.tables.tt.used(), k.core.cache.digest(), k.core.cache.used());
    let before = digest(&k);
    assert!(before.0 > 0 && before.2 > 0);
    // A book move (the start position) and a referee search.
    let r = run(&mut k, &opening, &Position::startpos(), &Limits::nodes(5000));
    assert_eq!((r.nodes, extra(&r, "book").is_some()), (0, true));
    assert!(extra(&r, "evalnodes").is_none());
    assert_eq!(report::check(&r.extras), Ok(()));
    assert_eq!(digest(&k), before);
    let referee = profile(NAME, r#""referee": true"#);
    let r = run(&mut k, &referee, &deep, &Limits::nodes(5000));
    assert!(extra(&r, "evalnodes").is_none() && extra(&r, "style").is_none());
    assert_eq!(digest(&k), before);
}

#[test]
fn info_lines_and_the_static_evaluation() {
    let mut k = Knowledge::new();
    let r = run(&mut k, &standard(), &pos(MIDDLEGAME), &Limits::nodes(8000));
    let keys: Vec<&str> = r.extras.iter().map(|(k, _)| k.as_str()).collect();
    assert_eq!(keys, ["family", "stop", "style", "evalnodes", "qnodes", "stylenodes"]);
    assert_eq!(report::check(&r.extras), Ok(()));
    // `eval` is the heavy evaluation; the referee's is alpha-beta's.
    let position = pos(MIDDLEGAME);
    let e = standard().effective();
    let (params, heavy) = knowledge_eval(&e);
    assert_eq!(k.static_eval(&position, &standard()), evaluate_with(&position, &params, &heavy));
    assert_ne!(k.static_eval(&position, &standard()), evaluate(&position, &EvalParams::standard()));
    let referee = profile(NAME, r#""referee": true"#);
    assert_eq!(k.static_eval(&position, &referee), evaluate(&position, &EvalParams::full()));
    let (lines, value) = k.eval_trace(&position, &standard());
    assert_eq!(value, k.static_eval(&position, &standard()));
    assert_eq!(lines.iter().filter(|l| l.starts_with("heavy ")).count(), 7);
    assert_eq!(k.eval_trace(&position, &referee), crate::family::full_eval_trace(&position, &referee));
}

#[test]
fn a_move_without_alternatives_still_counts_exactly() {
    // One legal move: the root is not ordered, the budget is a quarter.
    let forced = pos("r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4");
    assert_eq!(forced.legal_moves().len(), 1);
    let mut k = Knowledge::new();
    let r = run(&mut k, &standard(), &forced, &Limits::nodes(4000));
    assert!(r.nodes <= 4000);
    assert_eq!(r.best_move.map(|m| m.to_uci()), Some("e8f7".to_string()));
    assert_eq!(extra(&r, "style"), Some("off reason=forced"));
}

#[test]
fn a_bad_score_shakes_a_glass_mental_at_sixty() {
    let tilt = |r: &SearchResult| extra(r, "tilt").map(str::to_string);
    // Sixteen plies into a game: beyond the book of opening 20.
    let mut middlegame = Position::startpos();
    for uci in "e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7".split(' ') {
        let m = middlegame.parse_uci_move(uci).unwrap();
        middlegame.make_move(m);
    }
    let glass = profile(NAME, r#""talent": {"stage": 1, "flaw": "glass_mental"}"#);
    let sound = profile(NAME, r#""talent": {"stage": 1}"#);
    let ordinary = profile(NAME, r#""abilities": {"opening": 1, "mental": 5}"#);
    for (p, last, expect) in [
        (&glass, -59, None),
        (&glass, -60, Some("score")),
        (&sound, -400, None),
        (&ordinary, -149, None),
        (&ordinary, -150, Some("score")),
    ] {
        let mut k = Knowledge::new();
        k.game.set_last_score(Some(last));
        let r = run(&mut k, p, &middlegame, &Limits::nodes(600));
        assert_eq!(tilt(&r).as_deref(), expect, "last score {last}");
        assert_eq!(r.nodes, 600);
    }
}
