//! Exact knowledge of king and pawn against king.
//!
//! The table is built once, on first use, by retrograde analysis: every
//! position is classified from its successors until nothing changes. It
//! covers a white pawn on files a-d (the other half of the board is the
//! file mirror, a black pawn the rank mirror with colours swapped), both
//! kings anywhere and either side to move: 24 * 64 * 64 * 2 = 196,608
//! positions. The construction uses integers only and has no input, so the
//! table is identical on every platform and in every process.

use std::sync::LazyLock;

use crate::attacks::{king_attacks, pawn_attacks};
use crate::bitboard::{bit, bits};
use crate::types::{file_of, rank_of, Color, Square};

use super::masks::distance;

const POSITIONS: usize = 24 * 64 * 64 * 2;

const INVALID: u8 = 0;
const UNKNOWN: u8 = 1;
const DRAW: u8 = 2;
const WIN: u8 = 4;

/// Index of a position. `stm` 0 = the side with the pawn (White) to move.
/// `psq` must be on files a-d and ranks 2-7.
#[inline(always)]
fn index(stm: usize, wk: usize, bk: usize, psq: usize) -> usize {
    let slot = (psq % 8) + (psq / 8 - 1) * 4;
    wk | (bk << 6) | (stm << 12) | (slot << 13)
}

/// Classification that needs no look-ahead.
fn initial(stm: usize, wk: usize, bk: usize, psq: usize) -> u8 {
    let (wks, bks, ps) = (wk as Square, bk as Square, psq as Square);
    if distance(wks, bks) <= 1 || wk == psq || bk == psq {
        return INVALID;
    }
    let pawn_att = pawn_attacks(Color::White, ps);
    if stm == 0 {
        // Black would be in check with White to move.
        if pawn_att & bit(bks) != 0 {
            return INVALID;
        }
        // The pawn promotes at once and the new piece is safe.
        if rank_of(ps) == 6 {
            let promo = ps + 8;
            if wks != promo && (distance(bks, promo) > 1 || distance(wks, promo) == 1) {
                return WIN;
            }
        }
        UNKNOWN
    } else {
        let black_moves = king_attacks(bks) & !(king_attacks(wks) | pawn_att);
        // Stalemate, or the pawn falls.
        if black_moves == 0 || black_moves & bit(ps) != 0 {
            return DRAW;
        }
        UNKNOWN
    }
}

/// Classification from the successors; `UNKNOWN` while undecided.
fn classify(db: &[u8], stm: usize, wk: usize, bk: usize, psq: usize) -> u8 {
    let mut seen = INVALID;
    if stm == 0 {
        for to in bits(king_attacks(wk as Square)) {
            seen |= db[index(1, to as usize, bk, psq)];
        }
        if psq / 8 < 6 {
            let one = psq + 8;
            seen |= db[index(1, wk, bk, one)];
            if psq / 8 == 1 && one != wk && one != bk {
                seen |= db[index(1, wk, bk, one + 8)];
            }
        }
        if seen & WIN != 0 {
            WIN
        } else if seen & UNKNOWN != 0 {
            UNKNOWN
        } else {
            DRAW
        }
    } else {
        for to in bits(king_attacks(bk as Square)) {
            seen |= db[index(0, wk, to as usize, psq)];
        }
        if seen & DRAW != 0 {
            DRAW
        } else if seen & UNKNOWN != 0 {
            UNKNOWN
        } else {
            WIN
        }
    }
}

struct Bitbase {
    /// One bit per position: set = the side with the pawn wins.
    wins: Vec<u64>,
    win_count: u32,
}

fn build() -> Bitbase {
    let mut db = vec![INVALID; POSITIONS];
    let squares = |slot: usize| (slot % 4) + (slot / 4 + 1) * 8;
    for slot in 0..24 {
        let psq = squares(slot);
        for stm in 0..2 {
            for wk in 0..64 {
                for bk in 0..64 {
                    db[index(stm, wk, bk, psq)] = initial(stm, wk, bk, psq);
                }
            }
        }
    }
    loop {
        let mut changed = false;
        for slot in 0..24 {
            let psq = squares(slot);
            for stm in 0..2 {
                for wk in 0..64 {
                    for bk in 0..64 {
                        let idx = index(stm, wk, bk, psq);
                        if db[idx] == UNKNOWN {
                            let r = classify(&db, stm, wk, bk, psq);
                            if r != UNKNOWN {
                                db[idx] = r;
                                changed = true;
                            }
                        }
                    }
                }
            }
        }
        if !changed {
            break;
        }
    }
    // Whatever is still undecided cannot be forced by White: a draw.
    let mut wins = vec![0u64; POSITIONS / 64];
    let mut win_count = 0;
    for (idx, &v) in db.iter().enumerate() {
        if v == WIN {
            wins[idx / 64] |= 1u64 << (idx % 64);
            win_count += 1;
        }
    }
    Bitbase { wins, win_count }
}

