//! The family interface.
//!
//! A "family" is one way of choosing a move (alpha-beta, MCTS, ...). All
//! families share the rules, move generation, UCI front end and budget
//! handling of this crate and differ only in what happens between
//! `SearchRequest` and `SearchResult`.
//!
//! Rules every family must follow so that league games are reproducible:
//! * one node = one position entered by the search (every `make_move`);
//! * `SearchResult::nodes` is the exact number of nodes used and never
//!   exceeds `Limits::node_limit`;
//! * when `Limits::node_limit` is set, the wall clock must not influence
//!   anything (use `Deadline::from_limits`, which is `None` in that case);
//! * randomness only from `EngineOptions::seed` (see `rng::SplitMix64`);
//! * no floating point in move choice or reported scores, no iteration over
//!   `HashMap`/`HashSet`;
//! * `new_game` clears every table.
//!
//! Families: `baseline` (Milestone 1: plain alpha-beta on the simple
//! evaluation; kept unchanged as a fixed point of reference) and
//! `alphabeta` (the league's alpha-beta family, driven by the profile) and
//! `human` (selective search, Shannon type B, on the alpha-beta parts) and
//! `knowledge` (a heavy evaluation and a shallow search whose ordering
//! evaluates the child positions) and `mcts` (Monte Carlo tree search
//! with integers only, leaves valued by the quiescence search) and
//! `planner` (a plan chosen from the position and kept for a few moves,
//! preferred by an alpha-beta search).

pub mod alphabeta;
pub mod baseline;
pub mod common;
pub mod human;
pub mod knowledge;
pub mod mcts;
pub mod planner;

use crate::limits::Limits;
use crate::position::Position;
use crate::profile::Profile;
use crate::types::Move;

/// Score of a mate at the root (a mate in `n` plies scores `MATE_SCORE - n`).
pub const MATE_SCORE: i32 = 30_000;
/// Largest search-tree height (plies from the root) any family may reach.
pub const MAX_PLY: usize = 128;
/// Scores beyond this bound are mate scores.
pub const MATE_BOUND: i32 = MATE_SCORE - MAX_PLY as i32 - 1;

/// A score from the side to move's point of view, as UCI reports it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Score {
    /// Centipawns.
    Cp(i32),
    /// Mate in this many moves (negative: the side to move gets mated,
    /// 0: the side to move is checkmated).
    Mate(i32),
}

impl Score {
    /// Converts an internal search value (mate = `MATE_SCORE - ply`).
    pub fn from_internal(value: i32) -> Score {
        if value > MATE_BOUND {
            Score::Mate((MATE_SCORE - value + 1) / 2)
        } else if value < -MATE_BOUND {
            Score::Mate(-((MATE_SCORE + value) / 2))
        } else {
            Score::Cp(value)
        }
    }

    /// UCI text: `cp 34` or `mate -2`.
    pub fn to_uci(self) -> String {
        match self {
            Score::Cp(v) => format!("cp {v}"),
            Score::Mate(n) => format!("mate {n}"),
        }
    }
}

/// Default and bounds of the `BaseBudget` option (nodes per move).
pub const DEFAULT_BASE_BUDGET: u64 = 20_000;
pub const BASE_BUDGET_MIN: u64 = 100;
pub const BASE_BUDGET_MAX: u64 = 100_000_000;

/// Engine-wide options that every family receives (set through UCI).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EngineOptions {
    /// `Hash` in MiB.
    pub hash_mb: u32,
    /// `NodeClock`: clock values of `go` are nodes, not milliseconds.
    pub node_clock: bool,
    /// `DrawScore`: value of a draw in centipawns from the engine's own
    /// point of view (the side to move at the root).
    pub draw_score: i32,
    /// `Seed`: the only source of randomness a family may use.
    pub seed: u64,
    /// `BaseBudget`: the league's base budget B in nodes per move. Budgets
    /// themselves are owned by the match runner; families scale their
    /// tables and the free opening-knowledge search by it.
    pub base_budget: u64,
}

impl Default for EngineOptions {
    fn default() -> EngineOptions {
        EngineOptions {
            hash_mb: 16,
            node_clock: false,
            draw_score: 0,
            seed: 0,
            base_budget: DEFAULT_BASE_BUDGET,
        }
    }
}

/// Everything a family gets for one search.
pub struct SearchRequest<'a> {
    /// The position to search, including the game history since its base
    /// position (needed for repetition detection).
    pub position: &'a Position,
    pub limits: &'a Limits,
    pub profile: &'a Profile,
    pub options: &'a EngineOptions,
}

/// Progress report during a search (one UCI `info` line).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SearchInfo {
    pub depth: u32,
    pub score: Score,
    pub nodes: u64,
    pub pv: Vec<Move>,
}

/// The answer of a family.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SearchResult {
    /// `None` only when the position has no legal move.
    pub best_move: Option<Move>,
    pub score: Score,
    pub pv: Vec<Move>,
    /// Exact number of nodes used by this search.
    pub nodes: u64,
    pub depth: u32,
    /// Free-form key/value pairs, printed as `info string <key>=<value>`.
    /// Must be deterministic like everything else.
    pub extras: Vec<(String, String)>,
}

