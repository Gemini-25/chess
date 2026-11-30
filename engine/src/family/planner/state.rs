//! The plan state of a planner player between its moves
//! (docs/m3-families.md 8.3 and 8.7).
//!
//! At the start of every own move (book moves included, never for the
//! referee) the player looks at its plan again:
//!
//! ```text
//! review when: no plan, or PLAN_PERIOD own moves since the last review,
//!              or the plan no longer applies / its target is gone,
//!              or the plan is banned (family pack: overruled by the check)
//! choice:      p* = argmax_p S_p + (p == current ? PLAN_KEEP_BONUS : 0) + noise_p
//!              over the plans that apply with S_p >= PLAN_MIN_SUIT
//!              (ties: the lower plan number); none applies: no plan
//! noise_p      = 2 * noise.eval(key ^ PLAN_SALT ^ p * 0x9E37_79B9_7F4A_7C15)
//! ```
//!
//! Between reviews the plan stays, and the target of the two plans aimed at
//! a king (`kingside_attack`, `consolidate`) follows that king. A plan
//! chosen again at a review keeps its age. From family pack level 2 on the
//! opponent's plan is chosen by the same rules (its own keep bonus, other
//! noise, no ban).
//!
//! Move numbers are own move numbers (`history_len / 2`); every difference
//! of two of them is a `saturating_sub`.

use crate::eval::plan::{analyse, Analysis, PlanId, Target, NUM_PLANS};
use crate::family::common::noise::Noise;
use crate::position::Position;
use crate::tuning::{self, Knob};
use crate::types::Color;

/// Plans below this suitability are never chosen.
pub const PLAN_MIN_SUIT: i32 = 20;
/// Bonus of the current plan at a review.
pub const PLAN_KEEP_BONUS: i32 = 25;
/// Own moves between two reviews, by family pack level.
pub const PLAN_PERIOD: [u32; 4] = [4, 4, 4, 2];
/// The plan-choice noise is this many times the evaluation noise.
pub const PLAN_NOISE_FACTOR: i32 = 2;
/// Salts of the plan-choice noise (own plan, opponent's plan).
pub const PLAN_SALT: u64 = 0x91A7_C0DE_5EED_0B0E;
pub const PLAN_OPP_SALT: u64 = 0x0FF0_5EED_C0DE_A11E;
const PLAN_MIX: u64 = 0x9E37_79B9_7F4A_7C15;

/// A plan being followed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Held {
    pub plan: PlanId,
    pub target: Target,
    /// Own move number at which this plan was chosen.
    pub chosen_at: u32,
    /// Own move number of the last review.
    pub reviewed_at: u32,
}

/// What the plan line of a move reports.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PlanReport {
    pub plan: Option<PlanId>,
    pub target: Target,
    /// Own moves since the plan was chosen (0 on the move it is chosen).
    pub age: u32,
    /// The plan differs from the one of the previous own move (on the
    /// first own move of a game: there is a plan).
    pub change: bool,
}

/// The plan state of one player (one colour).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct PlanState {
    pub current: Option<Held>,
    /// The plan of the previous own move (`None`: no own move yet).
    pub last_plan: Option<Option<PlanId>>,
    /// Family pack: the plan the check overruled and the own move number
    /// from which it may be chosen again.
    pub banned: Option<(PlanId, u32)>,
    /// Family pack level 2 and up: the opponent's plan.
    pub opp: Option<Held>,
}

