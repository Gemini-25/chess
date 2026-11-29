//! The order in which one move is handled, the same for every family.
//!
//! ```text
//! play_move(core, game, request, monitor):
//!   remaining = game.observe(..)                  base budget of the game
//!   no legal move: mate or draw score, 0 nodes, `family` line only
//!   book = opening-knowledge move?                (common::book)
//!   pressure, setup = PlayerSetup::for_player     (not for the referee)
//!   core.before_move(..)                          (not for the referee)
//!   referee or book: common::book::search, then the personality choice
//!   otherwise:       core.play, `tilt`, the personality choice, core.finish
//!   game.record(final score)
//!   lines: family, tilt, stop, style, family lines, book | qnodes, stylenodes
//! ```
//!
//! `finish` runs after the personality choice and may replace the move
//! (a pack stage such as a final check). It spends at most the nodes the
//! main search left (`budget.hard - outcome.nodes`); its nodes are added to
//! the total. When it changes the move, the final `info` line and the
//! recorded score are those of the new move, the `style` line stays as the
//! record of the choice, and the family line says why the move changed.
//! It never runs for book moves and the referee. Alpha-beta uses the
//! default (nothing), so its output is that of Milestone 2.

use crate::family::{Score, SearchMonitor, SearchRequest, SearchResult};
use crate::limits::Limits;
use crate::position::Position;
use crate::profile::Effective;
use crate::types::Move;

use super::book;
use super::budget::Budget;
use super::game::{GameState, Pressure};
use super::report;
use super::setup::PlayerSetup;
use super::style::{self, Choice, StyleOutcome};
use crate::family::alphabeta::search::Tables;
use crate::family::EngineOptions;

/// Why a search ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StopReason {
    /// The depth limit was reached (or the tree was exhausted).
    Depth,
    /// The hard node cap was hit.
    Nodes,
    /// No new iteration was started although nodes were left (the move was
    /// forced, so the budget is saved for later moves).
    Budget,
    /// The wall clock ran out.
    Time,
    /// `stop`, or the engine's own bound after the end of input.
    Signal,
}

impl StopReason {
    pub const fn name(self) -> &'static str {
        match self {
            StopReason::Depth => "depth",
            StopReason::Nodes => "nodes",
            StopReason::Budget => "budget",
            StopReason::Time => "time",
            StopReason::Signal => "stop",
        }
    }
}

/// What a family's search of one move hands to the driver.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CoreOutcome {
    /// `Move::NULL` only when the position has no legal move.
    pub best_move: Move,
    /// Internal score (`MATE_SCORE - ply` for mates), side to move's view.
    pub score: i32,
    pub pv: Vec<Move>,
    pub nodes: u64,
    pub qnodes: u64,
    /// Nodes spent in the style candidate passes (part of `nodes`).
    pub style_nodes: u64,
    /// Last completed iteration (or the family's equivalent).
    pub depth: u32,
    pub stop: StopReason,
    /// The near-equal alternatives to `best_move` for the personality
    /// choice.
    pub style: StyleOutcome,
}

/// Everything a family needs for an ordinary move.
pub struct MoveContext<'a> {
    pub pos: &'a Position,
    pub limits: &'a Limits,
    pub e: &'a Effective,
    pub options: &'a EngineOptions,
    pub setup: PlayerSetup,
    pub budget: Budget,
}

/// A move chosen by `FamilyCore::finish` instead of the personality's.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Override {
    pub mv: Move,
    /// Internal score of `mv`.
    pub score: i32,
    /// Line starting with `mv`.
    pub pv: Vec<Move>,
}

/// What `FamilyCore::finish` did.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Finish {
    /// Nodes this stage used (added to the total).
    pub nodes: u64,
    /// Quiescence nodes among them.
    pub qnodes: u64,
    /// The stop reason of this stage, when it ran.
    pub stop: Option<StopReason>,
    /// The new move, when the stage changed it.
    pub change: Option<Override>,
}

impl Finish {
    pub const NONE: Finish = Finish { nodes: 0, qnodes: 0, stop: None, change: None };
}

/// The family-specific part of a move. Everything else (game state, book
/// moves, the referee, the personality choice, the info lines) is done by
/// `play_move`.
pub trait FamilyCore {
    /// Family name (profiles, the `family` info string).
    const NAME: &'static str;

    /// Clears the family's tables and its state between moves.
    fn clear(&mut self);

    /// The tables of book moves and referee searches (alpha-beta: its own).
    fn book_tables(&mut self) -> &mut Tables;

