//! Attack tables.
//!
//! * Knight, king and pawn attacks are plain `const` tables.
//! * Rook and bishop attacks use magic bitboards. The magic multipliers are
//!   fixed constants (produced once by `tools/gen_magics.rs`), so the tables
//!   are identical on every platform and start-up never searches for magics.
//!   The constants are verified while the tables are filled.
//! * `between` / `line` tables are used for pins and check evasions.

use std::sync::LazyLock;

use crate::bitboard::Bitboard;
use crate::types::{Color, Square};

const fn gen_leaper(deltas: &[(i8, i8); 8]) -> [Bitboard; 64] {
    let mut table = [0u64; 64];
    let mut sq = 0usize;
    while sq < 64 {
        let f = (sq % 8) as i8;
        let r = (sq / 8) as i8;
        let mut i = 0;
        while i < 8 {
            let nf = f + deltas[i].0;
            let nr = r + deltas[i].1;
            if nf >= 0 && nf < 8 && nr >= 0 && nr < 8 {
                table[sq] |= 1u64 << (nr * 8 + nf);
            }
            i += 1;
        }
        sq += 1;
    }
    table
}

const fn gen_pawn(dr: i8) -> [Bitboard; 64] {
    let mut table = [0u64; 64];
    let mut sq = 0usize;
    while sq < 64 {
        let f = (sq % 8) as i8;
        let r = (sq / 8) as i8 + dr;
        if r >= 0 && r < 8 {
            if f > 0 {
                table[sq] |= 1u64 << (r * 8 + f - 1);
            }
            if f < 7 {
                table[sq] |= 1u64 << (r * 8 + f + 1);
            }
        }
        sq += 1;
    }
    table
}

pub static KNIGHT_ATTACKS: [Bitboard; 64] = gen_leaper(&[
    (1, 2),
    (2, 1),
    (2, -1),
    (1, -2),
    (-1, -2),
    (-2, -1),
    (-2, 1),
    (-1, 2),
]);

pub static KING_ATTACKS: [Bitboard; 64] = gen_leaper(&[
    (1, 0),
    (1, 1),
    (0, 1),
    (-1, 1),
    (-1, 0),
    (-1, -1),
    (0, -1),
    (1, -1),
]);

/// `PAWN_ATTACKS[colour][sq]`: squares attacked by a pawn of `colour` on `sq`.
pub static PAWN_ATTACKS: [[Bitboard; 64]; 2] = [gen_pawn(1), gen_pawn(-1)];

#[inline(always)]
pub fn knight_attacks(sq: Square) -> Bitboard {
    KNIGHT_ATTACKS[sq as usize]
}

#[inline(always)]
pub fn king_attacks(sq: Square) -> Bitboard {
    KING_ATTACKS[sq as usize]
}

#[inline(always)]
pub fn pawn_attacks(color: Color, sq: Square) -> Bitboard {
    PAWN_ATTACKS[color.index()][sq as usize]
}

const ROOK_DIRS: [(i32, i32); 4] = [(1, 0), (-1, 0), (0, 1), (0, -1)];
const BISHOP_DIRS: [(i32, i32); 4] = [(1, 1), (1, -1), (-1, 1), (-1, -1)];

/// Slow ray walk; used only to build the tables (and in tests).
pub fn slide_slow(sq: usize, occ: Bitboard, bishop: bool) -> Bitboard {
    let dirs = if bishop { &BISHOP_DIRS } else { &ROOK_DIRS };
    let mut out = 0u64;
    for &(df, dr) in dirs {
        let mut f = (sq % 8) as i32 + df;
        let mut r = (sq / 8) as i32 + dr;
        while (0..8).contains(&f) && (0..8).contains(&r) {
            let b = 1u64 << (r * 8 + f);
            out |= b;
            if occ & b != 0 {
                break;
            }
            f += df;
            r += dr;
        }
    }
    out
}

/// Relevant occupancy mask of a slider on `sq` (board edges excluded).
fn relevant_mask(sq: usize, bishop: bool) -> Bitboard {
    let dirs = if bishop { &BISHOP_DIRS } else { &ROOK_DIRS };
    let mut out = 0u64;
    for &(df, dr) in dirs {
        let mut f = (sq % 8) as i32 + df;
        let mut r = (sq / 8) as i32 + dr;
        while (0..8).contains(&(f + df)) && (0..8).contains(&(r + dr)) {
            out |= 1u64 << (r * 8 + f);
            f += df;
            r += dr;
        }
    }
    out
}