/// The plan to follow given the suitability and target of every plan that
/// applies (`Analysis::suit`; see the module documentation). `noise(p)` is
/// the noise of plan `p`.
pub fn choose(
    suit: &[Option<(i32, Target)>; NUM_PLANS],
    current: Option<PlanId>,
    banned: Option<PlanId>,
    noise: impl Fn(PlanId) -> i32,
) -> Option<(PlanId, Target)> {
    let min_suit = tuning::value(Knob::PlMinSuit, PLAN_MIN_SUIT as i64) as i32;
    let keep_bonus = tuning::value(Knob::PlKeepBonus, PLAN_KEEP_BONUS as i64) as i32;
    let mut best: Option<(i32, PlanId, Target)> = None;
    for p in PlanId::ALL {
        if Some(p) == banned {
            continue;
        }
        let Some((s, t)) = suit[p.index()] else {
            continue;
        };
        if s < min_suit {
            continue;
        }
        let v = s + if Some(p) == current { keep_bonus } else { 0 } + noise(p);
        if best.is_none_or(|(b, _, _)| v > b) {
            best = Some((v, p, t));
        }
    }
    best.map(|(_, p, t)| (p, t))
}

/// The plan-choice noise of plan `p` in the position with key `key`.
pub fn plan_noise(noise: &Noise, key: u64, salt: u64, p: PlanId) -> i32 {
    if noise.eval_amp() == 0 {
        return 0;
    }
    PLAN_NOISE_FACTOR * noise.eval(key ^ salt ^ (p.index() as u64).wrapping_mul(PLAN_MIX))
}

/// Reviews `held` at own move `index` (see the module documentation).
fn review(
    held: Option<Held>,
    analysis: &Analysis,
    index: u32,
    period: u32,
    banned: Option<PlanId>,
    noise: impl Fn(PlanId) -> i32,
) -> Option<Held> {
    let kept = held.and_then(|h| {
        if Some(h.plan) == banned {
            return None;
        }
        analysis.holds(h.plan, h.target).map(|target| Held { target, ..h })
    });
    let due = match kept {
        None => true,
        Some(h) => index.saturating_sub(h.reviewed_at) >= period,
    };
    if !due {
        return kept;
    }
    let current = held.map(|h| h.plan);
    choose(&analysis.suit, current, banned, noise).map(|(plan, target)| match held {
        Some(h) if h.plan == plan => Held { plan, target, chosen_at: h.chosen_at, reviewed_at: index },
        _ => Held { plan, target, chosen_at: index, reviewed_at: index },
    })
}

impl PlanState {
    /// The plan to follow on the own move in `pos` (side to move `us`).
    /// `opponent`: also review the opponent's plan (pack level 2 and up).
    pub fn advance(&mut self, pos: &Position, noise: &Noise, period: u32, opponent: bool) -> PlanReport {
        let us = pos.side_to_move();
        let index = (pos.history_len() / 2) as u32;
        let key = pos.key();
        let banned = match self.banned {
            Some((p, until)) if index < until => Some(p),
            _ => {
                self.banned = None;
                None
            }
        };
        let analysis = analyse(pos, us);
        self.current =
            review(self.current, &analysis, index, period, banned, |p| plan_noise(noise, key, PLAN_SALT, p));
        if opponent {
            let theirs = analyse(pos, us.flip());
            self.opp = review(self.opp, &theirs, index, period, None, |p| {
                plan_noise(noise, key, PLAN_SALT ^ PLAN_OPP_SALT, p)
            });
        } else {
            self.opp = None;
        }
        let plan = self.current.map(|h| h.plan);
        let change = match self.last_plan {
            None => plan.is_some(),
            Some(prev) => prev != plan,
        };
        self.last_plan = Some(plan);
        PlanReport {
            plan,
            target: self.current.map_or(Target::None, |h| h.target),
            age: self.current.map_or(0, |h| index.saturating_sub(h.chosen_at)),
            change,
        }
    }

    /// Bans the current plan, chosen at own move `index`, for the next
    /// `moves` own moves.
    pub fn ban_current(&mut self, index: u32, moves: u32) {
        if let Some(h) = self.current {
            self.banned = Some((h.plan, index.saturating_add(moves).saturating_add(1)));
        }
    }
}

/// The suitability of every plan for `us` in `pos` (diagnostics and tests).
pub fn suitability(pos: &Position, us: Color) -> [Option<(i32, Target)>; NUM_PLANS] {
    analyse(pos, us).suit
}
