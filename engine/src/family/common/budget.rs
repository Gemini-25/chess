//! Budget use, shared by every family (moved here from
//! `alphabeta::time`, which re-exports it).
//!
//! Budgets belong to the match runner: it tells the engine what is left
//! (`go wtime/btime/winc/binc` with `NodeClock=true`) and subtracts what the
//! engine reports. The engine only decides how much of the remainder one
//! move may use:
//!
//! ```text
//! allowance = min(remaining, remaining / k + increment)
//! k         = 30 + 7.5 x budget_habit     (habit -2 => 15, 0 => 30, +2 => 45)
//! ```
//!
//! The allowance is the hard node cap of the move, and an ordinary move uses
//! all of it: the budget dynamics of a game (how fast the reserve shrinks,
//! when a player gets short of budget) then follow from the rule above
//! alone. The one exception is a position with a single legal move, where
//! the search is cut to a small fraction; the rule only looks at node
//! counts, so it is as reproducible as the cap itself. It applies only when
//! the cap comes from the node clock. A fixed budget (`go nodes N`) is
//! always used in full: nothing can be saved for later moves.

use crate::limits::{ClockUnit, Limits};

/// Divisor of the single-reply hard cap.
pub const SINGLE_REPLY_HARD_DIVISOR: u64 = 4;
/// Divisor of the single-reply soft limit.
pub const SINGLE_REPLY_SOFT_DIVISOR: u64 = 16;

/// Per-move node allowance under the node clock (see the module
/// documentation). `habit` is the budget habit in hundredths (-200..=200).
/// Integer arithmetic: `remaining / k` is `remaining * 40 / (1200 + 3 *
/// habit)`.
pub fn move_allowance(remaining: i64, increment: i64, habit: i32) -> u64 {
    if remaining <= 0 {
        return 0;
    }
    let habit = habit.clamp(-200, 200) as i128;
    let rem = remaining as i128;
    let share = rem * 40 / (1200 + 3 * habit);
    let inc = increment.max(0) as i128;
    (share + inc).min(rem) as u64
}

/// Node budget of one search.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Budget {
    /// Hard cap: the search never uses more nodes (`u64::MAX` = no cap).
    pub hard: u64,
    /// No new iteration is started at or beyond this many nodes
    /// (`u64::MAX` = no such rule).
    pub soft: u64,
}

impl Budget {
    pub const UNLIMITED: Budget = Budget { hard: u64::MAX, soft: u64::MAX };

    /// A fixed number of nodes, used in full.
    pub fn fixed(nodes: u64) -> Budget {
        Budget { hard: nodes, soft: u64::MAX }
    }

    /// The budget for `limits`. `single_reply`: the side to move has exactly
    /// one legal move.
    pub fn plan(limits: &Limits, single_reply: bool) -> Budget {
        let Some(hard) = limits.node_limit else {
            return Budget::UNLIMITED;
        };
        let clocked = matches!(limits.clock, Some(c) if c.unit == ClockUnit::Nodes);
        if !clocked {
            return Budget::fixed(hard);
        }
        if single_reply {
            return Budget {
                hard: (hard / SINGLE_REPLY_HARD_DIVISOR).max(hard.min(1)),
                soft: hard / SINGLE_REPLY_SOFT_DIVISOR,
            };
        }
        Budget::fixed(hard)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::limits::ClockInfo;

    #[test]
    fn allowance_follows_the_budget_habit() {
        // k = 15, 30, 45 at habit -2, 0, +2.
        assert_eq!(move_allowance(900_000, 0, -200), 60_000);
        assert_eq!(move_allowance(900_000, 0, 0), 30_000);
        assert_eq!(move_allowance(900_000, 0, 200), 20_000);
        // The increment is added in full.
        assert_eq!(move_allowance(600_000, 10_000, 0), 30_000);
        assert_eq!(move_allowance(600_000, 10_000, 100), 16_000 + 10_000);
        // Never more than what is left, nothing when nothing is left.
        assert_eq!(move_allowance(50, 1000, 0), 50);
        assert_eq!(move_allowance(10, 0, 0), 0);
        assert_eq!(move_allowance(0, 1000, 0), 0);
        assert_eq!(move_allowance(-7, 1000, 0), 0);
        // A negative increment counts as none; the habit is clamped.
        assert_eq!(move_allowance(900_000, -500, 0), 30_000);
        assert_eq!(move_allowance(900_000, 0, -9999), 60_000);
        assert_eq!(move_allowance(900_000, 0, 9999), 20_000);
        // Monotone in the habit, no overflow at the extremes.
        let mut prev = u64::MAX;
        for habit in (-200..=200).step_by(25) {
            let a = move_allowance(1_000_000, 0, habit);
            assert!(a <= prev);
            prev = a;
        }
        assert_eq!(move_allowance(i64::MAX, i64::MAX, 0), i64::MAX as u64);
        assert_eq!(move_allowance(i64::MAX, 0, 200) as i128, i64::MAX as i128 * 40 / 1800);
    }

    /// The match runner mirrors the rule as
    /// `min(remaining, remaining * 40 // (1200 + 3 * habit) + max(0, inc))`.
    #[test]
    fn allowance_matches_the_runner_formula() {
        let mut rng = crate::rng::SplitMix64::new(77);
        for _ in 0..5000 {
            let remaining = rng.below(5_000_000) as i64;
            let inc = rng.below(40_000) as i64 - 2000;
            let habit = rng.below(401) as i32 - 200;
            let expect = if remaining <= 0 {
                0
            } else {
                (remaining * 40 / (1200 + 3 * habit as i64) + inc.max(0)).min(remaining)
            };
            assert_eq!(move_allowance(remaining, inc, habit), expect as u64);
        }
    }

    #[test]
    fn budgets() {
        let clock = Some(ClockInfo { unit: ClockUnit::Nodes, remaining: 1000, increment: 0, movestogo: None });
        let clocked = Limits { clock, ..Limits::nodes(1001) };
        assert_eq!(Budget::plan(&clocked, false), Budget::fixed(1001));
        assert_eq!(Budget::plan(&clocked, true), Budget { hard: 250, soft: 62 });
        // A fixed node budget is used in full.
        assert_eq!(Budget::plan(&Limits::nodes(1000), false), Budget::fixed(1000));
        assert_eq!(Budget::plan(&Limits::nodes(1000), true), Budget::fixed(1000));
        // No node limit at all (depth or wall-clock searches).
        assert_eq!(Budget::plan(&Limits::unlimited(), true), Budget::UNLIMITED);
        // A wall clock is not a node budget.
        let ms = Some(ClockInfo { unit: ClockUnit::Milliseconds, remaining: 1000, increment: 0, movestogo: None });
        assert_eq!(Budget::plan(&Limits { clock: ms, ..Limits::nodes(64) }, true), Budget::fixed(64));
        // Tiny caps stay consistent: the hard cap never grows.
        for hard in 0..40u64 {
            for single in [false, true] {
                let b = Budget::plan(&Limits { clock, ..Limits::nodes(hard) }, single);
                assert!(b.hard <= hard && (b.soft <= b.hard.max(1) || !single));
                assert_eq!(b.hard == 0, hard == 0);
            }
        }
    }
}
