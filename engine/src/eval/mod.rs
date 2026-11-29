//! Static evaluation (integers only, deterministic, no state, no noise).
//!
//! Two evaluators live here:
//!
//! * `simple` is the Milestone 1 evaluator (material + piece-square tables).
//!   The `baseline` family keeps using it unchanged.
//! * `evaluate(pos, params)` is the full evaluation of the league players.
//!   It is tapered between middlegame and endgame, built from twelve groups
//!   of terms (see `Group`), and shaped by `EvalParams`:
//!   - "positional sense" (1..=20) decides which terms are switched on and
//!     how precise they are (table at `Knowledge`);
//!   - "endgame knowledge" (1..=20) decides how many of the twenty endgame
//!     rules are known (list at `endgame::Rule`) and, below level 10, how
//!     much of the endgame half of the blend is used at all
//!     (`endgame::endgame_grasp`);
//!   - the personality moves group weights between 0.5x and 1.5x
//!     (`params::personality_factors`); aggression weighs the king terms
//!     of the player's own colour and of the opponent's in opposite
//!     directions, so the parameters know whose personality it is
//!     (`EvalParams::for_player`; the side to move when none is named);
//!   - `GroupWeights` holds one multiplier per group for the training phase.
//!
//! How one evaluation is put together:
//!
//! 1. every group gets a raw (middlegame, endgame) value per colour;
//! 2. White minus Black of each group is multiplied by the group's weight
//!    (each colour by its own weight where the two differ);
//! 3. the two sums are blended by the game phase (24 = all pieces, 0 = none),
//!    the endgame sum counting only as far as the player's endgame grasp;
//! 4. the endgame rules add bonuses, scale toward a draw or replace the
//!    value by an exact result;
//! 5. the result is clamped to `EVAL_LIMIT` and turned to the side to move.
//!
//! A family may add terms of its own without touching any of this:
//! `evaluate_with(pos, params, extra)` calls `EvalExtra::add_terms` right
//! after step 1 (reading the maps of `Terms`) and `EvalExtra::adjust` after
//! step 4. `evaluate` is `evaluate_with` with `NoExtra`.
//!
//! Every step is odd-symmetric, so a colour-flipped position evaluates to
//! exactly the same number for the side to move (with the player's colour
//! flipped as well, when one was fixed).
//!
//! The knowledge family adds twelve heavy terms this way (`heavy`, with
//! `EvalParams::knowledge_player` for its regular part), and the planner
//! family its plan term (`plan`, through `EvalExtra::adjust`).
//!
//! `style_affinity` rates how well a root move fits a personality and `see`
//! is the static exchange evaluation it is built on.

pub mod endgame;
pub mod heavy;
pub mod kpk;
pub mod masks;
pub mod params;
pub mod plan;
pub mod psqt;
pub mod score;
pub mod see;
pub mod simple;
pub mod style;
mod terms;

use crate::position::Position;
use crate::types::Color;

pub use endgame::{Outcome as EndgameOutcome, Rule, ALL_RULES, GRASP_FULL, NUM_RULES};
pub use heavy::{HeavyKnowledge, HeavyTerm};
pub use params::{EvalParams, Group, GroupWeights, Knowledge, Personality, NUM_GROUPS};
pub use plan::{PlanEval, PlanId, Target as PlanTarget};
pub use score::Score;
pub use see::see;
pub use simple::{EVAL_LIMIT, PIECE_VALUE};
pub use style::{style_affinity, style_features, StyleFeatures};
pub use terms::{Tally, Terms, MAX_PHASE};

