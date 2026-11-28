//! Legal move generation.
//!
//! Moves are generated legal directly (no make/unmake filtering): the king
//! only steps to unattacked squares, pinned pieces stay on their pin line and
//! in check only captures of the checker, interpositions and king moves are
//! produced. En-passant captures are validated one by one with
//! `Position::ep_capture_is_legal`, which covers all the special cases.

use crate::attacks::{king_attacks, knight_attacks, pawn_attacks, tables};
use crate::bitboard::{bit, bits, lsb};
use crate::position::{Position, BLACK_OO, BLACK_OOO, WHITE_OO, WHITE_OOO};
use crate::types::{flag, Color, Move, PieceType, Square};

/// Capacity of a move list. No position reachable in a legal game has more
/// than 218 legal moves; `push` silently drops anything beyond the capacity
/// so that absurd hand-made positions cannot cause a panic.
pub const MAX_MOVES: usize = 256;

/// Fixed-capacity, stack-allocated list of moves.
#[derive(Clone)]
pub struct MoveList {
    moves: [Move; MAX_MOVES],
    len: usize,
}

impl MoveList {
    #[inline(always)]
    pub fn new() -> MoveList {
        MoveList {
            moves: [Move::NULL; MAX_MOVES],
            len: 0,
        }
    }

    #[inline(always)]
    pub fn push(&mut self, m: Move) {
        if self.len < MAX_MOVES {
            self.moves[self.len] = m;
            self.len += 1;
        }
    }

    #[inline(always)]
    pub fn len(&self) -> usize {
        self.len
    }

    #[inline(always)]
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    #[inline(always)]
    pub fn as_slice(&self) -> &[Move] {
        &self.moves[..self.len]
    }

    #[inline(always)]
    pub fn as_mut_slice(&mut self) -> &mut [Move] {
        &mut self.moves[..self.len]
    }

    pub fn iter(&self) -> std::slice::Iter<'_, Move> {
        self.as_slice().iter()
    }

    pub fn contains(&self, m: Move) -> bool {
        self.as_slice().contains(&m)
    }

    pub fn clear(&mut self) {
        self.len = 0;
    }
}

impl Default for MoveList {
    fn default() -> Self {
        MoveList::new()
    }
}

impl<'a> IntoIterator for &'a MoveList {
    type Item = &'a Move;
    type IntoIter = std::slice::Iter<'a, Move>;

    fn into_iter(self) -> Self::IntoIter {
        self.as_slice().iter()
    }
}

/// Generates every legal move.
#[inline]
pub fn generate_legal(pos: &Position, list: &mut MoveList) {
    generate(pos, list, false);
}

/// Generates the legal "noisy" moves: captures (including en passant) and all
/// promotions. Used by quiescence searches.
#[inline]
pub fn generate_noisy(pos: &Position, list: &mut MoveList) {
    generate(pos, list, true);
}

#[inline(always)]
fn push_promotions(list: &mut MoveList, from: Square, to: Square, capture: bool) {
    let base = if capture { flag::PROMO_CAPTURE_KNIGHT } else { flag::PROMO_KNIGHT };
    // Queen first, then rook, bishop, knight.
    list.push(Move::new(from, to, base + 3));
    list.push(Move::new(from, to, base + 2));
    list.push(Move::new(from, to, base + 1));
    list.push(Move::new(from, to, base));
}

