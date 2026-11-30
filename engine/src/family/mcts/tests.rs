//! Unit tests of the MCTS family (docs/m3-families.md 7.16).

use super::leaf::LeafCache;
use super::pack::{verify_depth, MCTS_ROOT_VERIFY_SHARE};
use super::prior::{priors, PRIOR_RANK_W};
use super::search::{playout_cap, Run, MCTS_MAX_TREE_PLY};
use super::select::{choose, Pick, Puct, Widening};
use super::tree::{Node, State, Store, Stub, Tree, FULL, MCTS_NODE_BYTES, MCTS_STUB_BYTES, NONE};
use super::*;
use crate::family::alphabeta::search::Searcher;
use crate::family::common::budget::Budget;
use crate::family::common::report;
use crate::family::common::scale::{Q_MAX, Q_PROVEN};
use crate::family::common::setup::table_entries;
use crate::family::{EngineOptions, Score, SilentMonitor, MATE_SCORE};
use crate::limits::Limits;
use crate::types::{Color, Move};

const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";

/// Ordinary middlegame positions (beyond every book).
const MIDDLEGAMES: [&str; 5] = [
    MIDDLEGAME,
    "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "r1b2rk1/2q1b1pp/p2ppn2/1p6/3QP3/1BN1B3/PPP3PP/R4RK1 w - - 0 15",
    "2kr3r/ppp2ppp/2n1bn2/2b1p3/4P3/2NP1N2/PPP1BPPP/R1B2RK1 w - - 5 9",
];

fn profile(members: &str) -> Profile {
    let sep = if members.trim().is_empty() { "" } else { ", " };
    Profile::from_json(&format!("{{\"family\": \"mcts\"{sep}{members}}}")).unwrap()
}

fn standard() -> Profile {
    profile(r#""abilities": {"opening": 1}"#)
}

fn options() -> EngineOptions {
    EngineOptions { base_budget: 2000, ..EngineOptions::default() }
}

fn pos(fen: &str) -> Position {
    Position::from_fen(fen).unwrap()
}

/// The start position after `moves` (with the history).
fn after_moves(moves: &str) -> Position {
    let mut p = Position::startpos();
    for uci in moves.split(' ') {
        let m = p.parse_uci_move(uci).unwrap();
        p.make_move(m);
    }
    p
}

fn run(m: &mut Mcts, p: &Profile, pos: &Position, limits: &Limits) -> SearchResult {
    let options = options();
    let request = SearchRequest { position: pos, limits, profile: p, options: &options };
    m.search(&request, &mut SilentMonitor)
}

fn extra<'r>(r: &'r SearchResult, key: &str) -> Option<&'r str> {
    r.extras.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str())
}

fn test_config() -> MctsConfig {
    MctsConfig { check_board: true, ..MctsConfig::LEAGUE }
}

// ----- structure ----------------------------------------------------------------------

#[test]
fn the_accounting_sizes_hold_and_the_mix_is_within_the_spec() {
    assert!(std::mem::size_of::<Node>() as u64 <= MCTS_NODE_BYTES, "{}", std::mem::size_of::<Node>());
    assert_eq!(std::mem::size_of::<Stub>() as u64, MCTS_STUB_BYTES);
    const { assert!(MCTS_MIX_AVG_PERMILLE >= 300) };
    assert_eq!(MCTS_MAX_TREE_PLY, crate::family::MAX_PLY - 24);
    assert_eq!(MctsConfig::current(), MctsConfig::LEAGUE);
    assert_eq!(MctsConfig::LEAGUE.count_rule, CountRule::Rewalk);
    const { assert!(!MctsConfig::LEAGUE.tree_reuse && !MctsConfig::LEAGUE.expand_eval) };
    // The redesign of 2026-11-30 (docs 7.19): priors with threat, escape and
    // exchange terms (and the bare-king term, decision 8), leaves in a
    // 100 cp window and the reported score on the referee's scale; C and
    // R1 stay off.
    assert_eq!((MctsConfig::LEAGUE.prior_rule, MctsConfig::LEAGUE.leaf_window), (1, 100));
    const { assert!(MctsConfig::LEAGUE.prior_bare_king && MctsConfig::LEAGUE.report_table) };
    const { assert!(!MctsConfig::LEAGUE.leaf_see && !MctsConfig::LEAGUE.leaf_ply && MctsConfig::LEAGUE.leaf_depth == 0) };
}

#[test]
fn the_playout_cap_follows_the_depth_and_never_overflows() {
    assert_eq!(playout_cap(1), 16);
    assert_eq!(playout_cap(5), 256);
    assert_eq!(playout_cap(21), 1 << 24);
    assert_eq!(playout_cap(100), 1 << 24);
    assert_eq!(playout_cap(u32::MAX), 1 << 24);
}

#[test]
fn widening_follows_the_vision_table_and_is_monotone() {
    let w = |v| Widening::for_vision(v);
    assert_eq!((w(1).base8, w(1).slope8), (16, 4));
    assert_eq!((w(10).base8, w(10).slope8), (24, 8));
    assert_eq!((w(19).base8, w(19).slope8), (40, 16));
    assert_eq!((w(20).base8, w(20).slope8), (48, 20));
    assert_eq!(w(0), w(1));
    assert_eq!(w(99), w(20));
    // 2 + 0.5 sqrt(n), 3 + sqrt(n), 6 + 2.5 sqrt(n).
    assert_eq!((w(1).target(0, 200), w(10).target(0, 200), w(20).target(0, 200)), (2, 3, 6));
    assert_eq!((w(1).target(100, 200), w(10).target(100, 200), w(20).target(100, 200)), (7, 13, 31));
    assert_eq!(w(10).target(1, 200), 4, "the first children of MCTS_EXPAND_EVAL");
    for visits in [0u32, 1, 2, 3, 10, 99, 1000, 1 << 20, 1 << 24] {
        let mut prev = 0;
        for v in 1..=20u8 {
            let t = w(v).target(visits, 218);
            assert!(t >= prev && (1..=218).contains(&t), "vision {v} visits {visits}");
            prev = t;
        }
    }
    for v in 1..=20u8 {
        let mut prev = 0;
        for visits in 0..5000u32 {
            let t = w(v).target(visits, 60);
            assert!(t >= prev, "vision {v} visits {visits}");
            prev = t;
        }
        assert_eq!(w(v).target(1 << 24, 5), 5);
        assert_eq!(w(v).target(0, 1), 1);
    }
}

