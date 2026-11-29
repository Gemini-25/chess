//! Bitboard masks and small geometry helpers used by the evaluation.
//! Everything here is a `const` table or a pure function of its arguments.

use crate::bitboard::{Bitboard, FILE_A, FILE_H, RANK_1};
use crate::types::{Color, Square};

pub const FILES: [Bitboard; 8] = [
    FILE_A,
    FILE_A << 1,
    FILE_A << 2,
    FILE_A << 3,
    FILE_A << 4,
    FILE_A << 5,
    FILE_A << 6,
    FILE_A << 7,
];

pub const RANKS: [Bitboard; 8] = [
    RANK_1,
    RANK_1 << 8,
    RANK_1 << 16,
    RANK_1 << 24,
    RANK_1 << 32,
    RANK_1 << 40,
    RANK_1 << 48,
    RANK_1 << 56,
];

/// Files next to file `f` (one or two files).
pub const ADJACENT_FILES: [Bitboard; 8] = {
    let mut t = [0u64; 8];
    let mut f = 0;
    while f < 8 {
        if f > 0 {
            t[f] |= FILES[f - 1];
        }
        if f < 7 {
            t[f] |= FILES[f + 1];
        }
        f += 1;
    }
    t
};

/// The four centre files c-f.
pub const CENTER_FILES: Bitboard = FILES[2] | FILES[3] | FILES[4] | FILES[5];
/// Queen-side files a-c and king-side files f-h (the "wings").
pub const QUEEN_WING: Bitboard = FILES[0] | FILES[1] | FILES[2];
pub const KING_WING: Bitboard = FILES[5] | FILES[6] | FILES[7];

/// All squares on ranks strictly in front of `sq` from `c`'s point of view.
const fn forward_ranks(c: usize, sq: usize) -> Bitboard {
    let r = sq / 8;
    let mut out = 0u64;
    let mut i = 0;
    while i < 8 {
        let ahead = if c == 0 { i > r } else { i < r };
        if ahead {
            out |= RANKS[i];
        }
        i += 1;
    }
    out
}

/// `FORWARD_RANKS[c][sq]`: every square on a rank in front of `sq`.
pub static FORWARD_RANKS: [[Bitboard; 64]; 2] = {
    let mut t = [[0u64; 64]; 2];
    let mut c = 0;
    while c < 2 {
        let mut sq = 0;
        while sq < 64 {
            t[c][sq] = forward_ranks(c, sq);
            sq += 1;
        }
        c += 1;
    }
    t
};

/// `FORWARD_FILE[c][sq]`: the squares in front of `sq` on its own file.
pub static FORWARD_FILE: [[Bitboard; 64]; 2] = {
    let mut t = [[0u64; 64]; 2];
    let mut c = 0;
    while c < 2 {
        let mut sq = 0;
        while sq < 64 {
            t[c][sq] = forward_ranks(c, sq) & FILES[sq % 8];
            sq += 1;
        }
        c += 1;
    }
    t
};

/// `ATTACK_SPAN[c][sq]`: the squares a pawn of colour `c` on `sq` could ever
/// attack while advancing (adjacent files, ranks in front).
pub static ATTACK_SPAN: [[Bitboard; 64]; 2] = {
    let mut t = [[0u64; 64]; 2];
    let mut c = 0;
    while c < 2 {
        let mut sq = 0;
        while sq < 64 {
            t[c][sq] = forward_ranks(c, sq) & ADJACENT_FILES[sq % 8];
            sq += 1;
        }
        c += 1;
    }
    t
};

/// `PASSED_MASK[c][sq]`: no enemy pawn here means the pawn on `sq` is passed.
pub static PASSED_MASK: [[Bitboard; 64]; 2] = {
    let mut t = [[0u64; 64]; 2];
    let mut c = 0;
    while c < 2 {
        let mut sq = 0;
        while sq < 64 {
            t[c][sq] = forward_ranks(c, sq) & (FILES[sq % 8] | ADJACENT_FILES[sq % 8]);
            sq += 1;
        }
        c += 1;
    }
    t
};

