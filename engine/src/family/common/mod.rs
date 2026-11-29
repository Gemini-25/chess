//! The parts every league family shares (docs/m3-families.md, section 3).
//!
//! * `setup`: from the effective profile to noise widths, draw value, table
//!   sizes, pack level and style window (`PlayerSetup`);
//! * `game`: the state of the current game and the mental drop
//!   (`GameState`, `Pressure`);
//! * `budget`: the per-move node allowance and the search budget;
//! * `noise`: the deterministic noise of a player;
//! * `tt`: the transposition table;
//! * `style`: the personality choice among near-equal root moves;
//! * `book`: opening-knowledge moves and the referee search (alpha-beta
//!   searches for every family);
//! * `report`: the `info string` vocabulary and line order;
//! * `driver`: the order in which one move is handled (`FamilyCore`,
//!   `play_move`);
//! * `track`: game continuity (does a position continue the last one?);
//! * `scale`: centipawns and the Q scale, integer square roots.
//!
//! `alphabeta` re-exports `budget` (as `time`), `noise`, `tt` and `style`
//! under their Milestone 2 paths. The only dependency of `common` on
//! `alphabeta` is the search that `book` runs (and its `Tables`).

pub mod book;
pub mod budget;
pub mod driver;
pub mod game;
pub mod noise;
pub mod report;
pub mod scale;
pub mod setup;
pub mod style;
pub mod track;
pub mod tt;