/// Terms a family adds to the evaluation, as a type: `evaluate_with` is
/// compiled once per extra, so the plain evaluation (`NoExtra`, every
/// default) is exactly the Milestone 2 code.
pub trait EvalExtra {
    /// Called right after the regular terms are in the tally (before the
    /// group weights). Reads the maps of `terms` and adds to `tally`.
    #[inline(always)]
    fn add_terms(&self, _pos: &Position, _terms: &Terms<'_>, _tally: &mut Tally) {}

    /// Adjusts the value after the endgame rules and before the clamp to
    /// `EVAL_LIMIT` (White's point of view).
    #[inline(always)]
    fn adjust(&self, _pos: &Position, white: i32) -> i32 {
        white
    }
}

/// No extra terms: the evaluation of the alpha-beta family.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct NoExtra;

impl EvalExtra for NoExtra {}

/// Weighted White-minus-Black value of one group. When both colours carry
/// the same weight (always, except for the two king groups of a player with
/// aggression) the difference is weighted once, exactly as before the
/// weights could differ.
#[inline(always)]
fn weighted_group(white: Score, black: Score, white_weight: i32, black_weight: i32) -> Score {
    if white_weight == black_weight {
        (white - black).permille(white_weight)
    } else {
        white.permille(white_weight) - black.permille(black_weight)
    }
}

/// Weighted White-minus-Black sum of all groups: (middlegame, endgame).
#[inline]
fn weighted_sum(tally: &Tally, params: &EvalParams, side_to_move: Color) -> Score {
    let (white, black) = params.side_weights(side_to_move);
    let mut total = Score::ZERO;
    for g in 0..NUM_GROUPS {
        total += weighted_group(tally.group[g][0], tally.group[g][1], white[g], black[g]);
    }
    total
}

/// Blends a (middlegame, endgame) pair by the game phase. `grasp` (0..=64)
/// is the share of the endgame half the player uses: with less than all of
/// it the endgame value is pulled toward the middlegame value. With the
/// full grasp of 64 this is exactly `(mg * phase + eg * (24 - phase)) / 24`.
#[inline(always)]
fn blend(v: Score, phase: i32, grasp: i32) -> i32 {
    let endgame = v.mg * GRASP_FULL + (v.eg - v.mg) * grasp;
    (v.mg * phase * GRASP_FULL + endgame * (MAX_PHASE - phase)) / (MAX_PHASE * GRASP_FULL)
}

/// Static evaluation of `pos` in centipawns from the side to move's point
/// of view. A pure function of the position (including the fifty-move
/// counter and the castling rights) and the parameters.
#[inline]
pub fn evaluate(pos: &Position, params: &EvalParams) -> i32 {
    evaluate_with(pos, params, &NoExtra)
}

/// `evaluate` with the extra terms of `extra` (see `EvalExtra`).
pub fn evaluate_with<X: EvalExtra>(pos: &Position, params: &EvalParams, extra: &X) -> i32 {
    let mut tally = Tally::ZERO;
    let facts = terms::compute_with(pos, params, &mut tally, |t, tally| extra.add_terms(pos, t, tally));
    let base = blend(weighted_sum(&tally, params, pos.side_to_move()), facts.phase, params.grasp);
    let outcome = endgame::apply(pos, params.rules, &facts, base);
    let white = extra.adjust(pos, outcome.value).clamp(-EVAL_LIMIT, EVAL_LIMIT);
    match pos.side_to_move() {
        Color::White => white,
        Color::Black => -white,
    }
}

/// One group of an evaluation trace.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GroupTrace {
    pub group: Group,
    /// Raw value of White's and Black's terms.
    pub white: Score,
    pub black: Score,
    /// Final multiplier of White's terms of the group in permille.
    pub weight: i32,
    /// Final multiplier of Black's terms; differs from `weight` only in the
    /// two king groups of a player with aggression.
    pub weight_black: i32,
    /// Weighted White-minus-Black value.
    pub contribution: Score,
    /// The contribution blended by the game phase (centipawns, White's
    /// view). The group values add up to `EvalTrace::base` except for
    /// rounding, which is done once on the sum.
    pub value: i32,
}