static BITBASE: LazyLock<Bitbase> = LazyLock::new(build);

/// Does the side with the pawn win? `strong` owns the pawn on `pawn`,
/// `strong_king` and `weak_king` are the kings, `stm` is the side to move.
/// The squares must describe a legal position.
pub fn kpk_wins(
    strong: Color,
    strong_king: Square,
    pawn: Square,
    weak_king: Square,
    stm: Color,
) -> bool {
    let (mut wk, mut ps, mut bk) = (strong_king & 63, pawn & 63, weak_king & 63);
    if strong == Color::Black {
        wk ^= 56;
        ps ^= 56;
        bk ^= 56;
    }
    if file_of(ps) >= 4 {
        wk ^= 7;
        ps ^= 7;
        bk ^= 7;
    }
    let rank = rank_of(ps);
    if !(1..=6).contains(&rank) {
        return false;
    }
    let side = if stm == strong { 0 } else { 1 };
    let idx = index(side, wk as usize, bk as usize, ps as usize);
    BITBASE.wins[idx / 64] & (1u64 << (idx % 64)) != 0
}

/// Number of won positions in the table (for the self-test).
pub fn kpk_win_count() -> u32 {
    BITBASE.win_count
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::parse_square;

    fn sq(name: &str) -> Square {
        parse_square(name).unwrap()
    }

    /// White king, white pawn, black king, side to move.
    fn white_wins(wk: &str, p: &str, bk: &str, white_to_move: bool) -> bool {
        let stm = if white_to_move { Color::White } else { Color::Black };
        kpk_wins(Color::White, sq(wk), sq(p), sq(bk), stm)
    }

    #[test]
    fn textbook_positions() {
        // King on the sixth in front of its pawn: won with either side to move.
        assert!(white_wins("e6", "e5", "e8", true));
        assert!(white_wins("e6", "e5", "e8", false));
        // The opposition decides: whoever is NOT to move benefits.
        assert!(!white_wins("e5", "e4", "e7", true));
        assert!(white_wins("e5", "e4", "e7", false));
        // King behind its pawn against a king in front: draw.
        assert!(!white_wins("e3", "e4", "e6", true));
        assert!(!white_wins("e4", "e5", "e7", true));
        assert!(!white_wins("e4", "e5", "e7", false));
        // Rook pawn with the defender in the corner: always a draw.
        assert!(!white_wins("b6", "a5", "a8", true));
        assert!(!white_wins("b6", "a5", "a8", false));
        assert!(!white_wins("g6", "h6", "h8", true));
        // Rook pawn, defending king shut out: won.
        assert!(white_wins("b7", "a5", "d7", true));
        // The pawn simply runs (rule of the square).
        assert!(white_wins("a1", "h2", "a8", true));
        assert!(white_wins("a1", "h2", "a8", false));
        assert!(!white_wins("a1", "h4", "e6", false));
        assert!(!white_wins("a1", "h4", "d6", true));
        assert!(white_wins("a1", "h4", "c6", true));
        // Pawn on the seventh, kings facing each other: stalemate when the
        // defender is to move, a win when the attacker is.
        assert!(white_wins("e6", "e7", "e8", true));
        assert!(!white_wins("e6", "e7", "e8", false));
        // A king on a key square of its pawn wins with either side to move.
        assert!(white_wins("d4", "d2", "d6", false));
        assert!(white_wins("d4", "d2", "d6", true));
    }

    #[test]
    fn mirrors_agree() {
        // File mirror and colour mirror of the same position.
        for (wk, p, bk, wtm, expect) in [
            ("e6", "e5", "e8", true, true),
            ("e5", "e4", "e7", true, false),
            ("b6", "a5", "a8", false, false),
            ("c4", "b3", "f6", true, true),
        ] {
            let (wk, p, bk) = (sq(wk), sq(p), sq(bk));
            let stm = if wtm { Color::White } else { Color::Black };
            assert_eq!(kpk_wins(Color::White, wk, p, bk, stm), expect);
            assert_eq!(kpk_wins(Color::White, wk ^ 7, p ^ 7, bk ^ 7, stm), expect);
            assert_eq!(kpk_wins(Color::Black, wk ^ 56, p ^ 56, bk ^ 56, stm.flip()), expect);
            assert_eq!(kpk_wins(Color::Black, wk ^ 63, p ^ 63, bk ^ 63, stm.flip()), expect);
        }
    }

    #[test]
    fn table_is_stable() {
        // The construction has no input, so the count of won positions is a
        // fingerprint of the whole table.
        assert_eq!(kpk_win_count(), build().win_count);
        // 111,282 won positions out of 196,608 indices (the same count as
        // other published king-and-pawn bitbases with this indexing).
        assert_eq!(kpk_win_count(), 111_282);
    }
}