/// Chebyshev (king-move) distance between two squares.
pub static DISTANCE: [[u8; 64]; 64] = {
    let mut t = [[0u8; 64]; 64];
    let mut a = 0;
    while a < 64 {
        let mut b = 0;
        while b < 64 {
            let df = (a % 8) as i32 - (b % 8) as i32;
            let dr = (a / 8) as i32 - (b / 8) as i32;
            let df = if df < 0 { -df } else { df };
            let dr = if dr < 0 { -dr } else { dr };
            t[a][b] = if df > dr { df as u8 } else { dr as u8 };
            b += 1;
        }
        a += 1;
    }
    t
};

#[inline(always)]
pub fn distance(a: Square, b: Square) -> i32 {
    DISTANCE[(a & 63) as usize][(b & 63) as usize] as i32
}

/// Manhattan (taxi) distance between two squares.
#[inline(always)]
pub fn manhattan(a: Square, b: Square) -> i32 {
    let df = (a & 7) as i32 - (b & 7) as i32;
    let dr = ((a >> 3) & 7) as i32 - ((b >> 3) & 7) as i32;
    df.abs() + dr.abs()
}

/// Rank of `sq` counted from `c`'s own back rank (0 = first rank).
#[inline(always)]
pub const fn rel_rank(c: Color, sq: Square) -> u8 {
    match c {
        Color::White => (sq >> 3) & 7,
        Color::Black => 7 - ((sq >> 3) & 7),
    }
}

/// `sq` seen from `c`'s side of the board (rank-flipped for Black).
#[inline(always)]
pub const fn rel_sq(c: Color, sq: Square) -> Square {
    match c {
        Color::White => sq & 63,
        Color::Black => (sq & 63) ^ 56,
    }
}

/// Rank mask by relative rank index.
#[inline(always)]
pub const fn rel_rank_bb(c: Color, r: usize) -> Bitboard {
    match c {
        Color::White => RANKS[r & 7],
        Color::Black => RANKS[7 - (r & 7)],
    }
}

/// One step toward the enemy side.
#[inline(always)]
pub const fn shift_up(c: Color, bb: Bitboard) -> Bitboard {
    match c {
        Color::White => bb << 8,
        Color::Black => bb >> 8,
    }
}

/// One step toward the own side.
#[inline(always)]
pub const fn shift_down(c: Color, bb: Bitboard) -> Bitboard {
    match c {
        Color::White => bb >> 8,
        Color::Black => bb << 8,
    }
}

/// All squares attacked by the pawns in `pawns` (colour `c`).
#[inline(always)]
pub const fn pawn_attacks_bb(c: Color, pawns: Bitboard) -> Bitboard {
    match c {
        Color::White => ((pawns & !FILE_A) << 7) | ((pawns & !FILE_H) << 9),
        Color::Black => ((pawns & !FILE_A) >> 9) | ((pawns & !FILE_H) >> 7),
    }
}

/// Squares attacked by two pawns of colour `c` at once.
#[inline(always)]
pub const fn pawn_double_attacks_bb(c: Color, pawns: Bitboard) -> Bitboard {
    match c {
        Color::White => ((pawns & !FILE_A) << 7) & ((pawns & !FILE_H) << 9),
        Color::Black => ((pawns & !FILE_A) >> 9) & ((pawns & !FILE_H) >> 7),
    }
}

/// The square in front of `sq` for colour `c`. Only valid for squares that
/// are not on `c`'s last rank (pawns never are).
#[inline(always)]
pub const fn square_up(c: Color, sq: Square) -> Square {
    match c {
        Color::White => (sq + 8) & 63,
        Color::Black => sq.wrapping_sub(8) & 63,
    }
}

/// The square of `bb` closest to `c`'s own back rank (`bb` must not be empty).
#[inline(always)]
pub const fn rearmost(c: Color, bb: Bitboard) -> Square {
    match c {
        Color::White => (bb.trailing_zeros() as Square) & 63,
        Color::Black => (63 - bb.leading_zeros() as Square) & 63,
    }
}

