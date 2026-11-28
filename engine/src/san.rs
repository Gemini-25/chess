//! Standard Algebraic Notation output.

use crate::position::Position;
use crate::types::{file_of, flag, rank_of, square_name, Move, PieceType};

/// SAN of a legal move in `pos` (for example `Nbd7`, `exd6`, `e8=Q+`,
/// `O-O-O#`). The position is restored before returning.
pub fn move_to_san(pos: &mut Position, m: Move) -> String {
    let mut s = String::with_capacity(8);
    let from = m.from_sq();
    let to = m.to_sq();

    if m.flag() == flag::KING_CASTLE {
        s.push_str("O-O");
    } else if m.flag() == flag::QUEEN_CASTLE {
        s.push_str("O-O-O");
    } else {
        let pt = pos.piece_type_on(from).unwrap_or(PieceType::Pawn);
        if pt == PieceType::Pawn {
            if m.is_capture() {
                s.push((b'a' + file_of(from)) as char);
                s.push('x');
            }
            s.push_str(&square_name(to));
            if let Some(p) = m.promotion() {
                s.push('=');
                s.push(p.upper_char());
            }
        } else {
            s.push(pt.upper_char());
            // Disambiguate against other legal moves of the same piece type
            // to the same square: file if that is enough, else rank, else both.
            let mut others = false;
            let mut same_file = false;
            let mut same_rank = false;
            for o in pos.legal_moves().iter() {
                if o.to_sq() == to
                    && o.from_sq() != from
                    && pos.piece_type_on(o.from_sq()) == Some(pt)
                {
                    others = true;
                    if file_of(o.from_sq()) == file_of(from) {
                        same_file = true;
                    }
                    if rank_of(o.from_sq()) == rank_of(from) {
                        same_rank = true;
                    }
                }
            }
            if others {
                if !same_file {
                    s.push((b'a' + file_of(from)) as char);
                } else if !same_rank {
                    s.push((b'1' + rank_of(from)) as char);
                } else {
                    s.push((b'a' + file_of(from)) as char);
                    s.push((b'1' + rank_of(from)) as char);
                }
            }
            if m.is_capture() {
                s.push('x');
            }
            s.push_str(&square_name(to));
        }
    }

    pos.make_move(m);
    if pos.in_check() {
        s.push(if pos.legal_moves().is_empty() { '#' } else { '+' });
    }
    pos.unmake_move();
    s
}

/// SAN of a whole line played from `pos` (the position is restored).
/// Stops at the first move that is not legal.
pub fn line_to_san(pos: &mut Position, moves: &[Move]) -> Vec<String> {
    let mut out = Vec::with_capacity(moves.len());
    let mut made = 0usize;
    for &m in moves {
        if !pos.legal_moves().contains(m) {
            break;
        }
        out.push(move_to_san(pos, m));
        pos.make_move(m);
        made += 1;
    }
    for _ in 0..made {
        pos.unmake_move();
    }
    out
}