#[test]
fn priors_are_ranked_and_sum_to_about_a_thousand() {
    for fen in [KIWIPETE, MIDDLEGAME, crate::START_FEN] {
        let p = pos(fen);
        let moves: Vec<Move> = p.legal_moves().as_slice().to_vec();
        let eval = mcts_eval(&standard().effective());
        let mut out = Vec::new();
        priors(&p, &moves, &eval, &mut out);
        assert_eq!(out.len(), moves.len());
        let sum: u32 = out.iter().map(|&(_, w)| w as u32).sum();
        assert!(sum <= 1000 + out.len() as u32 && sum >= 1000 - out.len() as u32, "{fen}: {sum}");
        assert!(out.windows(2).all(|w| w[0].1 >= w[1].1), "{fen}: not sorted");
        assert!(out.iter().all(|&(_, w)| w >= 1));
        let mut sorted: Vec<Move> = out.iter().map(|&(m, _)| m).collect();
        sorted.sort_by_key(|m| m.0);
        let mut all = moves.clone();
        all.sort_by_key(|m| m.0);
        assert_eq!(sorted, all, "every legal move once");
    }
    // Kiwipete: the winning capture e2a6 (bishop takes bishop) outranks quiet
    // moves; the first prior is the first weight's share.
    let p = pos(KIWIPETE);
    let moves: Vec<Move> = p.legal_moves().as_slice().to_vec();
    let mut out = Vec::new();
    priors(&p, &moves, &mcts_eval(&standard().effective()), &mut out);
    let total: u32 = (0..moves.len()).map(|r| PRIOR_RANK_W[r.min(31)]).sum();
    assert_eq!(out[0].1 as u32, 1000 * 1000 / total);
    let rank = |uci: &str| out.iter().position(|&(m, _)| m == p.parse_uci_move(uci).unwrap()).unwrap();
    assert!(rank("e2a6") < rank("a2a3") && rank("d5e6") < rank("a2a3"));
    // A checking quiet move gets the check bonus.
    let p = pos("4k3/8/8/8/8/8/8/R3K3 w - - 0 1");
    let moves: Vec<Move> = p.legal_moves().as_slice().to_vec();
    priors(&p, &moves, &mcts_eval(&standard().effective()), &mut out);
    assert!(p.gives_check(out[0].0), "{}", out[0].0);
}

#[test]
fn prior_rule_one_ranks_the_escape_of_an_attacked_piece_first() {
    use super::prior::{priors_opt, PriorOpts};
    // The black queen on f6 stands attacked by the knight on d5 (a game of
    // the screening, reports/m3-mcts.md 11): rule 0 ranks a queen move only
    // by its square values, rule 1 ranks a safe queen move first among the
    // quiet moves, ahead of everything but the captures and checks.
    let p = pos("r1b1k2r/pp1p1ppp/3n1q2/3Np3/1P6/3B4/1PP1NPPP/R1B1K2R b KQkq - 0 12");
    let moves: Vec<Move> = p.legal_moves().as_slice().to_vec();
    let eval = mcts_eval(&standard().effective());
    let mut plain = Vec::new();
    priors_opt(&p, &moves, &eval, PriorOpts::PLAIN, &mut plain);
    let mut out = Vec::new();
    priors(&p, &moves, &eval, &mut out);
    assert_eq!(out, plain, "rule 0 is `priors`");
    priors_opt(&p, &moves, &eval, PriorOpts { rule: 1, bare_king: 0 }, &mut out);
    let quiet = |m: Move| !m.is_capture() && !m.is_promotion() && !p.gives_check(m);
    let first_quiet = out.iter().map(|&(m, _)| m).find(|&m| quiet(m)).unwrap();
    assert_eq!(first_quiet.from_sq(), p.parse_uci_move("f6d8").unwrap().from_sq(), "{first_quiet}");
    assert!(crate::eval::see(&p, first_quiet) >= 0);
    let rank = |v: &[(Move, u16)], uci: &str| v.iter().position(|&(m, _)| m == p.parse_uci_move(uci).unwrap()).unwrap();
    assert!(rank(&out, "f6d8") < rank(&plain, "f6d8"));
}

// ----- selection ------------------------------------------------------------------------

/// A root with `children` (state, visits, value, refuted) behind its first
/// stubs (`None`: no node yet) and `extra` stubs without nodes.
fn hand_tree(root_visits: u32, root_value: i32, children: &[Option<(State, u32, i32, bool)>], priors: &[u16]) -> Tree {
    let mut t = Tree::new();
    t.set_limits(1 << 20, 1 << 30, false);
    let moves: Vec<(Move, u16)> = priors.iter().enumerate().map(|(i, &p)| (Move(i as u16 + 1), p)).collect();
    let root = Node { visits: root_visits, value: root_value, ..Node::ROOT };
    t.push(root, &moves, &[]);
    for (i, c) in children.iter().enumerate() {
        if let Some((state, visits, value, refuted)) = *c {
            let node = Node {
                mv: moves[i].0,
                parent: 0,
                visits,
                value,
                state,
                refuted,
                ply: 1,
                mate_plies: 3 + i as u8,
                ..Node::ROOT
            };
            let n = t.push(node, &[], &[]);
            t.stubs[i].node = n;
        }
    }
    t.nodes[0].opened = children.len() as u16;
    t
}

const PUCT: Puct = Puct { c_puct: MCTS_C_PUCT, fpu_reduction: MCTS_FPU_REDUCTION, root_fpu_base: 0 };

#[test]
fn selection_breaks_ties_by_stub_order_and_uses_the_fpu() {
    let e = |v| Some((State::Expanded, 10, v, false));
    let t = hand_tree(30, 0, &[e(1000), e(1000), e(1000)], &[300, 300, 300, 100]);
    assert_eq!(choose(&t, 0, 3, &PUCT), Pick::Child(0));
    let t = hand_tree(30, 0, &[e(1000), e(5000), e(5000)], &[300, 300, 300, 100]);
    assert_eq!(choose(&t, 0, 3, &PUCT), Pick::Child(1));
    // An unvisited child counts as the parent's value minus the reduction:
    // below a good visited child, above a bad one (equal exploration terms).
    let v = |q| Some((State::Expanded, 1000, q, false));
    let t = hand_tree(1001, 0, &[v(200_000), None], &[999, 1]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Child(0));
    let t = hand_tree(1001, 0, &[v(-600_000), None], &[999, 1]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Child(1));
    let t = hand_tree(1001, 300_000, &[v(-200_000), None], &[999, 1]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Child(0), "fpu = -300k - 120k");
    // The root before its first visit takes the FPU from its static value.
    let t = hand_tree(0, 0, &[None, None], &[600, 400]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Child(0));
    // The exploration term: a child with few visits catches up.
    let t = hand_tree(10_000, 0, &[Some((State::Expanded, 9_990, 10_000, false)), Some((State::Expanded, 1, 0, false))], &[500, 500]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Child(1));
}

