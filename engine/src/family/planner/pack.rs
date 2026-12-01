//! The family pack of the planner family (docs/m3-families.md 8.8):
//! "search without the plan bonus as well, to see whether the plan is
//! wrong, and read the opponent's plan".
//!
//! | level | adds                                                           |
//! |-------|----------------------------------------------------------------|
//! | 1     | the plan check: the plan search B gets `1000 - 125` permille of |
//! |       | the allowance; after the personality choice a search A without |
//! |       | plan (plain evaluation and ordering, no root bonus, its own    |
//! |       | table, no candidate pass) spends every node that is left. When |
//! |       | the chosen move b scores more than 60 cp below A's best m in   |
//! |       | the deepest iteration A completed, m is played and the plan is |
//! |       | banned for `PLAN_BAN_MOVES` own moves; not when b is a mate B  |
//! |       | found, or B scored m more than `PLAN_MAX_BIAS_CP` below b      |
//! | 2     | + the opponent's plan, chosen by the same rules; 500 permille  |
//! |       | of its progress is taken off the planner's evaluation; margin  |
//! |       | 50 cp                                                          |
//! | 3     | margin 40 cp, the opponent's term in full, plans reviewed      |
//! |       | every 2 own moves                                              |
//!
//! The check share is 125 permille at every level (reports/m3-decisions.md
//! decision 11, 2026-12-01; 250, 250 and 333 permille before).
//!
//! The check runs only where the plan entered B's decision
//! (`PLAN_CHECK_NARROW`, reports/m3-decisions.md decision 11 (b)): when B
//! reaches its cap, its best root move so far got the root bonus and its
//! score is below `PLAN_CHECK_DECIDED_CP` (1000) either way. Otherwise B
//! goes on to the whole allowance (`PlannerTree::extend_node_limit`, the
//! search continues as if it had never been capped) and there is no check.
//! With a wall clock (no node cap) the same test is made on B's result.
//!
//! No check runs (and B keeps the whole allowance) for book moves, the
//! referee, a single legal move and a move without a plan; all four are
//! known before the search. A is the alpha-beta normal search (`CheckTree`
//! is `AlphaBetaTree` without the pack, plus a record of every completed
//! iteration), with the player's noise. Its node count continues B's, so
//! the node limit and the polls every 1024 nodes refer to the whole move.

use crate::family::alphabeta::search::{IterNext, Searcher, TreePolicy, INFINITY};
use crate::family::common::driver::{Override, StopReason};
use crate::family::MATE_BOUND;
use crate::tuning::{self, Knob};
use crate::types::{Move, Square};

/// Permille of the allowance the check gets (B the rest), by pack level:
/// 1/8 at every level (decision 11, 2026-12-01: packs 1, 2 and 3 at 125
/// met the line of the decisions memo over all games against pack 0, pack
/// 3 narrowly, reports/m3-planner.md 13; 250, 250 and 333 before).
pub const PLAN_CHECK_SHARE_PERMILLE: [u64; 4] = [0, 125, 125, 125];
/// The chosen move is wrong when A scores it more than this below A's
/// best (centipawns), by pack level.
pub const PLAN_WRONG_MARGIN_CP: [i32; 4] = [0, 60, 50, 40];
/// Own moves an overruled plan is not chosen again: 1, the next own move
/// (4 before reports/m3-decisions.md, decision 11 (b); 0 and 1 were
/// screened with the narrowed check, 1 did better).
pub const PLAN_BAN_MOVES: u32 = 1;
/// The check runs only on moves where the plan entered the plan search's
/// decision (`search::plan_decided`); on the other moves the plan search
/// keeps the check's share (reports/m3-decisions.md, decision 11 (b)).
/// False: the check of every move with a plan (the first design).
pub const PLAN_CHECK_NARROW: bool = true;
/// Weight of the opponent's plan term (permille), by pack level.
pub const PLAN_OPP_PERMILLE: [i32; 4] = [0, 0, 500, 1000];

/// Node cap of the plan search B when the check follows.
pub fn plan_search_cap(allowance: u64, pack_level: u8) -> u64 {
    let level = pack_level.min(3) as usize;
    let share = tuning::value_at(Knob::PlCheckShare, level, PLAN_CHECK_SHARE_PERMILLE[level] as i64) as u128;
    (allowance as u128 * (1000 - share) / 1000) as u64
}

/// The last completed iteration of the check search A.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct CheckRecord {
    /// Depth of the iteration (0: none completed).
    pub depth: u32,
    /// Its best move, score and line.
    pub best: Option<(Move, i32, Vec<Move>)>,
    /// Every root move with its score of that iteration (exact for the
    /// best move, an upper bound for a move that failed low).
    pub roots: Vec<(Move, i32)>,
}