/// The family's window to the outside world during a search.
pub trait SearchMonitor {
    /// True once the search must stop as soon as possible: UCI `stop`, or
    /// the engine's own bound on the work it still does after its input has
    /// ended. `nodes` is the number of nodes the search has used so far.
    ///
    /// Families poll this regularly, and only at node counts that follow
    /// from the search itself (the baseline: before the first node and then
    /// every 1024 nodes). The answer may depend on `nodes`, so polling at a
    /// wall-clock dependent moment would make searches irreproducible.
    fn should_stop(&self, nodes: u64) -> bool;

    /// Reports progress.
    fn on_info(&mut self, info: &SearchInfo);
}

/// A monitor that never stops the search and drops all reports.
pub struct SilentMonitor;

impl SearchMonitor for SilentMonitor {
    fn should_stop(&self, _nodes: u64) -> bool {
        false
    }

    fn on_info(&mut self, _info: &SearchInfo) {}
}

/// One way of choosing moves. A family object lives for the whole process
/// (or until the profile changes) and may keep tables between searches.
pub trait Family {
    /// Family name as used in profiles (`{"family": "..."}`).
    fn name(&self) -> &'static str;

    /// Clears every table and all other state carried between searches.
    /// Called on `ucinewgame` and whenever an option or the profile changes.
    fn new_game(&mut self);

    /// Searches `request.position` within `request.limits`.
    fn search(&mut self, request: &SearchRequest<'_>, monitor: &mut dyn SearchMonitor)
        -> SearchResult;

    /// The hard node cap of one move under the node clock, given the mover's
    /// remaining budget and increment. A pure function of its arguments.
    /// The default is the Milestone 1 rule (`limits::node_allowance`).
    fn node_allowance(&self, _profile: &Profile, remaining: i64, increment: i64) -> u64 {
        crate::limits::node_allowance(remaining, increment)
    }

    /// The static evaluation of `pos` as the player of `profile` sees it
    /// (UCI `eval`), from the side to move's point of view. A referee
    /// profile always gets the full alpha-beta evaluation, whatever the
    /// family (the default: the full evaluation with the profile's
    /// parameters, which for the referee are those of the referee).
    fn static_eval(&self, pos: &Position, profile: &Profile) -> i32 {
        crate::eval::evaluate(pos, &crate::eval::EvalParams::from_profile(profile))
    }

    /// UCI `eval trace`: the `trace ...` lines (without the prefix) and the
    /// value of the final `eval` line. The default is `full_eval_trace`
    /// (the full evaluation with the profile's parameters, broken down by
    /// group).
    fn eval_trace(&self, pos: &Position, profile: &Profile) -> (Vec<String>, i32) {
        full_eval_trace(pos, profile)
    }

    /// Whether the family honours `go searchmoves` (`Limits::searchmoves`).
    /// When it does not, the UCI layer ignores the move list with a note.
    fn supports_searchmoves(&self) -> bool {
        true
    }
}

/// The full evaluation with the parameters of `profile`, broken down by
/// group: the lines of `Family::eval_trace` by default.
pub fn full_eval_trace(pos: &Position, profile: &Profile) -> (Vec<String>, i32) {
    let params = crate::eval::EvalParams::from_profile(profile);
    let t = crate::eval::eval_trace(pos, &params);
    let mut lines = vec![format!("positional {} endgame {}", params.positional(), params.endgame())];
    lines.extend(t.lines());
    (lines, t.side_to_move)
}

/// Names of all families compiled into this binary.
pub const FAMILY_NAMES: &[&str] = &[baseline::NAME, alphabeta::NAME, human::NAME, knowledge::NAME, mcts::NAME, planner::NAME];

/// Creates a family by name.
pub fn create(name: &str) -> Option<Box<dyn Family>> {
    match name {
        baseline::NAME => Some(Box::new(baseline::Baseline::new())),
        alphabeta::NAME => Some(Box::new(alphabeta::AlphaBeta::new())),
        human::NAME => Some(Box::new(human::Human::new())),
        knowledge::NAME => Some(Box::new(knowledge::Knowledge::new())),
        mcts::NAME => Some(Box::new(mcts::Mcts::new())),
        planner::NAME => Some(Box::new(planner::Planner::new())),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mate_score_conversion() {
        assert_eq!(Score::from_internal(MATE_SCORE - 1), Score::Mate(1));
        assert_eq!(Score::from_internal(MATE_SCORE - 2), Score::Mate(1));
        assert_eq!(Score::from_internal(MATE_SCORE - 3), Score::Mate(2));
        assert_eq!(Score::from_internal(-MATE_SCORE), Score::Mate(0));
        assert_eq!(Score::from_internal(-MATE_SCORE + 2), Score::Mate(-1));
        assert_eq!(Score::from_internal(-MATE_SCORE + 4), Score::Mate(-2));
        assert_eq!(Score::from_internal(123), Score::Cp(123));
        assert_eq!(Score::from_internal(-20_000), Score::Cp(-20_000));
        assert_eq!(Score::Mate(-3).to_uci(), "mate -3");
        assert_eq!(Score::Cp(-15).to_uci(), "cp -15");
    }

    #[test]
    fn registry() {
        for name in FAMILY_NAMES {
            let fam = create(name);
            assert_eq!(fam.map(|f| f.name()), Some(*name));
        }
        assert!(create("no-such-family").is_none());
    }
}
