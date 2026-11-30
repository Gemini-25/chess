//! CEC Engine core: chess rules, move generation, UCI front end, node-budget
//! clock and the family interface of the "Chess Engine Championship" league.
//!
//! Module map:
//! * `types`, `bitboard`, `attacks`, `zobrist` - primitives and tables
//! * `position`, `movegen`, `fen`, `san`, `perft` - rules and notation
//! * `eval` - static evaluation (integers only): the simple Milestone 1
//!   evaluator and the full evaluation with its parameters, endgame rules,
//!   exchange evaluation and style affinity
//! * `limits` - search limits and the node-budget clock
//! * `json`, `profile` - dependency-free JSON reader and engine profiles
//! * `family` - the interface every engine family implements, the
//!   Milestone 1 `baseline` family and the league's `alphabeta` family
//! * `uci` - protocol front end and league extensions
//! * `rng` - the only permitted source of randomness (seeded by `Seed`)
//! * `tuning` - development knobs of the screening builds (cargo feature
//!   `tuning`); league builds use the constants

pub mod attacks;
pub mod bitboard;
pub mod eval;
pub mod family;
pub mod fen;
pub mod json;
pub mod limits;
pub mod movegen;
pub mod perft;
pub mod position;
pub mod profile;
pub mod rng;
pub mod san;
pub mod tuning;
pub mod types;
pub mod uci;
pub mod zobrist;

pub use position::{Position, Status, START_FEN};
pub use types::{Color, Move, PieceType, Square};