/// The tree of the check search A: the alpha-beta normal search, which
/// records every completed iteration.
pub struct CheckTree<'r> {
    pub record: &'r mut CheckRecord,
}

impl TreePolicy for CheckTree<'_> {
    #[inline]
    fn node(
        s: &mut Searcher<'_, Self>,
        depth: i32,
        ply: usize,
        alpha: i32,
        beta: i32,
        is_pv: bool,
        can_null: bool,
        last_to: Square,
    ) -> i32 {
        s.negamax(depth, ply, alpha, beta, is_pv, can_null, last_to)
    }

    #[inline]
    fn static_eval(s: &mut Searcher<'_, Self>) -> i32 {
        s.noisy_eval()
    }

    fn after_iteration(s: &mut Searcher<'_, Self>, depth: u32, _score: i32) -> IterNext {
        let roots: Vec<(Move, i32)> = s.root_moves.iter().map(|r| (r.mv, r.score)).collect();
        let best = s.best.clone();
        let record = &mut *s.tree.record;
        record.depth = depth;
        record.best = best;
        record.roots = roots;
        IterNext::Deeper
    }
}

/// What the check decided.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Verdict {
    /// A's best move replaces the chosen one.
    pub change: Option<Override>,
    pub stop: StopReason,
}

/// The most the plan can move B's preference between two root moves: the
/// plan term at both ends (`PLAN_TERM_CAP` each way, times the plan weight
/// when it is above 1000 permille) and the root bonus.
/// When B prefers the chosen move to A's best by more than this, the plan
/// cannot explain it: B, the deeper search, saw something A did not.
pub const PLAN_MAX_BIAS_CP: i32 = bias_bound(crate::eval::plan::PLAN_EVAL_PERMILLE, super::search::PLAN_ROOT_BONUS_CP);

/// The bound for plan weight `permille` (below 1000 counted as 1000) and
/// root bonus `bonus`.
const fn bias_bound(permille: i32, bonus: i32) -> i32 {
    let permille = if permille > 1000 { permille } else { 1000 };
    2 * crate::eval::plan::PLAN_TERM_CAP * permille / 1000 + bonus
}

/// `PLAN_MAX_BIAS_CP` for the plan weight and root bonus in use: the same
/// constant in league builds; screening builds follow the knobs
/// `planner.eval_permille` (above 1000 the term reaches further) and
/// `planner.root_bonus`.
pub fn max_bias_cp() -> i32 {
    let permille = tuning::value(Knob::PlEvalPermille, crate::eval::plan::PLAN_EVAL_PERMILLE as i64) as i32;
    let bonus = tuning::value(Knob::PlRootBonus, super::search::PLAN_ROOT_BONUS_CP as i64) as i32;
    bias_bound(permille, bonus)
}

