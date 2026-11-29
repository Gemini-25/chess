//! What a player remembers about the current game: the base budget and its
//! previous own score. Both decide whether the player is "under pressure"
//! (the mental drop): its previous own score was at or below the tilt
//! threshold, or its remaining budget is below 20 % of the base budget of
//! the game. Shared by every family; cleared on `ucinewgame` and whenever
//! an option or the profile changes.

use crate::limits::{ClockUnit, Limits};
use crate::profile::Effective;

/// Under budget pressure when `remaining * BUDGET_PRESSURE_DIVISOR` is less
/// than the game's base budget (20 %).
pub const BUDGET_PRESSURE_DIVISOR: i64 = 5;

/// The two reasons for the mental drop.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Pressure {
    /// The previous own score was at or below the tilt threshold.
    pub score: bool,
    /// The remaining budget is below a fifth of the game's base budget.
    pub budget: bool,
}

impl Pressure {
    pub const NONE: Pressure = Pressure { score: false, budget: false };

    /// True when the player of `e` actually suffers the drop (mental 20
    /// never does).
    pub fn applies(self, e: &Effective) -> bool {
        e.mental < 20 && (self.score || self.budget)
    }

    /// Value of the `tilt` info string.
    pub fn name(self) -> &'static str {
        match (self.score, self.budget) {
            (true, true) => "score+budget",
            (true, false) => "score",
            _ => "budget",
        }
    }
}

/// State of the current game (see the module documentation).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct GameState {
    /// Base budget of the current game: the mover's remaining nodes at the
    /// first clocked `go` since `clear`.
    game_base: Option<i64>,
    /// Own score (internal units) of the previous search of this game.
    last_score: Option<i32>,
}

impl GameState {
    pub fn new() -> GameState {
        GameState::default()
    }

    /// Forgets the game (`ucinewgame`, option or profile change).
    pub fn clear(&mut self) {
        self.game_base = None;
        self.last_score = None;
    }

    pub fn game_base(&self) -> Option<i64> {
        self.game_base
    }

    pub fn last_score(&self) -> Option<i32> {
        self.last_score
    }

    #[cfg(test)]
    pub(crate) fn set_last_score(&mut self, score: Option<i32>) {
        self.last_score = score;
    }

    /// Looks at the clock of a new search and returns the mover's remaining
    /// nodes under the node clock. The first clocked search of a game sets
    /// the base budget (never for the referee).
    pub fn observe(&mut self, e: &Effective, limits: &Limits) -> Option<i64> {
        let remaining = match limits.clock {
            Some(c) if c.unit == ClockUnit::Nodes => Some(c.remaining),
            _ => None,
        };
        if self.game_base.is_none() && !e.referee {
            self.game_base = remaining;
        }
        remaining
    }

    /// Why the player of `e` would be under pressure now (`remaining` from
    /// `observe`). Free of side effects.
    pub fn pressure(&self, e: &Effective, remaining: Option<i64>) -> Pressure {
        Pressure {
            score: self.last_score.is_some_and(|s| s <= e.tilt_threshold_cp),
            budget: match (self.game_base, remaining) {
                (Some(base), Some(rem)) => rem.saturating_mul(BUDGET_PRESSURE_DIVISOR) < base,
                _ => false,
            },
        }
    }

    /// Records the final score of a move (the score the last `info` line
    /// reports). The referee keeps no game state.
    pub fn record(&mut self, e: &Effective, score: i32) {
        if !e.referee {
            self.last_score = Some(score);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::limits::ClockInfo;
    use crate::profile::Profile;

    fn effective(json: &str) -> Effective {
        Profile::from_json(json).unwrap().effective()
    }

    fn clocked(remaining: i64) -> Limits {
        Limits {
            clock: Some(ClockInfo { unit: ClockUnit::Nodes, remaining, increment: 0, movestogo: None }),
            ..Limits::nodes(100)
        }
    }

    #[test]
    fn base_budget_and_pressure() {
        let e = effective(r#"{"abilities": {"mental": 5}}"#);
        let mut g = GameState::new();
        assert_eq!(g.observe(&e, &Limits::nodes(100)), None);
        assert_eq!(g.game_base(), None);
        assert_eq!(g.observe(&e, &clocked(50_000)), Some(50_000));
        assert_eq!(g.observe(&e, &clocked(70_000)), Some(70_000));
        assert_eq!(g.game_base(), Some(50_000));
        assert_eq!(g.pressure(&e, Some(10_000)), Pressure::NONE);
        let p = g.pressure(&e, Some(9_999));
        assert_eq!((p, p.applies(&e), p.name()), (Pressure { score: false, budget: true }, true, "budget"));
        g.record(&e, -150);
        let p = g.pressure(&e, Some(9_999));
        assert_eq!(p.name(), "score+budget");
        assert_eq!(g.pressure(&e, None).name(), "score");
        g.record(&e, -149);
        assert!(!g.pressure(&e, None).applies(&e));
        // Mental 20 is never under pressure; the referee keeps nothing.
        let strong = effective(r#"{"abilities": {"mental": 20}}"#);
        g.record(&e, -900);
        assert!(!g.pressure(&strong, None).applies(&strong));
        let referee = effective(r#"{"referee": true}"#);
        let mut r = GameState::new();
        r.observe(&referee, &clocked(123));
        r.record(&referee, -900);
        assert_eq!(r, GameState::new());
        g.clear();
        assert_eq!(g, GameState::new());
    }
}
