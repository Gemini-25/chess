//! Bitboard constants and helpers. Bit `n` of a bitboard is square `n`
//! (`a1 = 0` ... `h8 = 63`).

use crate::types::Square;

pub type Bitboard = u64;

pub const FILE_A: Bitboard = 0x0101_0101_0101_0101;
pub const FILE_H: Bitboard = 0x8080_8080_8080_8080;
pub const RANK_1: Bitboard = 0x0000_0000_0000_00FF;
pub const RANK_8: Bitboard = 0xFF00_0000_0000_0000;
/// Light squares (b1, d1, ... a2, ...).
pub const LIGHT_SQUARES: Bitboard = 0x55AA_55AA_55AA_55AA;
/// Dark squares (a1, c1, ...).
pub const DARK_SQUARES: Bitboard = 0xAA55_AA55_AA55_AA55;

/// Single-square bitboard. `sq` must be below 64.
#[inline(always)]
pub const fn bit(sq: Square) -> Bitboard {
    1u64 << sq
}

/// Index of the least significant set bit (64 for an empty bitboard).
#[inline(always)]
pub const fn lsb(bb: Bitboard) -> Square {
    bb.trailing_zeros() as Square
}

#[inline(always)]
pub const fn more_than_one(bb: Bitboard) -> bool {
    bb & bb.wrapping_sub(1) != 0
}

/// Iterator over the squares of a bitboard, lowest square first.
#[derive(Clone, Copy)]
pub struct Bits(pub Bitboard);

impl Iterator for Bits {
    type Item = Square;

    #[inline(always)]
    fn next(&mut self) -> Option<Square> {
        if self.0 == 0 {
            None
        } else {
            let sq = self.0.trailing_zeros() as Square;
            self.0 &= self.0 - 1;
            Some(sq)
        }
    }
}

#[inline(always)]
pub const fn bits(bb: Bitboard) -> Bits {
    Bits(bb)
}
