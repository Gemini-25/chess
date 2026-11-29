//! The family pack of the human family (docs/m3-families.md 5.8).
//!
//! | level | adds                                                           |
//! |-------|----------------------------------------------------------------|
//! | 1     | the check: the main search gets `1000 - 125` permille of the   |
//! |       | allowance; after the personality choice the chosen move is     |
//! |       | searched against every reply of the opponent with the rest     |
//! | 2     | + re-look at dropped moves (root and inner, `search`); check   |
//! |       | share 167 permille                                             |
//! | 3     | check depth offset 1, up to 4 demoted moves, every dropped     |
//! |       | root move re-looked, 4 inner, K + 2 from depth 4; share 200    |
//!
//! The check (`run_check`), with `c` the move the personality chose, `s(x)`
//! the score of root move `x` (the chosen score for `c`, the score of the
//! last completed iteration for the others) and `D` the completed depth:
//!
//! ```text
//! d0 = max(1, D - offset); order = c, then the other root moves by score
//! x = c, d = start(x)       start(x): d0, or the length in plies of a mate
//!                           that s(x) announces for the player, if longer
//! loop: search x to depth d, every reply looked at (whole window)
//!       unfinished (node limit)          -> stop
//!       v < s(x) - 50: demote x; next move x' of the order at start(x')
//!       else:          x passes at d; d += 1 (the same move once deeper)
//!       d beyond the cap                 -> stop (no node limit: D)
//! ```
//!
//! When `HUM_CHECK_MAX_MOVES` moves are demoted (or the order runs out),
//! the move with the best check score so far is settled on and its check
//! is deepened, without further demotion, until the nodes run out: so the
//! check always spends every node that is left (docs 3.5), and a demoted
//! move is replaced only by a move that was checked itself.
//!
//! The move played: `c` unless it was demoted; otherwise the move the
//! check ended on when it passed at least once, else the checked move with
//! the best check score (ties: earlier in the order). A replaced move
//! reports its check score and line (`Override`).
//!
//! The pack never uses the alpha-beta pack's pruning (`PackFeatures::NONE`).

use crate::family::common::driver::{Override, StopReason};
use crate::family::{MATE_BOUND, MATE_SCORE};
use crate::types::Move;

use super::search::HumanTree;
use crate::family::alphabeta::search::Searcher;

/// Permille of the allowance the check gets (the main search the rest),
/// by pack level.
pub const HUM_CHECK_SHARE_PERMILLE: [u64; 4] = [0, 125, 167, 200];
/// `d0 = D - offset`, by pack level.
pub const HUM_CHECK_DEPTH_OFFSET: [i32; 4] = [0, 2, 2, 1];
/// Demoted moves after which the check settles, by pack level.
pub const HUM_CHECK_MAX_MOVES: [usize; 4] = [0, 2, 2, 4];
/// A move fails its check when the check score is more than this below
/// its own score.
pub const HUM_CHECK_MARGIN_CP: i32 = 50;

/// What the check starts from.
pub struct CheckInput<'c> {
    /// The move the personality chose and its score.
    pub chosen: Move,
    pub chosen_score: i32,
    /// Root moves with their scores of the last completed iteration, in
    /// root order (with `-INFINITY` scores when no iteration completed).
    pub roots: &'c [(Move, i32)],
    /// Completed depth of the main search.
    pub completed: u32,
    pub pack_level: u8,
    /// Deepest check depth (`MAX_PLY - 2` with a node limit, else `D`).
    pub cap: i32,
}

/// What the check did.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CheckOutcome {
    /// The move that replaces the chosen one, when it was demoted.
    pub change: Option<Override>,
    /// The first demoted move (the chosen one), if any.
    pub first_demoted: Option<Move>,
    /// Deepest completed check of the played move without demotion (0:
    /// none).
    pub depth: u32,
    pub stop: StopReason,
}

/// The check order: the chosen move, then the other root moves by score
/// (ties: root order). Each with its own score `s(x)`.
pub fn check_order(chosen: Move, chosen_score: i32, roots: &[(Move, i32)]) -> Vec<(Move, i32)> {
    let mut rest: Vec<(usize, Move, i32)> =
        roots.iter().enumerate().filter(|(_, r)| r.0 != chosen).map(|(i, r)| (i, r.0, r.1)).collect();
    rest.sort_by(|a, b| b.2.cmp(&a.2).then(a.0.cmp(&b.0)));
    let mut order = vec![(chosen, chosen_score)];
    order.extend(rest.into_iter().map(|(_, m, s)| (m, s)));
    order
}

/// First check depth of a move with root score `score`: `d0`, but for a
/// mate the main search found for the player the mate's length in plies.
/// A shallower check cannot see the mate and would demote it (design 5.8:
/// moves with a mate are checked "with the mate score as is"); a check of
/// that depth confirms the mate or shows that the selective main search
/// missed a defence.
pub fn start_depth(d0: i32, score: i32) -> i32 {
    if score > MATE_BOUND {
        d0.max(MATE_SCORE - score)
    } else {
        d0
    }
}

