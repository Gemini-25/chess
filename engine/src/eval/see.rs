//! Static exchange evaluation: the material outcome of the capture sequence
//! on one square, both sides always recapturing with their least valuable
//! piece and stopping when that is better for them.

use crate::attacks::{bishop_attacks, rook_attacks};
use crate::bitboard::{bit, lsb};
use crate::position::Position;
use crate::types::{Color, Move, PieceType};

/// Piece values used by the exchange evaluation (the king is "priceless").
pub const SEE_VALUE: [i32; 6] = [100, 320, 330, 500, 900, 20_000];

/// Expected material gain (centipawns, from the mover's point of view) of
/// playing `m` in `pos`, counting only the exchanges on the destination
/// square. `m` must be a legal move of `pos`. Quiet moves score 0 when the
/// moved piece is safe and less when it can be won. Pins are ignored.
pub fn see(pos: &Position, m: Move) -> i32 {
    if m.is_null() || m.is_castle() {
        return 0;
    }
    let from = m.from_sq();
    let to = m.to_sq();
    let us = pos.side_to_move();
    let Some(mover) = pos.piece_type_on(from) else {
        return 0;
    };

    let mut occ = pos.occupied() ^ bit(from);
    let mut gain = [0i32; 34];
    let mut depth = 0usize;

    // What the move itself wins, and what then stands on the square.
    let mut on_square = SEE_VALUE[mover.index()];
    if m.is_en_passant() {
        gain[0] = SEE_VALUE[PieceType::Pawn.index()];
        let captured = match us {
            Color::White => to.wrapping_sub(8),
            Color::Black => to.wrapping_add(8),
        };
        occ &= !bit(captured & 63);
    } else if m.is_capture() {
        gain[0] = pos.piece_type_on(to).map_or(0, |pt| SEE_VALUE[pt.index()]);
    }
    if let Some(promo) = m.promotion() {
        gain[0] += SEE_VALUE[promo.index()] - SEE_VALUE[PieceType::Pawn.index()];
        on_square = SEE_VALUE[promo.index()];
    }
    occ |= bit(to);

    let diagonal = pos.type_bb(PieceType::Bishop) | pos.type_bb(PieceType::Queen);
    let straight = pos.type_bb(PieceType::Rook) | pos.type_bb(PieceType::Queen);
    // The moved piece no longer attacks the square from `from`; pieces
    // behind it (x-rays) do.
    let mut attackers = pos.attackers_to(to, occ) & occ & !bit(to);
    let mut side = us.flip();

    loop {
        let mine = attackers & pos.color_bb(side);
        if mine == 0 {
            break;
        }
        // Least valuable attacker of the side to move.
        let mut pick = None;
        for pt in PieceType::ALL {
            let bb = mine & pos.type_bb(pt);
            if bb != 0 {
                pick = Some((pt, lsb(bb) & 63));
                break;
            }
        }
        let Some((pt, sq)) = pick else {
            break;
        };
        // A king may only capture when nothing can capture back.
        if pt == PieceType::King && attackers & pos.color_bb(side.flip()) != 0 {
            break;
        }
        depth += 1;
        gain[depth] = on_square - gain[depth - 1];
        on_square = SEE_VALUE[pt.index()];
        occ ^= bit(sq);
        attackers |= (bishop_attacks(to, occ) & diagonal) | (rook_attacks(to, occ) & straight);
        attackers &= occ & !bit(to);
        side = side.flip();
        if depth >= 32 {
            break;
        }
    }
    while depth > 0 {
        gain[depth - 1] = -((-gain[depth - 1]).max(gain[depth]));
        depth -= 1;
    }
    gain[0]
}

#[cfg(test)]
mod tests {
    use super::*;

    fn see_of(fen: &str, uci: &str) -> i32 {
        let pos = Position::from_fen(fen).unwrap();
        let m = pos.parse_uci_move(uci).unwrap_or_else(|| panic!("illegal {uci} in {fen}"));
        see(&pos, m)
    }

