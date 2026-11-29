//! Material values and piece-square tables of the full evaluation.
//!
//! Two sets exist:
//! * the coarse set is the Milestone 1 evaluator (`eval::simple`): flat
//!   material values and Michniewski's simplified tables, where only the king
//!   table differs between middlegame and endgame;
//! * the refined set below has separate middlegame and endgame values for
//!   every piece and is milder, because mobility, king safety, passed pawns
//!   and the other terms carry the rest of the knowledge.
//!
//! `EvalParams` blends the two according to the positional-sense level
//! (quality 0 = coarse, 1 = half way, 2 = refined).

use super::score::{s, Score};
use super::simple;

/// Coarse material values (identical to `simple::PIECE_VALUE`).
pub const MATERIAL_COARSE: [Score; 6] = [
    s(100, 100),
    s(320, 320),
    s(330, 330),
    s(500, 500),
    s(900, 900),
    s(0, 0),
];

/// Refined material values (middlegame, endgame).
pub const MATERIAL_REFINED: [Score; 6] = [
    s(90, 110),
    s(335, 320),
    s(340, 335),
    s(500, 540),
    s(1000, 1000),
    s(0, 0),
];

/// Bonus for owning bishops on both square colours.
pub const BISHOP_PAIR: Score = s(30, 50);

// The refined tables are written for files a-d with rank 8 on the first
// line; files e-h mirror them. Values are relative to the material value.
type Half = [[i32; 4]; 8];

#[rustfmt::skip]
const PAWN_MG: Half = [
    [  0,   0,   0,   0],
    [ 20,  30,  35,  40],
    [  5,  12,  20,  28],
    [ -5,   3,  10,  22],
    [-10,  -2,   6,  20],
    [-10,  -4,   0,   4],
    [-10,   0,  -2, -14],
    [  0,   0,   0,   0],
];
#[rustfmt::skip]
const PAWN_EG: Half = [
    [  0,   0,   0,   0],
    [ 45,  42,  40,  40],
    [ 28,  26,  24,  24],
    [ 14,  12,  10,  10],
    [  6,   4,   2,   2],
    [  2,   0,   0,   0],
    [  2,   0,   0,   0],
    [  0,   0,   0,   0],
];
#[rustfmt::skip]
const KNIGHT_MG: Half = [
    [-60, -30, -20, -15],
    [-30, -12,   5,  10],
    [-15,  10,  25,  30],
    [-10,  10,  22,  30],
    [-10,   5,  15,  22],
    [-20,  -2,  10,  12],
    [-30, -15,  -2,   0],
    [-50, -25, -20, -15],
];
#[rustfmt::skip]
const KNIGHT_EG: Half = [
    [-40, -25, -15, -10],
    [-25, -10,  -2,   5],
    [-15,  -2,   8,  15],
    [-10,   2,  14,  20],
    [-10,   2,  14,  20],
    [-15,  -4,   6,  14],
    [-25, -12,  -4,   2],
    [-40, -28, -18, -12],
];
#[rustfmt::skip]
const BISHOP_MG: Half = [
    [-20, -10, -12, -12],
    [-10,   2,   0,   0],
    [ -5,   5,   8,   8],
    [ -5,   6,  10,  16],
    [ -4,   8,  10,  16],
    [ -2,  10,  10,   8],
    [  0,  12,   4,   2],
    [-15,  -5, -12, -10],
];
#[rustfmt::skip]
const BISHOP_EG: Half = [
    [-15, -10,  -8,  -5],
    [-10,  -4,  -2,   0],
    [ -6,   0,   4,   6],
    [ -4,   2,   8,  10],
    [ -4,   2,   8,  10],
    [ -6,   0,   4,   6],
    [-10,  -4,  -2,   0],
    [-15, -10,  -8,  -5],
];
#[rustfmt::skip]
const ROOK_MG: Half = [
    [  5,   5,   8,  10],
    [ 10,  14,  16,  18],
    [ -4,   0,   4,   6],
    [ -6,  -2,   2,   4],
    [ -8,  -4,   0,   4],
    [-10,  -5,   0,   4],
    [-12,  -6,  -2,   2],
    [ -6,  -4,   2,   8],
];
#[rustfmt::skip]
const ROOK_EG: Half = [
    [  4,   4,   4,   4],
    [  8,   8,   8,   8],
    [  2,   2,   2,   2],
    [  0,   0,   0,   0],
    [  0,   0,   0,   0],
    [ -2,  -2,  -2,  -2],
    [ -4,  -4,  -4,  -4],
    [ -4,  -2,   0,   0],
];
#[rustfmt::skip]
const QUEEN_MG: Half = [
    [-10,  -5,  -5,  -2],
    [ -8,  -4,   0,   0],
    [ -5,   0,   4,   4],
    [ -4,   0,   4,   6],
    [ -4,   0,   4,   6],
    [ -5,   2,   4,   4],
    [ -8,   0,   4,   4],
    [-12,  -8,  -5,   2],
];
#[rustfmt::skip]
const QUEEN_EG: Half = [
    [-20, -12,  -8,  -4],
    [-12,  -4,   0,   4],
    [ -8,   0,   8,  12],
    [ -4,   4,  12,  18],
    [ -4,   4,  12,  18],
    [ -8,   0,   8,  12],
    [-12,  -4,   0,   4],
    [-20, -12,  -8,  -4],
];
#[rustfmt::skip]
const KING_MG: Half = [
    [-70, -70, -70, -70],
    [-60, -60, -60, -60],
    [-50, -50, -50, -50],
    [-40, -45, -50, -55],
    [-30, -35, -40, -50],
    [-10, -15, -30, -35],
    [ 15,  15, -10, -25],
    [ 25,  35,  10,  -5],
];
#[rustfmt::skip]
const KING_EG: Half = [
    [-50, -30, -20, -15],
    [-30, -10,   0,   8],
    [-20,   0,  15,  22],
    [-15,   8,  22,  32],
    [-15,   8,  22,  32],
    [-20,   0,  15,  22],
    [-30, -10,   0,   8],
    [-50, -30, -20, -15],
];

