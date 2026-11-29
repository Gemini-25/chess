//! Opening-knowledge moves and the referee search, the same for every
//! family.
//!
//! * An opening-knowledge move: while the player's own move index (history
//!   length / 2) is below `book_moves(opening)`, the move is found by an
//!   alpha-beta search with referee settings (the player's pack level and
//!   style window) and a cap of `8 x BaseBudget` nodes on empty tables,
//!   with the personality choice among the near-equal moves. It costs
//!   nothing: the result reports `nodes 0`, and the real count goes out as
//!   `info string book=1 realnodes=<n>`.
//! * The referee (`"referee": true`): the alpha-beta referee search, every
//!   ability at 20, no personality, no noise, a draw worth 0, and all
//!   tables cleared before every search, so the answer is a pure function
//!   of the position with its history, the node limit and the pack level.
//!   The node limit also sizes the tables (`setup::referee_table_entries`).
//!
//! Both are alpha-beta searches whatever the player's family is: this is
//! the one place where `common` calls into `alphabeta`. They use only the
//! tables they are given (alpha-beta: its own; every other family: a set
//! kept for this purpose), so a family's own state is not touched.

use crate::eval::EvalParams;
use crate::family::alphabeta::params::SearchParams;
use crate::family::alphabeta::search::{self, SearchInput, Tables};
use crate::family::{EngineOptions, SearchMonitor};
use crate::limits::{Deadline, Limits};
use crate::position::Position;
use crate::profile::Effective;

use super::budget::Budget;
use super::driver::CoreOutcome;
use super::noise::Noise;

/// Own moves of the opening book search: 0 at opening 1, 8 at opening 20.
pub const BOOK_MOVES_MAX: usize = 8;
/// Node cap of one book search in units of the base budget B.
pub const BOOK_BUDGET_FACTOR: u64 = 8;

/// Own moves played with the book search: linear from 0 (opening 1) to 8
/// (opening 20), rounded to the nearest move.
pub fn book_moves(opening: u8) -> usize {
    let o = opening.clamp(1, 20) as usize;
    ((o - 1) * BOOK_MOVES_MAX * 2 + 19) / 38
}

/// True when the player of `e` plays its move in `pos` from opening
/// knowledge (never the referee, never a search without nodes).
pub fn is_book_move(e: &Effective, pos: &Position, limits: &Limits) -> bool {
    !e.referee && pos.history_len() / 2 < book_moves(e.opening) && limits.node_limit != Some(0)
}

/// The book search (`book`) or the referee search, on `tables`. The
/// tables are sized for the search and cleared before it; after a book
/// search they are cleared again, so that nothing of the free search leaks
/// into the player's own searches.
pub fn search(
    tables: &mut Tables,
    pos: &Position,
    e: &Effective,
    options: &EngineOptions,
    limits: &Limits,
    book: bool,
    monitor: &mut dyn SearchMonitor,
) -> CoreOutcome {
    // Referee settings on empty tables. The node cap of the search sizes
    // the tables, so nothing but the position, the cap and the pack level
    // decides the answer.
    let budget = if book {
        Budget::fixed(BOOK_BUDGET_FACTOR.saturating_mul(options.base_budget))
    } else {
        match limits.node_limit {
            Some(n) => Budget::fixed(n),
            None => Budget::UNLIMITED,
        }
    };
    let node_cap = (budget.hard != u64::MAX).then_some(budget.hard);
    let params = SearchParams::for_referee(e, options, node_cap);
    let eval = EvalParams::full();
    tables.fit(&params);
    tables.clear();
    let input = SearchInput {
        position: pos,
        eval: &eval,
        params,
        noise: Noise::SILENT,
        budget,
        max_depth: limits.max_depth,
        deadline: Deadline::from_limits(limits),
        report: !book,
        // A book move is still the player's move: the personality chooses
        // among the near-equal moves of the free search.
        style: book,
        searchmoves: limits.searchmoves.clone(),
    };
    let outcome = search::search(&input, tables, monitor);
    if book {
        tables.clear();
    }
    outcome.into_core()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn book_moves_are_linear_in_the_opening_ability() {
        assert_eq!(book_moves(1), 0);
        assert_eq!(book_moves(10), 4);
        assert_eq!(book_moves(20), 8);
        let mut prev = 0;
        for o in 1..=20u8 {
            let n = book_moves(o);
            assert!(n >= prev && n <= prev + 1, "opening {o}");
            prev = n;
        }
        assert_eq!(book_moves(0), 0);
        assert_eq!(book_moves(200), 8);
    }
}