    #[test]
    fn simple_captures() {
        // Pawn takes an undefended knight.
        assert_eq!(see_of("4k3/8/8/3n4/4P3/8/8/4K3 w - - 0 1", "e4d5"), 320);
        // Rook takes a pawn that is defended by a pawn: loses the exchange.
        assert_eq!(see_of("4k3/8/2p5/3p4/8/8/3R4/4K3 w - - 0 1", "d2d5"), 100 - 500);
        // Knight takes a defended knight: an even trade.
        assert_eq!(see_of("4k3/8/2p5/3n4/8/4N3/8/4K3 w - - 0 1", "e3d5"), 0);
        // Queen takes a pawn defended by a pawn.
        assert_eq!(see_of("4k3/2p5/3p4/8/8/8/3Q4/4K3 w - - 0 1", "d2d6"), 100 - 900);
    }

    #[test]
    fn xrays_and_batteries() {
        // Rook takes on d5, rook behind it recaptures: R x P, p x R, R x p.
        assert_eq!(see_of("4k3/8/2p5/3p4/8/8/3R4/3RK3 w - - 0 1", "d2d5"), 100 - 500 + 100);
        // Bishop battery behind the queen on the long diagonal.
        assert_eq!(see_of("6k1/6b1/8/8/3r4/8/1Q6/B3K3 w - - 0 1", "b2d4"), 500 - 900 + 330);
        // The defender declines when recapturing would lose more.
        assert_eq!(see_of("4k3/8/8/3p4/8/8/3R4/3RK3 w - - 0 1", "d2d5"), 100);
    }

    #[test]
    fn quiet_moves_and_special_moves() {
        // A quiet move to a safe square.
        assert_eq!(see_of("4k3/8/8/8/8/8/8/R3K3 w - - 0 1", "a1a5"), 0);
        // A quiet move onto a square attacked by a pawn loses the piece.
        assert_eq!(see_of("4k3/8/1p6/8/8/8/8/R3K3 w - - 0 1", "a1a5"), -500);
        // ... unless it is defended and the attacker is worth more.
        assert_eq!(see_of("4k3/8/2r5/8/8/1P6/1N6/4K3 w - - 0 1", "b2c4"), 0);
        assert_eq!(see_of("4k3/8/2r5/8/8/8/1N6/4K3 w - - 0 1", "b2c4"), -320);
        // En passant wins a pawn; the capturing pawn is then taken.
        assert_eq!(see_of("4k3/8/4p3/2pP4/8/8/8/4K3 w - c6 0 1", "d5c6"), 100);
        assert_eq!(
            see_of("4k3/3p4/8/2pP4/8/8/8/4K3 w - c6 0 1", "d5c6"),
            0,
            "pawn takes en passant and is retaken by a pawn"
        );
        // Promotion on a guarded square: the new queen is lost for a rook.
        assert_eq!(see_of("3r2k1/4P3/8/8/8/8/8/4K3 w - - 0 1", "e7e8q"), 800 - 900);
        assert_eq!(see_of("3r2k1/4P3/8/8/8/8/8/4K3 w - - 0 1", "e7d8q"), 500 + 800);
        // Castling never loses material on the king's square.
        assert_eq!(see_of("4k3/8/8/8/8/8/8/4K2R w K - 0 1", "e1g1"), 0);
    }

    #[test]
    fn king_cannot_capture_into_attack() {
        // The king may take an undefended piece ...
        assert_eq!(see_of("4k3/8/8/8/8/8/4n3/4K3 w - - 0 1", "e1e2"), 320);
        // ... and a defended piece cannot be recaptured by a king that would
        // step into check: here the black king does not retake on d7.
        assert_eq!(see_of("3k4/3p4/8/8/8/8/3R4/3RK3 w - - 0 1", "d2d7"), 100);
    }
}