    /// Called before every move of a player (book moves included, never for
    /// the referee), before the search.
    fn before_move(&mut self, _pos: &Position, _e: &Effective, _setup: &PlayerSetup, _book: bool) {}

    /// Searches an ordinary move.
    fn play(&mut self, ctx: &MoveContext<'_>, monitor: &mut dyn SearchMonitor) -> CoreOutcome;

    /// Pack stage after the personality choice (see the module
    /// documentation). The default does nothing.
    fn finish(
        &mut self,
        _ctx: &MoveContext<'_>,
        _outcome: &CoreOutcome,
        _choice: &Choice,
        _monitor: &mut dyn SearchMonitor,
    ) -> Finish {
        Finish::NONE
    }

    /// The family's own info lines (key, value), printed after the `style`
    /// line (never for the referee).
    fn family_lines(&mut self, _pos: &Position, _played: Move, _book: bool) -> Vec<(String, String)> {
        Vec::new()
    }
}

fn line(key: &str, value: impl Into<String>) -> (String, String) {
    (key.to_string(), value.into())
}

/// Handles one `go` (see the module documentation).
pub fn play_move<C: FamilyCore>(
    core: &mut C,
    game: &mut GameState,
    request: &SearchRequest<'_>,
    monitor: &mut dyn SearchMonitor,
) -> SearchResult {
    let limits = request.limits;
    let options = request.options;
    let pos = request.position;
    let e = request.profile.effective();
    let remaining = game.observe(&e, limits);

    let legal = pos.legal_moves();
    let mut extras = vec![line(report::FAMILY, C::NAME)];
    if legal.is_empty() {
        let score = if pos.in_check() {
            Score::Mate(0)
        } else {
            Score::Cp(PlayerSetup::for_player(&e, options, false).draw_score)
        };
        return SearchResult { best_move: None, score, pv: Vec::new(), nodes: 0, depth: 0, extras };
    }

    let is_book = book::is_book_move(&e, pos, limits);
    let pressure = if e.referee { Pressure::NONE } else { game.pressure(&e, remaining) };
    let under_pressure = pressure.applies(&e);
    let setup = PlayerSetup::for_player(&e, options, under_pressure);
    if !e.referee {
        core.before_move(pos, &e, &setup, is_book);
    }

    let outcome: CoreOutcome;
    let choice: Choice;
    let mut fin = Finish::NONE;
    if e.referee || is_book {
        outcome = book::search(core.book_tables(), pos, &e, options, limits, is_book, monitor);
        choice = style::choose(pos, &e.personality, &outcome);
    } else {
        let ctx = MoveContext {
            pos,
            limits,
            e: &e,
            options,
            setup,
            budget: Budget::plan(limits, legal.len() == 1),
        };
        outcome = core.play(&ctx, monitor);
        if under_pressure {
            extras.push(line(report::TILT, pressure.name()));
        }
        // The personality chooses among the near-equal root moves.
        choice = style::choose(pos, &e.personality, &outcome);
        fin = core.finish(&ctx, &outcome, &choice, monitor);
    }

    let (best_move, score, pv) = match fin.change {
        Some(o) => (o.mv, o.score, o.pv),
        None => (choice.best_move, choice.score, choice.pv),
    };
    game.record(&e, score);

    extras.push(line(report::STOP, fin.stop.unwrap_or(outcome.stop).name()));
    if let Some(note) = choice.note {
        extras.push(line(report::STYLE, note));
    }
    if !e.referee {
        extras.extend(core.family_lines(pos, best_move, is_book));
    }
    let nodes = if is_book {
        // One line, directly before the final info line:
        // `info string book=1 realnodes=<n>`.
        extras.push(line(report::BOOK, format!("1 realnodes={}", outcome.nodes)));
        0
    } else {
        extras.push(line(report::QNODES, (outcome.qnodes + fin.qnodes).to_string()));
        if outcome.style != StyleOutcome::Disabled {
            extras.push(line(report::STYLENODES, outcome.style_nodes.to_string()));
        }
        outcome.nodes + fin.nodes
    };
    SearchResult {
        best_move: Some(best_move),
        score: Score::from_internal(score),
        pv,
        nodes,
        depth: outcome.depth,
        extras,
    }
}

/// `Family::new_game` of a family built on `play_move`.
pub fn new_game<C: FamilyCore>(core: &mut C, game: &mut GameState) {
    core.clear();
    game.clear();
}