// Magic multipliers found by tools/gen_magics.rs (fixed seed 0x00C0FFEE20261129).
pub const ROOK_MAGICS: [u64; 64] = [
    0x0080108000204000, 0x0240022000100040, 0x0100102000084100, 0x2500046010003900,
    0x0600042008020010, 0xC080020004000180, 0x0880010000802200, 0x2080010010402080,
    0x0010800040002092, 0x0000401000200040, 0x0120802000801000, 0x2001000900201000,
    0xC804800400080080, 0x8002000402001009, 0x0112003200110844, 0x0206000201008064,
    0x0000208000804000, 0x0001020022008050, 0x8010048020018491, 0x0408808010000800,
    0x0500808004000800, 0x0025010008040002, 0x0100010100020004, 0x410612001040A401,
    0x2040002080004084, 0x0008200840005000, 0x2180200080801000, 0x1201002100100008,
    0x001C008080040800, 0x0002000200100409, 0x8204010400081002, 0x0001008200004104,
    0x4002400182800028, 0x5080408102002200, 0x0111084011002000, 0x0000500082800804,
    0x2208000400800880, 0x880200240E002850, 0x110A102104004812, 0x80400448A2001104,
    0x0040800040008022, 0x0010002000404016, 0x8415022000410018, 0x02B0100008008080,
    0x2210080100050010, 0x0002000400808002, 0x2282000104820008, 0x00000080491A0004,
    0x0140028004402880, 0x0280803040010900, 0xE101082000104100, 0x0020201001000900,
    0x0209008610080100, 0x0008020004008080, 0x000088B902100C00, 0x050C404104008A00,
    0x1004408000201903, 0x00A9082080420012, 0x1007000820001241, 0x0120E900208C9001,
    0x0022006005108802, 0x2583000804000A25, 0x0228081A10090084, 0x4800040042210886,
];
pub const BISHOP_MAGICS: [u64; 64] = [
    0x0241280200404100, 0x0922082A04025040, 0x1241020081020804, 0x0021204080C80200,
    0x0001104005001010, 0xC024242008040101, 0x0012420894400000, 0x0120104202602002,
    0x00120420088A0A80, 0x0021112108010040, 0x0900081214002120, 0x3400080841102400,
    0x9010440504428810, 0x8804108290402100, 0x4888006404044100, 0x2028882402080400,
    0x00100D200401882A, 0x09500C8210420089, 0x000800040800200D, 0x8108000082084100,
    0x0082000401210222, 0x0002024100808440, 0x0080818048484800, 0x08C4800020843080,
    0x4623880040100400, 0x0010501002049100, 0x0442080001004400, 0x0208080000820002,
    0x4004040000410040, 0x8C8106014900A080, 0x8000841010940400, 0x4083010004C410C0,
    0x0C02201000602204, 0xF08828488022020A, 0x0482080100020200, 0x2080400808208200,
    0x0010060A00006008, 0x0010102080044042, 0x0010213051820202, 0x2302008210210040,
    0x0401180230024200, 0x2084009884220800, 0x40001040B0001804, 0x00000A2018000102,
    0x08E020020C000080, 0x004200B000808102, 0x02C8083120414C00, 0x01A2040400840022,
    0x1204420804410408, 0x680080A821100000, 0x8045622205102000, 0x8800001042020181,
    0x0010801120220014, 0x4084085090008004, 0x802002040800A010, 0x18301012006E4060,
    0x0000520606200454, 0xA001060211043240, 0x510004002A01100E, 0x00000C4000208820,
    0x8203420042082210, 0x0A20002204100080, 0x0491062008020880, 0x10084150120E4300,
];

#[derive(Clone, Copy, Default)]
struct Magic {
    mask: Bitboard,
    magic: u64,
    shift: u32,
    offset: usize,
}

/// Run-time built slider tables (about 860 KiB), shared by the whole process.
pub struct SliderTables {
    rook: [Magic; 64],
    bishop: [Magic; 64],
    table: Vec<Bitboard>,
    between: Vec<Bitboard>,
    line: Vec<Bitboard>,
}

impl SliderTables {
    fn build() -> SliderTables {
        let mut t = SliderTables {
            rook: [Magic::default(); 64],
            bishop: [Magic::default(); 64],
            table: Vec::new(),
            between: vec![0u64; 64 * 64],
            line: vec![0u64; 64 * 64],
        };
        for bishop in [false, true] {
            for sq in 0..64usize {
                let mask = relevant_mask(sq, bishop);
                let bits = mask.count_ones();
                let magic = if bishop {
                    BISHOP_MAGICS[sq]
                } else {
                    ROOK_MAGICS[sq]
                };
                let entry = Magic {
                    mask,
                    magic,
                    shift: 64 - bits,
                    offset: t.table.len(),
                };
                let size = 1usize << bits;
                // `u64::MAX` marks an unused slot: no attack set contains the
                // slider's own square, so it can never be a real value.
                t.table.resize(entry.offset + size, u64::MAX);
                let mut sub = 0u64;
                loop {
                    let idx = entry.offset + (sub.wrapping_mul(magic) >> entry.shift) as usize;
                    let att = slide_slow(sq, sub, bishop);
                    let slot = t.table[idx];
                    assert!(
                        slot == u64::MAX || slot == att,
                        "invalid magic constant for square {sq}"
                    );
                    t.table[idx] = att;
                    sub = sub.wrapping_sub(mask) & mask;
                    if sub == 0 {
                        break;
                    }
                }
                if bishop {
                    t.bishop[sq] = entry;
                } else {
                    t.rook[sq] = entry;
                }
            }
        }
        for a in 0..64usize {
            for b in 0..64usize {
                if a == b {
                    continue;
                }
                let (ba, bb) = (1u64 << a, 1u64 << b);
                for bishop in [false, true] {
                    if slide_slow(a, 0, bishop) & bb != 0 {
                        t.line[a * 64 + b] =
                            (slide_slow(a, 0, bishop) & slide_slow(b, 0, bishop)) | ba | bb;
                        t.between[a * 64 + b] =
                            slide_slow(a, bb, bishop) & slide_slow(b, ba, bishop);
                    }
                }
            }
        }
        t
    }