/// The square of `bb` farthest from `c`'s own back rank (`bb` not empty).
#[inline(always)]
pub const fn frontmost(c: Color, bb: Bitboard) -> Square {
    rearmost(c.flip(), bb)
}

#[inline(always)]
pub const fn popcount(bb: Bitboard) -> i32 {
    bb.count_ones() as i32
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::bitboard::bit;
    use crate::types::parse_square;

    fn sq(name: &str) -> Square {
        parse_square(name).unwrap()
    }

    #[test]
    fn spans() {
        let e4 = sq("e4") as usize;
        assert_eq!(FORWARD_FILE[0][e4], bit(sq("e5")) | bit(sq("e6")) | bit(sq("e7")) | bit(sq("e8")));
        assert_eq!(FORWARD_FILE[1][e4], bit(sq("e3")) | bit(sq("e2")) | bit(sq("e1")));
        assert_eq!(PASSED_MASK[0][sq("a6") as usize], bit(sq("a7")) | bit(sq("a8")) | bit(sq("b7")) | bit(sq("b8")));
        assert_eq!(ATTACK_SPAN[1][sq("h3") as usize], bit(sq("g2")) | bit(sq("g1")));
        assert_eq!(FORWARD_RANKS[0][sq("c7") as usize], RANKS[7]);
        assert_eq!(FORWARD_RANKS[1][sq("c1") as usize], 0);
    }

    #[test]
    fn mirrored_tables_agree() {
        // Every colour-dependent table is the rank mirror of the other colour.
        for s in 0..64u8 {
            let m = (s ^ 56) as usize;
            let s = s as usize;
            assert_eq!(FORWARD_FILE[0][s].swap_bytes(), FORWARD_FILE[1][m]);
            assert_eq!(PASSED_MASK[0][s].swap_bytes(), PASSED_MASK[1][m]);
            assert_eq!(ATTACK_SPAN[0][s].swap_bytes(), ATTACK_SPAN[1][m]);
            assert_eq!(FORWARD_RANKS[0][s].swap_bytes(), FORWARD_RANKS[1][m]);
        }
    }

    #[test]
    fn geometry() {
        assert_eq!(distance(sq("a1"), sq("h8")), 7);
        assert_eq!(distance(sq("e4"), sq("f6")), 2);
        assert_eq!(manhattan(sq("a1"), sq("h8")), 14);
        assert_eq!(rel_rank(Color::White, sq("e2")), 1);
        assert_eq!(rel_rank(Color::Black, sq("e7")), 1);
        assert_eq!(rel_sq(Color::Black, sq("g8")), sq("g1"));
        assert_eq!(square_up(Color::White, sq("e2")), sq("e3"));
        assert_eq!(square_up(Color::Black, sq("e7")), sq("e6"));
        let two = bit(sq("c3")) | bit(sq("c6"));
        assert_eq!(rearmost(Color::White, two), sq("c3"));
        assert_eq!(rearmost(Color::Black, two), sq("c6"));
        assert_eq!(frontmost(Color::White, two), sq("c6"));
        assert_eq!(
            pawn_attacks_bb(Color::White, bit(sq("a2")) | bit(sq("h2"))),
            bit(sq("b3")) | bit(sq("g3"))
        );
        assert_eq!(
            pawn_attacks_bb(Color::Black, bit(sq("a7")) | bit(sq("e5"))),
            bit(sq("b6")) | bit(sq("d4")) | bit(sq("f4"))
        );
        assert_eq!(
            pawn_double_attacks_bb(Color::White, bit(sq("c4")) | bit(sq("e4"))),
            bit(sq("d5"))
        );
        assert_eq!(shift_up(Color::Black, RANKS[4]), RANKS[3]);
        assert_eq!(shift_down(Color::Black, RANKS[4]), RANKS[5]);
        assert_eq!(rel_rank_bb(Color::Black, 1), RANKS[6]);
    }
}
