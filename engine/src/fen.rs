//! FEN parsing and output.
//!
//! Parsing is tolerant about the number of fields (4 to 6; the move counters
//! default to `0 1`) but strict about everything that could break the engine
//! invariants (kings, pawns on back ranks, a side that could capture a king).
//! Output follows python-chess `board.fen()`: the en-passant square is printed
//! only when a legal en-passant capture exists.

use std::fmt;

use crate::position::{Position, BLACK_OO, BLACK_OOO, WHITE_OO, WHITE_OOO};
use crate::types::{
    make_square, parse_square, piece_char, piece_from_char, square_name, Color, NO_PIECE,
    NO_SQUARE,
};

/// Upper bound accepted for the FEN move counters (larger values are clamped).
pub const MAX_COUNTER: u32 = 100_000;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FenError {
    pub message: String,
}

impl FenError {
    fn new(message: &str) -> FenError {
        FenError {
            message: message.to_string(),
        }
    }
}

impl fmt::Display for FenError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for FenError {}

fn parse_counter(field: &str, what: &str) -> Result<u32, FenError> {
    if field.is_empty() || !field.bytes().all(|b| b.is_ascii_digit()) {
        return Err(FenError::new(what));
    }
    // More than 9 digits is certainly above the clamp.
    if field.len() > 9 {
        return Ok(MAX_COUNTER);
    }
    match field.parse::<u32>() {
        Ok(v) => Ok(v.min(MAX_COUNTER)),
        Err(_) => Err(FenError::new(what)),
    }
}

impl Position {
    /// Parses a FEN string with 4, 5 or 6 whitespace-separated fields.
    pub fn from_fen(fen: &str) -> Result<Position, FenError> {
        let fields: Vec<&str> = fen.split_whitespace().collect();
        if fields.len() < 4 || fields.len() > 6 {
            return Err(FenError::new("expected 4 to 6 fields"));
        }

        let mut pos = Position::empty();

        let ranks: Vec<&str> = fields[0].split('/').collect();
        if ranks.len() != 8 {
            return Err(FenError::new("board needs 8 ranks"));
        }
        for (i, rank_text) in ranks.iter().enumerate() {
            let rank = 7 - i as u8;
            let mut file = 0u8;
            for ch in rank_text.chars() {
                if let Some(d) = ch.to_digit(10) {
                    if d == 0 || d > 8 {
                        return Err(FenError::new("bad digit in board"));
                    }
                    file += d as u8;
                } else {
                    let code = match piece_from_char(ch) {
                        Some(c) => c,
                        None => return Err(FenError::new("bad piece character")),
                    };
                    if file >= 8 {
                        return Err(FenError::new("rank too long"));
                    }
                    pos.put_piece(code, make_square(file, rank));
                    file += 1;
                }
                if file > 8 {
                    return Err(FenError::new("rank too long"));
                }
            }
            if file != 8 {
                return Err(FenError::new("rank too short"));
            }
        }

        pos.set_side(match fields[1] {
            "w" => Color::White,
            "b" => Color::Black,
            _ => return Err(FenError::new("side to move must be w or b")),
        });

        let mut castling = 0u8;
        if fields[2] != "-" {
            for ch in fields[2].chars() {
                castling |= match ch {
                    'K' => WHITE_OO,
                    'Q' => WHITE_OOO,
                    'k' => BLACK_OO,
                    'q' => BLACK_OOO,
                    _ => return Err(FenError::new("bad castling field")),
                };
            }
        }

        let ep = if fields[3] == "-" {
            NO_SQUARE
        } else {
            match parse_square(fields[3]) {
                Some(sq) => sq,
                None => return Err(FenError::new("bad en-passant field")),
            }
        };

        let halfmove = match fields.get(4) {
            Some(f) => parse_counter(f, "bad halfmove clock")?,
            None => 0,
        };
        let fullmove = match fields.get(5) {
            Some(f) => parse_counter(f, "bad fullmove number")?,
            None => 1,
        };
        pos.set_counters(halfmove, fullmove);

        match pos.finish_setup(castling, ep) {
            Ok(()) => Ok(pos),
            Err(msg) => Err(FenError::new(msg)),
        }
    }

    /// FEN of the current position (always 6 fields).
    pub fn to_fen(&self) -> String {
        let mut s = String::with_capacity(90);
        for rank in (0..8u8).rev() {
            let mut empty = 0u8;
            for file in 0..8u8 {
                let code = self.piece_code_on(make_square(file, rank));
                if code >= NO_PIECE {
                    empty += 1;
                } else {
                    if empty > 0 {
                        s.push((b'0' + empty) as char);
                        empty = 0;
                    }
                    s.push(piece_char(code));
                }
            }
            if empty > 0 {
                s.push((b'0' + empty) as char);
            }
            if rank > 0 {
                s.push('/');
            }
        }
        s.push(' ');
        s.push(match self.side_to_move() {
            Color::White => 'w',
            Color::Black => 'b',
        });
        s.push(' ');
        let rights = self.castling_rights();
        if rights == 0 {
            s.push('-');
        } else {
            for (bit, ch) in [(WHITE_OO, 'K'), (WHITE_OOO, 'Q'), (BLACK_OO, 'k'), (BLACK_OOO, 'q')] {
                if rights & bit != 0 {
                    s.push(ch);
                }
            }
        }
        s.push(' ');
        s.push_str(&square_name(self.ep_square()));
        s.push(' ');
        s.push_str(&self.halfmove_clock().to_string());
        s.push(' ');
        s.push_str(&self.fullmove_number().to_string());
        s
    }
}