    #[inline(always)]
    pub fn rook(&self, sq: Square, occ: Bitboard) -> Bitboard {
        let m = &self.rook[sq as usize];
        self.table[m.offset + ((occ & m.mask).wrapping_mul(m.magic) >> m.shift) as usize]
    }

    #[inline(always)]
    pub fn bishop(&self, sq: Square, occ: Bitboard) -> Bitboard {
        let m = &self.bishop[sq as usize];
        self.table[m.offset + ((occ & m.mask).wrapping_mul(m.magic) >> m.shift) as usize]
    }

    #[inline(always)]
    pub fn queen(&self, sq: Square, occ: Bitboard) -> Bitboard {
        self.rook(sq, occ) | self.bishop(sq, occ)
    }

    /// Squares strictly between `a` and `b` when they share a rank, file or
    /// diagonal; empty otherwise.
    #[inline(always)]
    pub fn between(&self, a: Square, b: Square) -> Bitboard {
        self.between[(a as usize) * 64 + (b as usize)]
    }

    /// The whole line (edge to edge, both squares included) through `a` and
    /// `b` when they are aligned; empty otherwise.
    #[inline(always)]
    pub fn line(&self, a: Square, b: Square) -> Bitboard {
        self.line[(a as usize) * 64 + (b as usize)]
    }
}

static SLIDERS: LazyLock<SliderTables> = LazyLock::new(SliderTables::build);

/// Shared slider tables (built on first use).
#[inline(always)]
pub fn tables() -> &'static SliderTables {
    &SLIDERS
}

#[inline(always)]
pub fn rook_attacks(sq: Square, occ: Bitboard) -> Bitboard {
    tables().rook(sq, occ)
}

#[inline(always)]
pub fn bishop_attacks(sq: Square, occ: Bitboard) -> Bitboard {
    tables().bishop(sq, occ)
}

#[inline(always)]
pub fn queen_attacks(sq: Square, occ: Bitboard) -> Bitboard {
    tables().queen(sq, occ)
}

#[inline(always)]
pub fn between(a: Square, b: Square) -> Bitboard {
    tables().between(a, b)
}

#[inline(always)]
pub fn line(a: Square, b: Square) -> Bitboard {
    tables().line(a, b)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::rng::SplitMix64;

    #[test]
    fn leaper_tables() {
        assert_eq!(knight_attacks(0), (1u64 << 10) | (1u64 << 17));
        assert_eq!(knight_attacks(27).count_ones(), 8);
        assert_eq!(king_attacks(0), (1u64 << 1) | (1u64 << 8) | (1u64 << 9));
        assert_eq!(king_attacks(27).count_ones(), 8);
        assert_eq!(pawn_attacks(Color::White, 8), 1u64 << 17);
        assert_eq!(pawn_attacks(Color::Black, 55), 1u64 << 46);
        assert_eq!(pawn_attacks(Color::White, 60), 0);
        assert_eq!(pawn_attacks(Color::Black, 3), 0);
    }

    #[test]
    fn magic_lookups_match_ray_walks() {
        let mut rng = SplitMix64::new(7);
        for sq in 0..64u8 {
            for _ in 0..500 {
                let occ = rng.next_u64() & rng.next_u64();
                assert_eq!(rook_attacks(sq, occ), slide_slow(sq as usize, occ, false));
                assert_eq!(bishop_attacks(sq, occ), slide_slow(sq as usize, occ, true));
            }
            assert_eq!(rook_attacks(sq, 0).count_ones(), 14);
        }
    }

    #[test]
    fn between_and_line() {
        // a1-h8 diagonal
        assert_eq!(between(0, 63).count_ones(), 6);
        assert_eq!(line(0, 63).count_ones(), 8);
        // e1-e8 file
        assert_eq!(between(4, 60).count_ones(), 6);
        assert_eq!(line(4, 12), line(4, 60));
        // adjacent squares: nothing between, but aligned
        assert_eq!(between(4, 5), 0);
        assert_eq!(line(4, 5), 0xFF);
        // not aligned
        assert_eq!(between(0, 10), 0);
        assert_eq!(line(0, 10), 0);
    }
}