#[test]
fn selection_takes_wins_avoids_losses_and_refutations() {
    let e = |v| Some((State::Expanded, 10, v, false));
    // A proven win is taken at once, the shortest first.
    let t = hand_tree(30, 0, &[e(900_000), Some((State::ProvenWin, 1, Q_PROVEN - 5, false)), Some((State::ProvenWin, 1, Q_PROVEN - 4, false))], &[400, 300, 300]);
    assert_eq!(choose(&t, 0, 3, &PUCT), Pick::Child(1), "mate_plies 4 at stub 1 (3 + index)");
    // Proven losses and refuted children are avoided ...
    let t = hand_tree(30, 0, &[Some((State::ProvenLoss, 5, -Q_PROVEN + 3, false)), Some((State::Expanded, 10, 900_000, true)), e(-900_000)], &[400, 300, 300]);
    assert_eq!(choose(&t, 0, 3, &PUCT), Pick::Child(2));
    // ... the next stub is opened before a refuted child is taken ...
    let t = hand_tree(30, 0, &[Some((State::ProvenLoss, 5, -Q_PROVEN + 3, false)), Some((State::Expanded, 10, 900_000, true))], &[400, 300, 300]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Open(2));
    // ... and a refuted child is taken when nothing else is left.
    let t = hand_tree(30, 0, &[Some((State::ProvenLoss, 5, -Q_PROVEN + 3, false)), Some((State::Expanded, 10, 900_000, true))], &[600, 400]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Child(1));
    // Every move lost: the position is proven.
    let l = Some((State::ProvenLoss, 5, -Q_PROVEN + 3, false));
    let t = hand_tree(30, 0, &[l, l], &[600, 400]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Proven);
    let t = hand_tree(30, 0, &[l, l], &[600, 300, 100]);
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Open(2), "not all stubs have a node yet");
    // A full tree: children without a node cannot be chosen.
    let mut t = hand_tree(30, 0, &[l, None], &[600, 400]);
    t.full = true;
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Closed);
    t.stubs[1].node = FULL;
    t.full = false;
    assert_eq!(choose(&t, 0, 2, &PUCT), Pick::Closed);
}

// ----- backup ---------------------------------------------------------------------------

/// Runs `f` on a `Run` over the start position with `tree`.
fn with_run<R>(tree: &mut Tree, cfg: MctsConfig, f: impl FnOnce(&mut Run<'_, '_>) -> R) -> R {
    let p = Position::startpos();
    let e = standard().effective();
    let setup = PlayerSetup::for_player(&e, &options(), false);
    let params = mcts_params(&setup, e.vision);
    let eval = mcts_eval(&e).for_player(Color::White);
    let input = SearchInput {
        position: &p,
        eval: &eval,
        params,
        noise: Noise::SILENT,
        budget: Budget::fixed(1000),
        max_depth: 100,
        deadline: None,
        report: false,
        style: false,
        searchmoves: None,
    };
    let mut tables = Tables::new();
    let mut monitor = SilentMonitor;
    let mut s = Searcher::embedded(&input, &mut tables, &mut monitor);
    let mut cache = LeafCache::new();
    let mut r = Run::new(&mut s, tree, &mut cache, cfg, Widening::for_vision(10), 0, Budget::fixed(1000), 1 << 24, 0, 20);
    f(&mut r)
}

#[test]
fn the_mix_runs_from_minimax_to_the_average() {
    // Root with two visited children: values 300k and -100k (seen by the
    // side to move at the root); the root's own samples average to a.
    let build = || hand_tree(0, 0, &[Some((State::Expanded, 1, 300_000, false)), Some((State::Expanded, 1, -100_000, false))], &[500, 500]);
    for (mix, expect) in [(1000i64, -50_000i32), (0, -300_000), (500, -175_000)] {
        let mut t = build();
        let cfg = MctsConfig { mix_avg_permille: mix, ..MctsConfig::LEAGUE };
        with_run(&mut t, cfg, |r| {
            r.backup(0, -100_000);
            r.backup(0, 0);
        });
        // avg = (-100k + 0) / 2 = -50k; minimax = -max(300k, -100k) = -300k.
        assert_eq!(t.nodes[0].value, expect, "mix {mix}");
        assert_eq!(t.nodes[0].visits, 2);
    }
}

#[test]
fn proofs_propagate_with_the_right_mate_distances() {
    // A proven win below the root makes the root a proven loss.
    let mut t = hand_tree(0, 0, &[Some((State::Expanded, 1, 0, false)), Some((State::ProvenWin, 1, Q_PROVEN - 3, false))], &[500, 500]);
    with_run(&mut t, MctsConfig::LEAGUE, |r| r.backup(2, Q_PROVEN - 3));
    assert_eq!((t.nodes[0].state, t.nodes[0].mate_plies, t.nodes[0].value), (State::ProvenLoss, 4, -(Q_PROVEN - 4)));
    // All moves lost (every stub has a node): a proven win, longest mate.
    let l = |v| Some((State::ProvenLoss, 1, v, false));
    let mut t = hand_tree(0, 0, &[l(-(Q_PROVEN - 3)), l(-(Q_PROVEN - 4))], &[500, 500]);
    with_run(&mut t, MctsConfig::LEAGUE, |r| r.backup(1, -(Q_PROVEN - 3)));
    assert_eq!((t.nodes[0].state, t.nodes[0].mate_plies), (State::ProvenWin, 4));
    // Not every stub has a node: not proven.
    let mut t = hand_tree(0, 0, &[l(-(Q_PROVEN - 3)), l(-(Q_PROVEN - 4))], &[500, 400, 100]);
    with_run(&mut t, MctsConfig::LEAGUE, |r| r.backup(1, -(Q_PROVEN - 3)));
    assert_eq!(t.nodes[0].state, State::Expanded);
    // Samples are clamped to the Q range in the sum.
    let mut t = hand_tree(0, 0, &[], &[500, 500]);
    with_run(&mut t, MctsConfig::LEAGUE, |r| r.backup(0, Q_PROVEN));
    assert_eq!((t.nodes[0].sum_q, t.nodes[0].value), (Q_MAX as i64, Q_MAX));
}

// ----- the root decision ------------------------------------------------------------------

/// A root over the first legal moves of the start position, with
/// `children` (state, visits, value) behind its first stubs.
fn start_tree(children: &[(State, u32, i32)]) -> Tree {
    let p = Position::startpos();
    let moves: Vec<(Move, u16)> = p.legal_moves().as_slice().iter().take(children.len() + 1).map(|&m| (m, 100)).collect();
    let mut t = Tree::new();
    t.set_limits(1 << 20, 1 << 30, false);
    let total: u32 = children.iter().map(|c| c.1).sum();
    t.push(Node { visits: total, ..Node::ROOT }, &moves, &[]);
    for (i, &(state, visits, value)) in children.iter().enumerate() {
        let node = Node { mv: moves[i].0, parent: 0, visits, value, state, ply: 1, mate_plies: 4, ..Node::ROOT };
        let n = t.push(node, &[], &[]);
        t.stubs[i].node = n;
    }
    t.nodes[0].opened = moves.len() as u16;
    t
}