/// Index of the checked move with the best check score (ties: earlier).
fn best_checked(checked: &[Option<(i32, Vec<Move>, i32)>]) -> Option<usize> {
    let mut top: Option<usize> = None;
    for (i, c) in checked.iter().enumerate() {
        if let Some((v, _, _)) = c {
            if top.is_none_or(|t| checked[t].as_ref().is_some_and(|b| *v > b.0)) {
                top = Some(i);
            }
        }
    }
    top
}

impl Searcher<'_, HumanTree<'_>> {
    /// Runs the check (see the module documentation) on a searcher whose
    /// root holds every root move of `input.roots`.
    pub(crate) fn run_check(&mut self, input: &CheckInput<'_>) -> CheckOutcome {
        let level = input.pack_level.min(3) as usize;
        let order = check_order(input.chosen, input.chosen_score, input.roots);
        let index_of: Vec<Option<usize>> =
            order.iter().map(|(m, _)| self.root_moves.iter().position(|r| r.mv == *m)).collect();
        let d0 = (input.completed as i32 - HUM_CHECK_DEPTH_OFFSET[level]).max(1);
        let cap = input.cap.max(d0);
        // Last completed check of every move: (score, line, depth).
        let mut checked: Vec<Option<(i32, Vec<Move>, i32)>> = vec![None; order.len()];
        let mut demoted: Vec<usize> = Vec::new();
        let mut cur = 0usize;
        let mut d = start_depth(d0, order[0].1);
        let mut passed: Option<i32> = None;
        let mut settling = false;
        let mut first = true;
        self.poll();
        let stop = loop {
            if self.stopped() {
                break self.stop_reason().unwrap_or(StopReason::Nodes);
            }
            if d > cap {
                break StopReason::Depth;
            }
            if !first && self.soft_expired() {
                break StopReason::Time;
            }
            first = false;
            let Some(index) = index_of[cur] else {
                break StopReason::Depth;
            };
            let Some((v, line)) = self.check_step(index, d) else {
                break self.stop_reason().unwrap_or(StopReason::Nodes);
            };
            checked[cur] = Some((v, line, d));
            if !settling && v < order[cur].1.saturating_sub(HUM_CHECK_MARGIN_CP) {
                demoted.push(cur);
                passed = None;
                let next = cur + 1;
                if demoted.len() >= HUM_CHECK_MAX_MOVES[level] || next >= order.len() || index_of[next].is_none() {
                    settling = true;
                    cur = best_checked(&checked).unwrap_or(cur);
                    d = checked[cur].as_ref().map_or(d0, |c| c.2 + 1);
                } else {
                    cur = next;
                    d = start_depth(d0, order[cur].1);
                }
            } else {
                passed = Some(d);
                d += 1;
            }
        };

        let first_demoted = demoted.first().map(|&i| order[i].0);
        if demoted.is_empty() {
            return CheckOutcome { change: None, first_demoted, depth: passed.unwrap_or(0).max(0) as u32, stop };
        }
        let (pick, depth) = match passed {
            Some(p) => (Some(cur), p),
            None => (best_checked(&checked), 0),
        };
        let change = pick.and_then(|i| {
            checked[i].as_ref().map(|(v, line, _)| Override { mv: order[i].0, score: *v, pv: line.clone() })
        });
        CheckOutcome { change, first_demoted, depth: depth.max(0) as u32, stop }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::position::Position;

    #[test]
    fn order_puts_the_choice_first_and_sorts_the_rest() {
        let pos = Position::startpos();
        let mv = |s: &str| pos.parse_uci_move(s).unwrap();
        let roots = [(mv("e2e4"), 30), (mv("d2d4"), 25), (mv("g1f3"), 25), (mv("a2a3"), 40)];
        let order = check_order(mv("d2d4"), 22, &roots);
        let names: Vec<(String, i32)> = order.iter().map(|(m, s)| (m.to_uci(), *s)).collect();
        assert_eq!(
            names,
            vec![("d2d4".into(), 22), ("a2a3".into(), 40), ("e2e4".into(), 30), ("g1f3".into(), 25)]
        );
    }

    #[test]
    fn best_checked_prefers_the_earlier_move_on_ties() {
        let c = vec![None, Some((5, vec![], 1)), Some((7, vec![], 1)), Some((7, vec![], 2))];
        assert_eq!(best_checked(&c), Some(2));
        assert_eq!(best_checked(&[None, None]), None);
    }

    #[test]
    fn a_mate_is_checked_from_its_own_length() {
        // Regression (reports/m3-verification.md): a mate in 3 (5 plies)
        // found at the main search's last iteration was checked at D - 2
        // and demoted.
        assert_eq!(start_depth(3, MATE_SCORE - 5), 5);
        assert_eq!(start_depth(7, MATE_SCORE - 5), 7);
        assert_eq!(start_depth(3, 250), 3);
        assert_eq!(start_depth(3, -MATE_SCORE + 4), 3);
    }

    #[test]
    fn levels_grow() {
        for l in 1..3 {
            assert!(HUM_CHECK_SHARE_PERMILLE[l + 1] > HUM_CHECK_SHARE_PERMILLE[l]);
            assert!(HUM_CHECK_DEPTH_OFFSET[l + 1] <= HUM_CHECK_DEPTH_OFFSET[l]);
            assert!(HUM_CHECK_MAX_MOVES[l + 1] >= HUM_CHECK_MAX_MOVES[l]);
        }
    }
}