fn generate(pos: &Position, list: &mut MoveList, noisy_only: bool) {
    let t = tables();
    let us = pos.side_to_move();
    let them = us.flip();
    let own = pos.color_bb(us);
    let enemy = pos.color_bb(them);
    let occ = own | enemy;
    let ksq = pos.king_square(us);

    // King steps: the destination must not be attacked once the king has
    // left its square (so it cannot "hide" behind itself on a slider's ray).
    let occ_without_king = occ ^ bit(ksq);
    let mut king_targets = king_attacks(ksq) & !own;
    if noisy_only {
        king_targets &= enemy;
    }
    for to in bits(king_targets) {
        if !pos.is_attacked_by(to, them, occ_without_king) {
            let fl = if enemy & bit(to) != 0 { flag::CAPTURE } else { flag::QUIET };
            list.push(Move::new(ksq, to, fl));
        }
    }

    let checkers = pos.checkers();
    let num_checkers = checkers.count_ones();
    if num_checkers >= 2 {
        return; // double check: only the king can move
    }
    // Squares a non-king piece may move to: anywhere when not in check,
    // otherwise capture the checker or block the line to the king.
    let check_mask = if num_checkers == 1 {
        t.between(ksq, lsb(checkers)) | checkers
    } else {
        !0u64
    };

    // Absolutely pinned pieces.
    let diag_sliders = pos.type_bb(PieceType::Bishop) | pos.type_bb(PieceType::Queen);
    let line_sliders = pos.type_bb(PieceType::Rook) | pos.type_bb(PieceType::Queen);
    let snipers = ((t.rook(ksq, 0) & line_sliders) | (t.bishop(ksq, 0) & diag_sliders)) & enemy;
    let mut pinned = 0u64;
    for s in bits(snipers) {
        let blockers = t.between(ksq, s) & occ;
        if blockers != 0 && blockers & (blockers - 1) == 0 && blockers & own != 0 {
            pinned |= blockers;
        }
    }

    let mut target = !own & check_mask;
    if noisy_only {
        target &= enemy;
    }

    // Knights (a pinned knight can never move).
    for from in bits(pos.pieces(us, PieceType::Knight) & !pinned) {
        for to in bits(knight_attacks(from) & target) {
            let fl = if enemy & bit(to) != 0 { flag::CAPTURE } else { flag::QUIET };
            list.push(Move::new(from, to, fl));
        }
    }

    // Bishops, rooks, queens.
    for from in bits(pos.pieces(us, PieceType::Bishop)) {
        let mut att = t.bishop(from, occ) & target;
        if pinned & bit(from) != 0 {
            att &= t.line(ksq, from);
        }
        for to in bits(att) {
            let fl = if enemy & bit(to) != 0 { flag::CAPTURE } else { flag::QUIET };
            list.push(Move::new(from, to, fl));
        }
    }
    for from in bits(pos.pieces(us, PieceType::Rook)) {
        let mut att = t.rook(from, occ) & target;
        if pinned & bit(from) != 0 {
            att &= t.line(ksq, from);
        }
        for to in bits(att) {
            let fl = if enemy & bit(to) != 0 { flag::CAPTURE } else { flag::QUIET };
            list.push(Move::new(from, to, fl));
        }
    }
    for from in bits(pos.pieces(us, PieceType::Queen)) {
        let mut att = t.queen(from, occ) & target;
        if pinned & bit(from) != 0 {
            att &= t.line(ksq, from);
        }
        for to in bits(att) {
            let fl = if enemy & bit(to) != 0 { flag::CAPTURE } else { flag::QUIET };
            list.push(Move::new(from, to, fl));
        }
    }

    // Pawns. Positions never contain pawns on the first or eighth rank, so
    // `from + 8` / `from - 8` always stays on the board.
    let pawns = pos.pieces(us, PieceType::Pawn);
    let (start_rank, promo_rank) = match us {
        Color::White => (1u8, 6u8),
        Color::Black => (6u8, 1u8),
    };
    for from in bits(pawns) {
        let pin_line = if pinned & bit(from) != 0 { t.line(ksq, from) } else { !0u64 };
        let allowed = check_mask & pin_line;
        let rank = from >> 3;
        let promoting = rank == promo_rank;

        for to in bits(pawn_attacks(us, from) & enemy & allowed) {
            if promoting {
                push_promotions(list, from, to, true);
            } else {
                list.push(Move::new(from, to, flag::CAPTURE));
            }
        }

        let to = match us {
            Color::White => from + 8,
            Color::Black => from - 8,
        };
        if occ & bit(to) == 0 {
            if bit(to) & allowed != 0 {
                if promoting {
                    push_promotions(list, from, to, false);
                } else if !noisy_only {
                    list.push(Move::new(from, to, flag::QUIET));
                }
            }
            if !noisy_only && rank == start_rank {
                let to2 = match us {
                    Color::White => to + 8,
                    Color::Black => to - 8,
                };
                if occ & bit(to2) == 0 && bit(to2) & allowed != 0 {
                    list.push(Move::new(from, to2, flag::DOUBLE_PUSH));
                }
            }
        }
    }

    // En passant (the square is only set when at least one capture is legal).
    let ep = pos.ep_square();
    if ep < 64 {
        for from in bits(pawn_attacks(them, ep) & pawns) {
            if pos.ep_capture_is_legal(from, ep) {
                list.push(Move::new(from, ep, flag::EN_PASSANT));
            }
        }
    }

    // Castling: not out of, through or into check.
    if !noisy_only && num_checkers == 0 {
        let rights = pos.castling_rights();
        match us {
            Color::White => {
                if rights & WHITE_OO != 0
                    && occ & 0x60 == 0
                    && !pos.is_attacked_by(5, them, occ)
                    && !pos.is_attacked_by(6, them, occ)
                {
                    list.push(Move::new(4, 6, flag::KING_CASTLE));
                }
                if rights & WHITE_OOO != 0
                    && occ & 0x0E == 0
                    && !pos.is_attacked_by(3, them, occ)
                    && !pos.is_attacked_by(2, them, occ)
                {
                    list.push(Move::new(4, 2, flag::QUEEN_CASTLE));
                }
            }
            Color::Black => {
                if rights & BLACK_OO != 0
                    && occ & (0x60u64 << 56) == 0
                    && !pos.is_attacked_by(61, them, occ)
                    && !pos.is_attacked_by(62, them, occ)
                {
                    list.push(Move::new(60, 62, flag::KING_CASTLE));
                }
                if rights & BLACK_OOO != 0
                    && occ & (0x0Eu64 << 56) == 0
                    && !pos.is_attacked_by(59, them, occ)
                    && !pos.is_attacked_by(58, them, occ)
                {
                    list.push(Move::new(60, 58, flag::QUEEN_CASTLE));
                }
            }
        }
    }
}