#[test]
fn a_move_proven_lost_late_does_not_hide_the_other_moves() {
    // Regression (reports/m3-verification.md): the most visited root move is
    // proven lost late; the other moves are below 25 % of its visits. The
    // floor must come from the moves that are not lost, so one of them is
    // played with its own score, never the lost move or the fallback.
    let mut t = start_tree(&[
        (State::ProvenLoss, 4000, -(Q_PROVEN - 4)),
        (State::Expanded, 300, -50_000),
        (State::Expanded, 100, 40_000),
        (State::Expanded, 10, 500_000),
    ]);
    let d = with_run(&mut t, MctsConfig::LEAGUE, |r| {
        r.set_root(&[]);
        r.decide()
    });
    // Floor: 25 % of 300 = 75 visits; stub 3 (10 visits) is below it.
    assert_eq!(d.stub, Some(2), "{d:?}");
    assert!(!d.proven);
    // The reported score is on the referee's scale (decision 5 (a)).
    assert_eq!(d.score, super::report::report_cp(crate::family::common::scale::q_to_cp(40_000)));
    assert_eq!(d.pv.len(), 1);
    // Every visited move lost and one move never entered: that move, with
    // the root's static evaluation (no false mate).
    let mut t = start_tree(&[(State::ProvenLoss, 4000, -(Q_PROVEN - 4)), (State::ProvenLoss, 10, -(Q_PROVEN - 6))]);
    let d = with_run(&mut t, MctsConfig::LEAGUE, |r| {
        r.set_root(&[]);
        r.decide()
    });
    assert_eq!((d.stub, d.proven), (None, false));
    assert_eq!(d.mv, t.stubs[2].mv);
}

// ----- whole searches -----------------------------------------------------------------

fn stats(m: &Mcts) -> super::search::RunStats {
    m.last_stats().expect("an ordinary move")
}

#[test]
fn node_accounting_matches_the_formula_under_both_rules() {
    for rule in [CountRule::Rewalk, CountRule::LeafOnly] {
        for (fen, n) in [(MIDDLEGAME, 7000u64), (KIWIPETE, 5000), (crate::START_FEN, 3000), ("8/5pk1/6p1/1p5p/1P3P1P/5KP1/8/8 w - - 0 40", 9000)] {
            let cfg = MctsConfig { count_rule: rule, ..test_config() };
            let mut m = Mcts::with_config(cfg);
            let r = run(&mut m, &standard(), &pos(fen), &Limits::nodes(n));
            let st = stats(&m);
            let qnodes: u64 = extra(&r, "qnodes").unwrap().parse().unwrap();
            assert_eq!(r.nodes, n, "{rule:?} {fen}");
            assert_eq!(r.nodes, st.walk + st.leaf_q + st.verify);
            assert_eq!((st.verify, st.leaf_q), (0, qnodes), "without the pack every quiescence node is a leaf's");
            assert!(st.tree_nodes as u64 <= r.nodes + 1);
            if rule == CountRule::LeafOnly {
                assert_eq!(st.walk, st.playouts + st.dropped);
            } else {
                assert!(st.walk >= st.playouts);
            }
            assert!(st.dropped <= 1);
            let line = extra(&r, "playouts").unwrap();
            let full = st.tree_full as u8;
            assert_eq!(line, format!("{} treenodes={} walknodes={} treebytes={} treefull={full}", st.playouts, st.tree_nodes, st.walk, st.tree_bytes));
            assert!(st.tree_bytes <= MCTS_TREE_HASH_MULT * 16 * (1 << 20));
        }
    }
}

#[test]
fn every_playout_uses_at_least_one_node() {
    // A repetition the side to move can choose, a mate below the root, a
    // side that is mated whatever it does, a bare king that is checked.
    let mut rep = Position::startpos();
    for uci in "g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1".split(' ') {
        let m = rep.parse_uci_move(uci).unwrap();
        rep.make_move(m);
    }
    let cases = [
        rep,
        pos("6k1/5ppp/8/8/8/8/5PPP/3R2K1 b - - 0 1"),
        pos("8/8/8/6Q1/8/5K2/7k/8 b - - 0 1"),
        pos("k7/8/1K6/8/8/8/8/7R b - - 0 1"),
    ];
    for p in &cases {
        for n in [1u64, 2, 3, 50, 5000] {
            for rule in [CountRule::Rewalk, CountRule::LeafOnly] {
                let mut m = Mcts::with_config(MctsConfig { count_rule: rule, ..test_config() });
                let r = run(&mut m, &standard(), p, &Limits::nodes(n));
                let st = stats(&m);
                assert!(st.walk >= st.playouts, "{rule:?}");
                if extra(&r, "stop") == Some("nodes") {
                    assert_eq!(r.nodes, n);
                } else {
                    assert_eq!(extra(&r, "stop"), Some("depth"), "{r:?}");
                    assert!(r.nodes <= n);
                }
                assert!(p.legal_moves().contains(r.best_move.unwrap()));
                assert_eq!(r.pv.first(), r.best_move.as_ref());
            }
        }
    }
}

#[test]
fn tiny_limits_fall_back_to_the_first_move() {
    // Without a finished playout the move is the fallback (docs 7.8). A leaf
    // searched in a window (`MCTS_LEAF_WINDOW_CP`) can end on its stand-pat
    // value without a node, so one node may already finish a playout.
    let p = pos(MIDDLEGAME);
    for n in [0u64, 1, 2, 5] {
        for cfg in [test_config(), MctsConfig { leaf_window: 0, ..test_config() }] {
            let mut m = Mcts::with_config(cfg);
            let r = run(&mut m, &standard(), &p, &Limits::nodes(n));
            assert_eq!(r.nodes, n);
            assert!(p.legal_moves().contains(r.best_move.unwrap()));
            assert_eq!(r.pv.first(), r.best_move.as_ref());
            assert!(matches!(r.score, Score::Cp(_)));
            assert_eq!(extra(&r, "style"), Some("off reason=depth"), "fewer than 64 playouts");
            if n == 0 || cfg.leaf_window == 0 {
                assert_eq!(stats(&m).playouts, 0, "{n}");
                assert_eq!(r.pv, vec![r.best_move.unwrap()]);
            }
        }
    }
}