/// Everything that went into one evaluation.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EvalTrace {
    pub groups: [GroupTrace; NUM_GROUPS],
    /// Game phase, 0..=24.
    pub phase: i32,
    /// Weighted sum of all groups (middlegame, endgame), White's view.
    pub total: Score,
    /// Blended value before the endgame rules (White's view).
    pub base: i32,
    /// What the endgame rules did.
    pub endgame: EndgameOutcome,
    /// Final value from White's point of view.
    pub white: i32,
    /// Final value from the side to move's point of view; always equal to
    /// `evaluate(pos, params)`.
    pub side_to_move: i32,
}

/// The same computation as `evaluate`, with every intermediate result.
pub fn eval_trace(pos: &Position, params: &EvalParams) -> EvalTrace {
    trace_with(pos, params, &NoExtra)
}

/// `eval_trace` with the extra terms of `extra`: they are part of the
/// group values, and `white` is the adjusted value.
pub fn trace_with<X: EvalExtra>(pos: &Position, params: &EvalParams, extra: &X) -> EvalTrace {
    let mut tally = Tally::ZERO;
    let facts = terms::compute_with(pos, params, &mut tally, |t, tally| extra.add_terms(pos, t, tally));
    let total = weighted_sum(&tally, params, pos.side_to_move());
    let (white_weights, black_weights) = params.side_weights(pos.side_to_move());
    let base = blend(total, facts.phase, params.grasp);
    let outcome = endgame::apply(pos, params.rules, &facts, base);
    let white = extra.adjust(pos, outcome.value).clamp(-EVAL_LIMIT, EVAL_LIMIT);
    let side_to_move = match pos.side_to_move() {
        Color::White => white,
        Color::Black => -white,
    };
    let groups = Group::ALL.map(|group| {
        let i = group.index();
        let contribution =
            weighted_group(tally.group[i][0], tally.group[i][1], white_weights[i], black_weights[i]);
        GroupTrace {
            group,
            white: tally.group[i][0],
            black: tally.group[i][1],
            weight: white_weights[i],
            weight_black: black_weights[i],
            contribution,
            value: blend(contribution, facts.phase, params.grasp),
        }
    });
    EvalTrace {
        groups,
        phase: facts.phase,
        total,
        base,
        endgame: outcome,
        white,
        side_to_move,
    }
}

impl EvalTrace {
    /// Names of the endgame rules that changed the evaluation.
    pub fn fired_rules(&self) -> Vec<&'static str> {
        Rule::ALL
            .iter()
            .filter(|r| self.endgame.fired & r.bit() != 0)
            .map(|r| r.name())
            .collect()
    }

    /// Text form, one fact per line (used by the UCI `eval trace` command).
    /// Scores are "middlegame/endgame" pairs in centipawns.
    pub fn lines(&self) -> Vec<String> {
        let pair = |v: Score| format!("{}/{}", v.mg, v.eg);
        let mut out = Vec::with_capacity(NUM_GROUPS + 3);
        out.push(format!("phase {} of {}", self.phase, MAX_PHASE));
        for g in &self.groups {
            // `weight` is the multiplier of White's terms; Black's is only
            // printed when it differs (aggression).
            let black_weight = if g.weight_black == g.weight {
                String::new()
            } else {
                format!(" weight_black {}", g.weight_black)
            };
            out.push(format!(
                "group {} white {} black {} weight {}{} weighted {} value {}",
                g.group.name(),
                pair(g.white),
                pair(g.black),
                g.weight,
                black_weight,
                pair(g.contribution),
                g.value
            ));
        }
        let fired = self.fired_rules();
        out.push(format!(
            "endgame base {} bonus {} scale {}/64 rules {}",
            self.base,
            self.endgame.bonus,
            self.endgame.scale,
            if fired.is_empty() { "-".to_string() } else { fired.join(",") }
        ));
        out.push(format!("total white {} side_to_move {}", self.white, self.side_to_move));
        out
    }
}

#[cfg(test)]
mod tests;