/// The decision on the chosen move `chosen` (score `chosen_score` in the
/// plan search B) from the record of A (see the module documentation):
/// `Some` with A's best move m when `chosen` scores more than `margin`
/// below it in A's deepest completed iteration. Two exceptions, both
/// because A is shallower than B:
///
/// * a mate that B found for the player is never overruled (A cannot see
///   it, and a mate does not depend on the plan);
/// * m is not played when B scored it (`best_in_b`, B's latest score of
///   m, an upper bound when m failed low; `None`: B has none) more than
///   `PLAN_MAX_BIAS_CP` below `chosen_score`, for example a move B saw
///   being mated.
pub fn judge(
    record: &CheckRecord,
    chosen: Move,
    chosen_score: i32,
    best_in_b: Option<i32>,
    margin: i32,
) -> Option<Override> {
    let (best, best_score, line) = record.best.as_ref()?;
    if record.depth == 0 || *best == chosen || chosen_score > MATE_BOUND {
        return None;
    }
    let refuted_by_b = best_in_b.is_none_or(|b| b < chosen_score.saturating_sub(max_bias_cp()));
    if refuted_by_b {
        return None;
    }
    let score = record.roots.iter().find(|(m, _)| *m == chosen).map_or(-INFINITY, |&(_, s)| s);
    if score == -INFINITY {
        // Not one of A's root moves (cannot happen: both searches have the
        // same root): nothing to compare.
        return None;
    }
    (score < best_score.saturating_sub(margin)).then(|| Override { mv: *best, score: *best_score, pv: line.clone() })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::position::Position;

    #[test]
    fn the_cap_leaves_the_check_its_share() {
        assert_eq!(plan_search_cap(20_000, 1), 17_500);
        assert_eq!(plan_search_cap(20_000, 2), 17_500);
        assert_eq!(plan_search_cap(20_000, 3), 17_500);
        assert_eq!(plan_search_cap(0, 1), 0);
        assert_eq!(plan_search_cap(1, 1), 0);
        assert_eq!(plan_search_cap(u64::MAX, 3), (u64::MAX as u128 * 875 / 1000) as u64);
        for l in 1..3 {
            assert!(PLAN_CHECK_SHARE_PERMILLE[l + 1] >= PLAN_CHECK_SHARE_PERMILLE[l]);
            assert!(PLAN_WRONG_MARGIN_CP[l + 1] < PLAN_WRONG_MARGIN_CP[l]);
            assert!(PLAN_OPP_PERMILLE[l + 1] >= PLAN_OPP_PERMILLE[l]);
        }
    }

    #[test]
    fn judge_overrules_only_a_clearly_worse_move() {
        let pos = Position::startpos();
        let mv = |s: &str| pos.parse_uci_move(s).unwrap();
        let record = CheckRecord {
            depth: 4,
            best: Some((mv("e2e4"), 40, vec![mv("e2e4"), mv("g1f3")])),
            roots: vec![(mv("e2e4"), 40), (mv("d2d4"), -15), (mv("a2a3"), -25)],
        };
        let b = Some(20);
        assert_eq!(judge(&record, mv("e2e4"), 40, b, 60), None);
        assert_eq!(judge(&record, mv("d2d4"), 30, b, 60), None);
        let o = judge(&record, mv("a2a3"), 30, b, 60).expect("a2a3 is 65 cp worse");
        assert_eq!((o.mv, o.score, o.pv.len()), (mv("e2e4"), 40, 2));
        assert!(judge(&record, mv("d2d4"), 30, b, 50).is_some());
        // Nothing completed: no judgement.
        assert_eq!(judge(&CheckRecord::default(), mv("a2a3"), 30, b, 60), None);
        // A move A did not search is not judged.
        assert_eq!(judge(&record, mv("h2h4"), 30, b, 0), None);
    }

    #[test]
    fn judge_keeps_the_choice_when_b_refuted_the_alternative() {
        // Regression (reports/m3-verification.md): A (shallower) prefers a
        // move that B saw being mated, or scored far below its choice.
        let pos = Position::startpos();
        let mv = |s: &str| pos.parse_uci_move(s).unwrap();
        let record = CheckRecord {
            depth: 3,
            best: Some((mv("e2e4"), -70, vec![mv("e2e4")])),
            roots: vec![(mv("e2e4"), -70), (mv("a2a3"), -446)],
        };
        // The plan term at both ends (3 x 120 each way) and the root bonus.
        assert_eq!(PLAN_MAX_BIAS_CP, 770);
        assert_eq!(bias_bound(1000, 20), 260);
        assert_eq!(bias_bound(500, 20), 260);
        // Without screening knobs the run-time bound is the constant.
        assert_eq!(max_bias_cp(), PLAN_MAX_BIAS_CP);
        assert!(judge(&record, mv("a2a3"), -518, Some(-518 - 770), 60).is_some());
        assert_eq!(judge(&record, mv("a2a3"), -518, Some(-518 - 771), 60), None);
        assert_eq!(judge(&record, mv("a2a3"), -518, Some(-crate::family::MATE_SCORE + 4), 60), None);
        assert_eq!(judge(&record, mv("a2a3"), -518, None, 60), None);
    }

    #[test]
    fn judge_never_overrules_a_mate_of_the_plan_search() {
        // Regression (reports/m3-verification.md): B found a mate in 2 that
        // the shallower A does not see.
        let pos = Position::startpos();
        let mv = |s: &str| pos.parse_uci_move(s).unwrap();
        let record = CheckRecord {
            depth: 3,
            best: Some((mv("e2e4"), 2200, vec![mv("e2e4")])),
            roots: vec![(mv("e2e4"), 2200), (mv("a2a3"), 300)],
        };
        assert!(judge(&record, mv("a2a3"), 300, Some(250), 60).is_some());
        assert_eq!(judge(&record, mv("a2a3"), MATE_BOUND + 1, Some(2000), 60), None);
        assert_eq!(judge(&record, mv("a2a3"), crate::family::MATE_SCORE - 3, Some(2000), 60), None);
        // B's move being mated is judged as usual.
        assert!(judge(&record, mv("a2a3"), -crate::family::MATE_SCORE + 4, Some(-50), 60).is_some());
    }
}