#[test]
fn mates_are_proven_and_reported() {
    let cases = [
        ("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", Score::Mate(1), Some("d1d8")),
        ("k7/8/1K6/8/8/8/8/7R w - - 0 1", Score::Mate(1), Some("h1h8")),
        ("6k1/5ppp/8/8/8/8/5PPP/3R2K1 b - - 0 1", Score::Cp(0), None),
        // Mated next move whatever the reply.
        ("8/8/8/6Q1/8/5K2/7k/8 b - - 0 1", Score::Mate(-1), None),
    ];
    for (fen, score, best) in cases {
        let p = pos(fen);
        let mut m = Mcts::with_config(test_config());
        let r = run(&mut m, &standard(), &p, &Limits::nodes(20_000));
        if score != Score::Cp(0) {
            assert_eq!(r.score, score, "{fen}");
            assert_eq!(extra(&r, "style"), Some("off reason=mate"));
            assert_eq!(extra(&r, "stop"), Some("depth"), "{fen}: a proven root ends the search");
        }
        if let Some(b) = best {
            assert_eq!(r.best_move.unwrap().to_uci(), b);
        }
    }
    // Mates in two of the tactical suite ("mate2 9", "mate2 1"): the proof
    // needs every reply of the opponent.
    for (fen, key) in [
        ("5kr1/3r1pp1/1Q1Pb2p/p1p1P3/7P/P7/N3P1BP/4KRB1 w - - 2 31", "b6b8"),
        ("8/1k3p2/pP6/Rb2b2r/8/1P2Q1Rq/3B2P1/1N4K1 b - - 1 40", "h3h1"),
    ] {
        let p = pos(fen);
        let mut m = Mcts::with_config(test_config());
        let r = run(&mut m, &standard(), &p, &Limits::nodes(50_000));
        assert_eq!((r.score, r.best_move.unwrap().to_uci().as_str()), (Score::Mate(2), key), "{r:?}");
        assert_eq!(r.pv.len(), 3, "the proof is the line");
        assert_eq!(r.score, Score::from_internal(MATE_SCORE - 3));
    }
}

#[test]
fn a_stalemate_is_not_played_when_winning() {
    // White mates with Qb7/Qa7-style moves; Qc7?? and Qb6?? stalemate.
    let p = pos("k7/8/1K6/8/8/8/8/2Q5 w - - 0 1");
    let mut m = Mcts::with_config(test_config());
    let r = run(&mut m, &standard(), &p, &Limits::nodes(20_000));
    let mut after = p.clone();
    after.make_move(r.best_move.unwrap());
    assert!(!(after.legal_moves().is_empty() && !after.in_check()), "stalemated with {:?}", r.best_move);
    assert!(matches!(r.score, Score::Mate(n) if n > 0) || matches!(r.score, Score::Cp(v) if v > 500), "{r:?}");
}

