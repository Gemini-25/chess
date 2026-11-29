//! The Milestone 1 evaluator: material plus piece-square tables, integers
//! only (no floating point anywhere, so the result is identical on every
//! platform).
//!
//! The `baseline` family keeps using exactly this function, so its games
//! stay bit-identical to Milestone 1. The full evaluation (`eval::evaluate`)
//! uses these tables as its coarsest piece-square level (positional sense 1).

use crate::bitboard::bits;
use crate::position::Position;
use crate::types::{Color, PieceType};

/// Material values in centipawns, indexed by `PieceType::index()`.
pub const PIECE_VALUE: [i32; 6] = [100, 320, 330, 500, 900, 0];

/// Game-phase weight per piece type (24 = all minor/major pieces on board).
const PHASE_WEIGHT: [i32; 6] = [0, 1, 1, 2, 4, 0];
const MAX_PHASE: i32 = 24;

/// Evaluations are clamped to this bound so that they never collide with
/// mate scores.
pub const EVAL_LIMIT: i32 = 20_000;

// Piece-square tables written from White's point of view with rank 8 on the
// first line (Tomasz Michniewski's "simplified evaluation function").
#[rustfmt::skip]
const PAWN_PST: [i32; 64] = [
      0,   0,   0,   0,   0,   0,   0,   0,
     50,  50,  50,  50,  50,  50,  50,  50,
     10,  10,  20,  30,  30,  20,  10,  10,
      5,   5,  10,  25,  25,  10,   5,   5,
      0,   0,   0,  20,  20,   0,   0,   0,
      5,  -5, -10,   0,   0, -10,  -5,   5,
      5,  10,  10, -20, -20,  10,  10,   5,
      0,   0,   0,   0,   0,   0,   0,   0,
];
#[rustfmt::skip]
const KNIGHT_PST: [i32; 64] = [
    -50, -40, -30, -30, -30, -30, -40, -50,
    -40, -20,   0,   0,   0,   0, -20, -40,
    -30,   0,  10,  15,  15,  10,   0, -30,
    -30,   5,  15,  20,  20,  15,   5, -30,
    -30,   0,  15,  20,  20,  15,   0, -30,
    -30,   5,  10,  15,  15,  10,   5, -30,
    -40, -20,   0,   5,   5,   0, -20, -40,
    -50, -40, -30, -30, -30, -30, -40, -50,
];
#[rustfmt::skip]
const BISHOP_PST: [i32; 64] = [
    -20, -10, -10, -10, -10, -10, -10, -20,
    -10,   0,   0,   0,   0,   0,   0, -10,
    -10,   0,   5,  10,  10,   5,   0, -10,
    -10,   5,   5,  10,  10,   5,   5, -10,
    -10,   0,  10,  10,  10,  10,   0, -10,
    -10,  10,  10,  10,  10,  10,  10, -10,
    -10,   5,   0,   0,   0,   0,   5, -10,
    -20, -10, -10, -10, -10, -10, -10, -20,
];
#[rustfmt::skip]
const ROOK_PST: [i32; 64] = [
      0,   0,   0,   0,   0,   0,   0,   0,
      5,  10,  10,  10,  10,  10,  10,   5,
     -5,   0,   0,   0,   0,   0,   0,  -5,
     -5,   0,   0,   0,   0,   0,   0,  -5,
     -5,   0,   0,   0,   0,   0,   0,  -5,
     -5,   0,   0,   0,   0,   0,   0,  -5,
     -5,   0,   0,   0,   0,   0,   0,  -5,
      0,   0,   0,   5,   5,   0,   0,   0,
];
#[rustfmt::skip]
const QUEEN_PST: [i32; 64] = [
    -20, -10, -10,  -5,  -5, -10, -10, -20,
    -10,   0,   0,   0,   0,   0,   0, -10,
    -10,   0,   5,   5,   5,   5,   0, -10,
     -5,   0,   5,   5,   5,   5,   0,  -5,
      0,   0,   5,   5,   5,   5,   0,  -5,
    -10,   5,   5,   5,   5,   5,   0, -10,
    -10,   0,   5,   0,   0,   0,   0, -10,
    -20, -10, -10,  -5,  -5, -10, -10, -20,
];
#[rustfmt::skip]
pub(crate) const KING_MG_PST: [i32; 64] = [
    -30, -40, -40, -50, -50, -40, -40, -30,
    -30, -40, -40, -50, -50, -40, -40, -30,
    -30, -40, -40, -50, -50, -40, -40, -30,
    -30, -40, -40, -50, -50, -40, -40, -30,
    -20, -30, -30, -40, -40, -30, -30, -20,
    -10, -20, -20, -20, -20, -20, -20, -10,
     20,  20,   0,   0,   0,   0,  20,  20,
     20,  30,  10,   0,   0,  10,  30,  20,
];
#[rustfmt::skip]
pub(crate) const KING_EG_PST: [i32; 64] = [
    -50, -40, -30, -20, -20, -30, -40, -50,
    -30, -20, -10,   0,   0, -10, -20, -30,
    -30, -10,  20,  30,  30,  20, -10, -30,
    -30, -10,  30,  40,  40,  30, -10, -30,
    -30, -10,  30,  40,  40,  30, -10, -30,
    -30, -10,  20,  30,  30,  20, -10, -30,
    -30, -30,   0,   0,   0,   0, -30, -30,
    -50, -30, -30, -30, -30, -30, -30, -50,
];

pub(crate) const PST: [&[i32; 64]; 5] = [&PAWN_PST, &KNIGHT_PST, &BISHOP_PST, &ROOK_PST, &QUEEN_PST];

/// Table index of square `sq` for a piece of colour `c`.
#[inline(always)]
fn pst_index(c: Color, sq: u8) -> usize {
    match c {
        Color::White => (sq ^ 56) as usize,
        Color::Black => sq as usize,
    }
}

/// Static evaluation in centipawns from White's point of view.
pub fn evaluate_white(pos: &Position) -> i32 {
    let mut score = [0i32; 2];
    let mut phase = 0i32;
    for c in [Color::White, Color::Black] {
        let mut s = 0i32;
        for pt in [
            PieceType::Pawn,
            PieceType::Knight,
            PieceType::Bishop,
            PieceType::Rook,
            PieceType::Queen,
        ] {
            let table = PST[pt.index()];
            for sq in bits(pos.pieces(c, pt)) {
                s += PIECE_VALUE[pt.index()] + table[pst_index(c, sq)];
                phase += PHASE_WEIGHT[pt.index()];
            }
        }
        score[c.index()] = s;
    }
    let phase = phase.min(MAX_PHASE);
    for c in [Color::White, Color::Black] {
        let idx = pst_index(c, pos.king_square(c));
        let king = (KING_MG_PST[idx] * phase + KING_EG_PST[idx] * (MAX_PHASE - phase)) / MAX_PHASE;
        score[c.index()] += king;
    }
    (score[0] - score[1]).clamp(-EVAL_LIMIT, EVAL_LIMIT)
}

/// Static evaluation in centipawns from the side to move's point of view.
pub fn evaluate(pos: &Position) -> i32 {
    let w = evaluate_white(pos);
    match pos.side_to_move() {
        Color::White => w,
        Color::Black => -w,
    }
}