const REFINED: [(Half, Half); 6] = [
    (PAWN_MG, PAWN_EG),
    (KNIGHT_MG, KNIGHT_EG),
    (BISHOP_MG, BISHOP_EG),
    (ROOK_MG, ROOK_EG),
    (QUEEN_MG, QUEEN_EG),
    (KING_MG, KING_EG),
];

/// Refined value of piece type `pt` on `sq` (`a1 = 0`, White's point of view).
const fn refined(pt: usize, sq: usize) -> Score {
    let file = sq % 8;
    let rank = sq / 8;
    let col = if file < 4 { file } else { 7 - file };
    let row = 7 - rank;
    Score {
        mg: REFINED[pt].0[row][col],
        eg: REFINED[pt].1[row][col],
    }
}

/// Coarse value of piece type `pt` on `sq` (`a1 = 0`, White's point of view).
const fn coarse(pt: usize, sq: usize) -> Score {
    // The simple tables are stored with rank 8 first.
    let idx = sq ^ 56;
    if pt == 5 {
        Score {
            mg: simple::KING_MG_PST[idx],
            eg: simple::KING_EG_PST[idx],
        }
    } else {
        let v = simple::PST[pt][idx];
        Score { mg: v, eg: v }
    }
}

/// Number of piece-square quality steps (0 = coarse ... 2 = refined).
pub const PST_QUALITY_MAX: u8 = 2;

/// Piece-square tables for quality `q`, indexed `[piece type][square]` with
/// `a1 = 0` from White's point of view (Black looks up `sq ^ 56`).
pub fn build_pst(q: u8) -> [[Score; 64]; 6] {
    let q = q.min(PST_QUALITY_MAX) as i32;
    let max = PST_QUALITY_MAX as i32;
    let mut t = [[Score::ZERO; 64]; 6];
    for (pt, row) in t.iter_mut().enumerate() {
        for (sq, cell) in row.iter_mut().enumerate() {
            let c = coarse(pt, sq);
            let r = refined(pt, sq);
            *cell = Score {
                mg: (c.mg * (max - q) + r.mg * q) / max,
                eg: (c.eg * (max - q) + r.eg * q) / max,
            };
        }
    }
    t
}

/// Material values for piece-square quality `q` (same blend as the tables).
pub fn build_material(q: u8) -> [Score; 6] {
    let q = q.min(PST_QUALITY_MAX) as i32;
    let max = PST_QUALITY_MAX as i32;
    let mut m = [Score::ZERO; 6];
    for (pt, cell) in m.iter_mut().enumerate() {
        let c = MATERIAL_COARSE[pt];
        let r = MATERIAL_REFINED[pt];
        *cell = Score {
            mg: (c.mg * (max - q) + r.mg * q) / max,
            eg: (c.eg * (max - q) + r.eg * q) / max,
        };
    }
    m
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coarse_tables_are_the_simple_evaluator() {
        let t = build_pst(0);
        // a2 pawn, d4 pawn, g1 knight, e1 king in the simple tables.
        assert_eq!(t[0][8], s(5, 5));
        assert_eq!(t[0][27], s(20, 20));
        assert_eq!(t[1][6], s(-40, -40));
        assert_eq!(t[5][4], s(0, -30));
        assert_eq!(build_material(0), MATERIAL_COARSE);
        for (pt, v) in simple::PIECE_VALUE.iter().enumerate() {
            assert_eq!(MATERIAL_COARSE[pt], s(*v, *v));
        }
    }

    #[test]
    fn refined_tables_are_left_right_symmetric() {
        let t = build_pst(PST_QUALITY_MAX);
        for row in t.iter() {
            for sq in 0..64usize {
                assert_eq!(row[sq], row[sq ^ 7]);
            }
        }
        // d4 pawn and g1 king of the refined set.
        assert_eq!(t[0][27], s(20, 2));
        assert_eq!(t[5][6], s(35, -30));
        assert_eq!(build_material(PST_QUALITY_MAX), MATERIAL_REFINED);
    }

    #[test]
    fn blend_lies_between_the_two_sets() {
        let lo = build_pst(0);
        let mid = build_pst(1);
        let hi = build_pst(2);
        for pt in 0..6 {
            for sq in 0..64 {
                for (a, m, b) in [
                    (lo[pt][sq].mg, mid[pt][sq].mg, hi[pt][sq].mg),
                    (lo[pt][sq].eg, mid[pt][sq].eg, hi[pt][sq].eg),
                ] {
                    assert!(m >= a.min(b) && m <= a.max(b));
                }
            }
        }
    }

    #[test]
    fn no_pawn_values_on_the_back_ranks() {
        for q in 0..=PST_QUALITY_MAX {
            let t = build_pst(q);
            for file in 0..8 {
                assert_eq!(t[0][file], Score::ZERO);
                assert_eq!(t[0][56 + file], Score::ZERO);
            }
        }
    }
}