#[test]
fn the_board_follows_every_path() {
    for fen in MIDDLEGAMES {
        for rule in [CountRule::Rewalk, CountRule::LeafOnly] {
            let mut m = Mcts::with_config(MctsConfig { count_rule: rule, ..test_config() });
            run(&mut m, &standard(), &pos(fen), &Limits::nodes(15_000));
            let mut m = Mcts::with_config(MctsConfig { count_rule: rule, ..test_config() });
            run(&mut m, &profile(r#""abilities": {"opening": 1}, "talent": {"pack_level": 2}"#), &pos(fen), &Limits::nodes(15_000));
        }
    }
}

#[test]
fn the_same_input_gives_the_same_output() {
    let noisy = profile(r#""abilities": {"opening": 1, "focus": 3, "mental": 3}, "talent": {"pack_level": 1}"#);
    let p = pos(MIDDLEGAME);
    let mut a = Mcts::new();
    let first = run(&mut a, &noisy, &p, &Limits::nodes(9000));
    let mut b = Mcts::new();
    assert_eq!(run(&mut b, &noisy, &p, &Limits::nodes(9000)), first);
    // After another search and new_game, again the same.
    run(&mut a, &noisy, &pos(KIWIPETE), &Limits::nodes(9000));
    a.new_game();
    assert_eq!(run(&mut a, &noisy, &p, &Limits::nodes(9000)), first);
}

#[test]
fn the_leaf_cache_keeps_the_colours_apart() {
    let mut c = LeafCache::new();
    c.fit(100, 16);
    assert_eq!(c.len(), 200);
    let p = pos(MIDDLEGAME);
    let tw = LeafCache::tag(&p, Color::White);
    let tb = LeafCache::tag(&p, Color::Black);
    assert_ne!(tw, tb);
    c.store(tw, Color::White, 37);
    assert_eq!((c.probe(tw, Color::White), c.probe(tb, Color::Black)), (Some(37), None));
    c.store(tb, Color::Black, -5);
    assert_eq!((c.probe(tw, Color::White), c.probe(tb, Color::Black)), (Some(37), Some(-5)));
    // The 50-move counter is part of the key.
    let q = pos("r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 5 11");
    assert_ne!(LeafCache::tag(&q, Color::White), tw);
    // Both colours together stay within Hash.
    c.fit(1 << 30, 1);
    assert_eq!(c.len(), (1 << 20) / super::leaf::CACHE_ENTRY_BYTES);
    // Searching for White and Black in turn gives each colour the output of
    // a process that searches for that colour alone.
    let white = pos(MIDDLEGAME);
    let black = pos("r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 b - - 4 11");
    let p = standard();
    let lim = Limits::nodes(6000);
    let mut both = Mcts::new();
    let mut only_w = Mcts::new();
    let mut only_b = Mcts::new();
    for _ in 0..2 {
        let w = run(&mut both, &p, &white, &lim);
        let b = run(&mut both, &p, &black, &lim);
        assert_eq!(w, run(&mut only_w, &p, &white, &lim));
        assert_eq!(b, run(&mut only_b, &p, &black, &lim));
    }
}

#[test]
fn book_moves_and_the_referee_leave_the_state_alone() {
    let mut m = Mcts::new();
    let deep = after_moves("e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7");
    let ordinary = profile(r#""abilities": {"opening": 20}, "talent": {"pack_level": 2}"#);
    let r = run(&mut m, &ordinary, &deep, &Limits::nodes(6000));
    assert!(extra(&r, "book").is_none() && extra(&r, "playouts").is_some());
    let before = m.state_digest();
    assert!(m.core.cache.used() > 0);
    let r = run(&mut m, &ordinary, &Position::startpos(), &Limits::nodes(6000));
    assert_eq!((r.nodes, extra(&r, "book").is_some()), (0, true));
    assert!(extra(&r, "playouts").is_none() && extra(&r, "verifynodes").is_none());
    assert_eq!(report::check(&r.extras), Ok(()));
    assert_eq!(m.state_digest(), before);
    let referee = profile(r#""referee": true"#);
    let r = run(&mut m, &referee, &deep, &Limits::nodes(6000));
    assert!(extra(&r, "playouts").is_none() && extra(&r, "style").is_none());
    assert_eq!(m.state_digest(), before);
}

#[test]
fn info_lines_follow_the_vocabulary() {
    let mut m = Mcts::new();
    let r = run(&mut m, &standard(), &pos(MIDDLEGAME), &Limits::nodes(8000));
    let keys: Vec<&str> = r.extras.iter().map(|(k, _)| k.as_str()).collect();
    assert_eq!(keys, ["family", "stop", "style", "playouts", "qnodes", "stylenodes"]);
    assert_eq!(extra(&r, "stylenodes"), Some("0"));
    assert_eq!(report::check(&r.extras), Ok(()));
    let packed = profile(r#""abilities": {"opening": 1}, "talent": {"pack_level": 3}"#);
    let r = run(&mut m, &packed, &pos(MIDDLEGAME), &Limits::nodes(8000));
    let keys: Vec<&str> = r.extras.iter().map(|(k, _)| k.as_str()).collect();
    assert_eq!(keys, ["family", "stop", "style", "playouts", "verifynodes", "qnodes", "stylenodes"]);
    assert_eq!(report::check(&r.extras), Ok(()));
}

#[test]
fn reported_scores_stay_in_the_evaluation_range() {
    // A queen up: Q values near the top of the scale.
    let p = pos("4k3/8/8/8/8/8/2QQ4/4K3 w - - 0 1");
    let mut m = Mcts::new();
    let r = run(&mut m, &profile(r#""abilities": {"opening": 1, "focus": 1}"#), &p, &Limits::nodes(3000));
    match r.score {
        Score::Cp(v) => assert!(v > 500 && v <= crate::eval::EVAL_LIMIT, "{v}"),
        Score::Mate(n) => assert!(n > 0),
    }
}

// ----- memory --------------------------------------------------------------------------

#[test]
fn the_tree_stays_within_its_limits() {
    // Memory 1 at B = 2000: table_entries = 31 -> node cap 248.
    let p = pos(MIDDLEGAME);
    let low = profile(r#""abilities": {"opening": 1, "memory": 1}"#);
    let mut m = Mcts::new();
    let r = run(&mut m, &low, &p, &Limits::nodes(60_000));
    let st = stats(&m);
    let cap = MCTS_TREE_NODES_PER_ENTRY * table_entries(1, 2000, 16);
    assert_eq!(r.nodes, 60_000);
    assert!(st.tree_nodes <= cap && st.tree_full, "{} > {cap}", st.tree_nodes);
    assert_eq!(extra(&r, "playouts").unwrap().split("treefull=").nth(1), Some("1"));
    // Full trees are deterministic too.
    let mut again = Mcts::new();
    assert_eq!(run(&mut again, &low, &p, &Limits::nodes(60_000)), r);
    let high = profile(r#""abilities": {"opening": 1, "memory": 20}"#);
    let mut m = Mcts::new();
    run(&mut m, &high, &p, &Limits::nodes(60_000));
    assert!(stats(&m).tree_nodes <= MCTS_TREE_NODES_PER_ENTRY * table_entries(20, 2000, 16));
}

#[test]
fn the_store_rule_counts_entries() {
    let mut t = Tree::new();
    t.set_limits(3, 48 * 2 + 8 * 4, false);
    assert_eq!(t.store_rule(4), Store::Full);
    t.push(Node::ROOT, &[(Move(1), 500), (Move(2), 500)], &[]);
    assert_eq!(t.bytes(), 48 + 16);
    assert_eq!(t.store_rule(2), Store::Full);
    assert_eq!(t.store_rule(3), Store::NodeOnly);
    t.push(Node::ROOT, &[], &[]);
    assert_eq!(t.store_rule(0), Store::Nothing, "bytes");
    t.set_limits(2, 1 << 20, false);
    assert_eq!(t.store_rule(0), Store::Nothing, "nodes");
    let mut t = Tree::new();
    t.set_limits(10, 1 << 20, true);
    t.push(Node::ROOT, &[(Move(1), 500)], &[7]);
    assert_eq!((t.bytes(), t.init_q.clone()), (48 + 12, vec![7]));
    assert_eq!(t.stubs[0].node, NONE);
}

// ----- the family pack ------------------------------------------------------------------

#[test]
fn verification_depths_follow_the_table() {
    let row = |l| (0..9).map(|p| verify_depth(l, p)).collect::<Vec<_>>();
    assert_eq!(row(0), [0; 9]);
    assert_eq!(row(1), [1, 1, 1, 0, 0, 0, 0, 0, 0]);
    assert_eq!(row(2), [2, 2, 2, 1, 1, 1, 1, 0, 0]);
    assert_eq!(row(3), [3, 3, 2, 2, 2, 1, 1, 1, 1]);
}

#[test]
fn the_tree_verification_room_keeps_the_share() {
    use super::pack::{verify_room, MCTS_VERIFY_SHARE_CAP};
    assert_eq!(MCTS_VERIFY_SHARE_CAP, 500);
    assert_eq!(verify_room(0, 0), 0);
    assert_eq!(verify_room(5000, 0), 5000);
    assert_eq!(verify_room(10_000, 5000), 0);
    assert_eq!(verify_room(10_000, 6000), 0);
    assert_eq!(verify_room(10_000, 2000), 6000);
    assert_eq!(verify_room(u64::MAX, 0), u64::MAX);
    // Using the whole room keeps the share at the cap, never above it.
    for (n, t) in [(1u64, 0u64), (777, 100), (20_000, 9_999), (123_456, 1_000)] {
        let x = verify_room(n, t);
        assert!((t + x) * 1000 <= MCTS_VERIFY_SHARE_CAP * (n + x), "{n} {t}");
        assert!((t + x + 1) * 1000 > MCTS_VERIFY_SHARE_CAP * (n + x + 1) || t * 1000 > MCTS_VERIFY_SHARE_CAP * n, "{n} {t}");
    }
}

#[test]
fn the_root_verification_stays_within_its_share() {
    let packed = profile(r#""abilities": {"opening": 1}, "talent": {"pack_level": 3}"#);
    for fen in MIDDLEGAMES {
        let mut m = Mcts::with_config(test_config());
        let r = run(&mut m, &packed, &pos(fen), &Limits::nodes(40_000));
        let st = stats(&m);
        assert_eq!(r.nodes, 40_000);
        assert!(st.root_verify <= 40_000 * MCTS_ROOT_VERIFY_SHARE / 1000, "{fen}: {}", st.root_verify);
        assert!(st.tree_verify <= 20_000, "{fen}: {}", st.tree_verify);
        println!("{fen}: playouts {} root {} tree {} lowered {} rootverify {}", st.playouts, st.root_verify, st.tree_verify, st.verify_lowered, st.rootverify);
        assert!(st.playouts >= 64, "{fen}: {} playouts", st.playouts);
        assert!(st.rootverify >= 1, "{fen}");
        assert_eq!(r.nodes, st.walk + st.leaf_q + st.verify);
        assert_eq!(st.verify, st.root_verify + st.tree_verify);
        let line = extra(&r, "verifynodes").unwrap();
        assert_eq!(line, format!("{} rootverify={}", st.verify, st.rootverify));
    }
    // Kiwipete: not even the depth-1 round fits in the share; the tree
    // verification still keeps to half of the move's nodes.
    let mut m = Mcts::with_config(test_config());
    let r = run(&mut m, &packed, &pos(KIWIPETE), &Limits::nodes(40_000));
    let st = stats(&m);
    assert_eq!((r.nodes, st.rootverify), (40_000, 0));
    assert!(st.root_verify <= 10_000 && st.playouts >= 64);
    assert!(st.tree_verify <= 20_000, "{}", st.tree_verify);
    // A share too small for a whole round: nothing is put in, and the
    // playouts start from scratch.
    let mut m = Mcts::with_config(test_config());
    let r = run(&mut m, &packed, &pos(KIWIPETE), &Limits::nodes(100));
    let st = stats(&m);
    assert_eq!((st.rootverify, r.nodes), (0, 100));
    assert!(st.root_verify <= 25);
    // Without a node limit the root is verified to the full depth.
    let mut m = Mcts::with_config(test_config());
    run(&mut m, &packed, &pos(MIDDLEGAME), &Limits::depth(2));
    assert_eq!(stats(&m).rootverify, 4);
}

#[test]
fn pack_one_marks_tactical_mistakes_as_refuted() {
    let packed = profile(r#""abilities": {"opening": 1}, "talent": {"pack_level": 1}"#);
    let mut refuted = 0;
    for fen in MIDDLEGAMES {
        let mut m = Mcts::with_config(test_config());
        run(&mut m, &packed, &pos(fen), &Limits::nodes(20_000));
        let t = &m.core.tree;
        for n in t.nodes.iter().filter(|n| n.refuted) {
            refuted += 1;
            // Only verified plies (level 1: children of positions at ply 2
            // or less) are refuted, and a refuted child is never preferred
            // to its best visited sibling.
            assert!(n.ply <= 3, "ply {}", n.ply);
            let parent = &t.nodes[n.parent as usize];
            let best = t
                .stub_range(n.parent)
                .filter(|&i| t.stubs[i].has_node())
                .map(|i| t.nodes[t.stubs[i].node as usize].visits)
                .max()
                .unwrap();
            assert!(n.visits <= best && parent.visits > 0);
        }
    }
    assert!(refuted > 0, "no child was refuted");
    // Without the pack nothing is verified.
    let mut m = Mcts::with_config(test_config());
    run(&mut m, &standard(), &pos(MIDDLEGAME), &Limits::nodes(20_000));
    assert!(m.core.tree.nodes.iter().all(|n| !n.refuted));
}

#[test]
fn tree_reuse_keeps_the_reply_and_drops_a_broken_game() {
    let cfg = MctsConfig { tree_reuse: true, use_cache: false, ..test_config() };
    let p = standard();
    let start = after_moves("e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6");
    let mut m = Mcts::with_config(cfg);
    let first = run(&mut m, &p, &start, &Limits::nodes(20_000));
    assert_eq!(stats(&m).kept, 0);
    // Without reuse the first move is the same.
    let mut plain = Mcts::with_config(MctsConfig { use_cache: false, ..test_config() });
    assert_eq!(run(&mut plain, &p, &start, &Limits::nodes(20_000)), first);
    // The game goes on with the expected reply: its subtree is kept.
    let mut next = start.clone();
    next.make_move(first.pv[0]);
    next.make_move(first.pv[1]);
    let r = run(&mut m, &p, &next, &Limits::nodes(20_000));
    let kept = stats(&m).kept;
    assert!(kept > 1, "{kept}");
    assert_eq!(r.nodes, 20_000);
    assert!(next.legal_moves().contains(r.best_move.unwrap()));
    assert_eq!(m.core.tree.nodes[0].ply, 0);
    assert!(m.core.tree.nodes.iter().skip(1).all(|n| n.ply >= 1));
    // Another line (not a continuation): the tree is dropped, and the move
    // is that of a fresh search.
    let mut other = start.clone();
    other.make_move(first.pv[0]);
    let reply = other.legal_moves().as_slice().iter().copied().find(|&mv| mv != first.pv[1]).unwrap();
    other.make_move(reply);
    let mut probe = m.core.tree.clone();
    let r = run(&mut m, &p, &other, &Limits::nodes(20_000));
    assert_eq!(stats(&m).kept, 0);
    let mut fresh = Mcts::with_config(cfg);
    assert_eq!(run(&mut fresh, &p, &other, &Limits::nodes(20_000)), r);
    // A shorter history does not continue the game either.
    assert_eq!(run(&mut m, &p, &start, &Limits::nodes(5000)).nodes, 5000);
    assert_eq!(stats(&m).kept, 0);
    // Keeping a subtree (a grandchild of the root) copies it depth first
    // in stub order, two plies up.
    let child = probe.stubs[probe.stub_range(0).start].node;
    assert!(child != NONE && child != FULL);
    let kept_root = probe.stub_range(child).map(|i| probe.stubs[i].node).find(|&n| n != NONE && n != FULL).unwrap();
    assert_eq!(probe.nodes[kept_root as usize].ply, 2);
    if probe.nodes[kept_root as usize].state == State::Expanded {
        let size = {
            let mut count = 0;
            let mut todo = vec![kept_root];
            while let Some(n) = todo.pop() {
                count += 1;
                for i in probe.stub_range(n) {
                    if probe.stubs[i].has_node() {
                        todo.push(probe.stubs[i].node);
                    }
                }
            }
            count
        };
        probe.keep_subtree(kept_root);
        assert_eq!(probe.nodes.len(), size);
        assert!(size > 1);
        assert_eq!((probe.nodes[0].ply, probe.nodes[0].parent, probe.nodes[0].mv), (0, NONE, Move::NULL));
        for (i, n) in probe.nodes.iter().enumerate().skip(1) {
            assert!((n.parent as usize) < i, "parents come first");
            let parent = &probe.nodes[n.parent as usize];
            assert!(probe.stub_range(n.parent).any(|j| probe.stubs[j].node == i as u32 && probe.stubs[j].mv == n.mv));
            assert_eq!(n.ply, parent.ply + 1);
        }
    }
}

#[test]
fn expand_eval_enters_the_first_children_and_counts_them() {
    let cfg = MctsConfig { expand_eval: true, ..test_config() };
    let mut m = Mcts::with_config(cfg);
    let r = run(&mut m, &standard(), &pos(MIDDLEGAME), &Limits::nodes(8000));
    let st = stats(&m);
    assert_eq!(r.nodes, 8000);
    assert_eq!(r.nodes, st.walk + st.leaf_q + st.verify);
    let t = &m.core.tree;
    assert_eq!(t.init_q.len(), t.stubs.len());
    assert!(t.init_q.iter().any(|&q| q != super::tree::NO_INIT));
    assert_eq!(st.tree_bytes, 48 * t.nodes.len() as u64 + 12 * t.stubs.len() as u64);
    let mut plain = Mcts::with_config(test_config());
    assert_ne!(run(&mut plain, &standard(), &pos(MIDDLEGAME), &Limits::nodes(8000)), r);
    assert!(stats(&plain).walk < st.walk);
}

/// The redesign levers (reports/m3-decisions.md 4): every node is still a
/// walk, leaf or verification node, the search is exactly reproducible,
/// and the cheaper leaves (W, C) give more playouts for the same nodes.
#[test]
fn redesign_levers_keep_the_node_formula_and_reproduce() {
    let plain_cfg = MctsConfig { prior_rule: 0, leaf_window: 0, ..test_config() };
    let mut plain = Mcts::with_config(plain_cfg);
    run(&mut plain, &standard(), &pos(MIDDLEGAME), &Limits::nodes(20_000));
    let base = stats(&plain).playouts;
    let levers = [
        ("W", MctsConfig { leaf_window: 100, ..plain_cfg }, true),
        ("C", MctsConfig { leaf_see: true, ..plain_cfg }, true),
        ("P", MctsConfig { prior_rule: 1, ..plain_cfg }, false),
        ("R1", MctsConfig { leaf_ply: true, ..plain_cfg }, false),
        ("R1 depth", MctsConfig { leaf_depth: 1, ..plain_cfg }, false),
        ("qprior", MctsConfig { qprior: 6, expand_eval: true, ..plain_cfg }, false),
    ];
    for (name, cfg, cheaper) in levers {
        let mut m = Mcts::with_config(cfg);
        let r = run(&mut m, &standard(), &pos(MIDDLEGAME), &Limits::nodes(20_000));
        let st = stats(&m);
        assert_eq!(r.nodes, 20_000, "{name}");
        assert_eq!(r.nodes, st.walk + st.leaf_q + st.verify, "{name}");
        assert!(st.playouts > 0, "{name}");
        if cheaper {
            assert!(st.playouts > base, "{name}: {} playouts, plain {base}", st.playouts);
        }
        let mut again = Mcts::with_config(cfg);
        assert_eq!(run(&mut again, &standard(), &pos(MIDDLEGAME), &Limits::nodes(20_000)), r, "{name}");
    }
}

#[test]
fn the_reported_score_follows_the_table() {
    // The table maps the score; the move and its line stay those of the
    // plain report.
    let mut on = Mcts::with_config(test_config());
    let mut off = Mcts::with_config(MctsConfig { report_table: false, ..test_config() });
    for fen in [MIDDLEGAME, "8/8/4k3/6K1/8/6R1/8/8 w - - 0 1"] {
        let a = run(&mut on, &standard(), &pos(fen), &Limits::nodes(6000));
        let b = run(&mut off, &standard(), &pos(fen), &Limits::nodes(6000));
        assert_eq!((a.best_move, &a.pv), (b.best_move, &b.pv), "{fen}");
        match (a.score, b.score) {
            (Score::Cp(x), Score::Cp(y)) => assert_eq!(x, super::report::report_cp(y), "{fen}"),
            (x, y) => assert_eq!(x, y, "{fen}"),
        }
    }
}

#[test]
fn draws_by_the_rules_are_reported_with_the_draw_value() {
    // A root move that ends the game in a draw by the rules has an exact
    // value; it is reported as `DrawScore` (not through the table), as in
    // every other family. tools/m3_search_checks.py draws checks the same.
    let quiet = profile(r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#);
    let go = |p: &Position, draw_score: i32, nodes: u64| {
        let mut m = Mcts::with_config(test_config());
        let options = EngineOptions { draw_score, ..options() };
        let limits = Limits::nodes(nodes);
        let request = SearchRequest { position: p, limits: &limits, profile: &quiet, options: &options };
        m.search(&request, &mut SilentMonitor)
    };
    for ds in [0, 60, -60, 150] {
        let r = go(&pos("8/8/4k3/8/8/4K3/8/8 w - - 0 1"), ds, 5000);
        assert_eq!(r.score, Score::Cp(ds), "bare kings, DrawScore {ds}");
    }
    // The losing side at half-move 99: every move draws.
    let r = go(&pos("8/8/8/4k3/8/8/8/K2Q4 b - - 99 120"), 40, 20_000);
    assert_eq!(r.score, Score::Cp(40));
    // Black takes the third repetition with a draw value of +150.
    let rep = after_moves("g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1");
    let r = go(&rep, 150, 20_000);
    assert_eq!((r.best_move.map(Move::to_uci), r.score), (Some("f6g8".to_string()), Score::Cp(150)));
    assert_ne!(super::report::report_cp(150), 150, "the table would change the draw value");
}

/// Diagnostic (run with `--ignored --nocapture`): the root statistics of a
/// search.
#[test]
#[ignore]
fn dump_root_statistics() {
    let fen = std::env::var("MCTS_FEN").unwrap_or_else(|_| MIDDLEGAME.to_string());
    let nodes: u64 = std::env::var("MCTS_NODES").ok().and_then(|v| v.parse().ok()).unwrap_or(20_000);
    let p = pos(&fen);
    let mut m = Mcts::new();
    let r = run(&mut m, &standard(), &p, &Limits::nodes(nodes));
    println!("{:?} {:?} {:?}", r.best_move, r.score, r.extras);
    let t = &m.core.tree;
    for i in t.stub_range(0) {
        let st = t.stubs[i];
        if st.has_node() {
            let c = &t.nodes[st.node as usize];
            println!(
                "{:6} prior {:4} visits {:6} V {:8} cp {:6} {:?} opened {}/{}",
                st.mv.to_uci(),
                st.prior,
                c.visits,
                c.value,
                crate::family::common::scale::q_to_cp(c.value),
                c.state,
                c.opened,
                c.stub_len
            );
        } else {
            println!("{:6} prior {:4} -", st.mv.to_uci(), st.prior);
        }
    }
    let _ = Q_PROVEN;
}
