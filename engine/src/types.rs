//! Basic chess types shared by every module: squares, colours, piece types
//! and the 16-bit move encoding.

use std::fmt;

/// Square index, `a1 = 0`, `b1 = 1`, ... `h8 = 63`.
pub type Square = u8;

/// Sentinel for "no square" (for example: no en-passant square).
pub const NO_SQUARE: Square = 64;

#[inline(always)]
pub const fn make_square(file: u8, rank: u8) -> Square {
    rank * 8 + file
}

#[inline(always)]
pub const fn file_of(sq: Square) -> u8 {
    sq & 7
}

#[inline(always)]
pub const fn rank_of(sq: Square) -> u8 {
    sq >> 3
}

/// Algebraic name of a square (`"e4"`); `"-"` for anything off the board.
pub fn square_name(sq: Square) -> String {
    if sq >= 64 {
        return "-".to_string();
    }
    let mut s = String::with_capacity(2);
    s.push((b'a' + file_of(sq)) as char);
    s.push((b'1' + rank_of(sq)) as char);
    s
}

/// Parses an algebraic square name (`"e4"`). Returns `None` on anything else.
pub fn parse_square(s: &str) -> Option<Square> {
    let b = s.as_bytes();
    if b.len() != 2 {
        return None;
    }
    let f = b[0].wrapping_sub(b'a');
    let r = b[1].wrapping_sub(b'1');
    if f < 8 && r < 8 {
        Some(make_square(f, r))
    } else {
        None
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Hash)]
pub enum Color {
    White = 0,
    Black = 1,
}

impl Color {
    #[inline(always)]
    pub const fn index(self) -> usize {
        self as usize
    }

    #[inline(always)]
    pub const fn flip(self) -> Color {
        match self {
            Color::White => Color::Black,
            Color::Black => Color::White,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Hash)]
pub enum PieceType {
    Pawn = 0,
    Knight = 1,
    Bishop = 2,
    Rook = 3,
    Queen = 4,
    King = 5,
}

impl PieceType {
    pub const ALL: [PieceType; 6] = [
        PieceType::Pawn,
        PieceType::Knight,
        PieceType::Bishop,
        PieceType::Rook,
        PieceType::Queen,
        PieceType::King,
    ];

    #[inline(always)]
    pub const fn index(self) -> usize {
        self as usize
    }

    pub fn from_index(i: usize) -> Option<PieceType> {
        PieceType::ALL.get(i).copied()
    }

    /// Upper-case letter used in SAN and FEN (`P N B R Q K`).
    pub const fn upper_char(self) -> char {
        match self {
            PieceType::Pawn => 'P',
            PieceType::Knight => 'N',
            PieceType::Bishop => 'B',
            PieceType::Rook => 'R',
            PieceType::Queen => 'Q',
            PieceType::King => 'K',
        }
    }

    /// Lower-case letter used in UCI promotions (`n b r q`).
    pub const fn lower_char(self) -> char {
        match self {
            PieceType::Pawn => 'p',
            PieceType::Knight => 'n',
            PieceType::Bishop => 'b',
            PieceType::Rook => 'r',
            PieceType::Queen => 'q',
            PieceType::King => 'k',
        }
    }
}

/// Piece code stored in the mailbox: `colour * 6 + piece type`, 12 = empty.
pub type PieceCode = u8;

pub const NO_PIECE: PieceCode = 12;

#[inline(always)]
pub const fn piece_code(color: Color, pt: PieceType) -> PieceCode {
    (color as u8) * 6 + (pt as u8)
}

/// Decodes a mailbox piece code. `None` for an empty square.
pub fn decode_piece(code: PieceCode) -> Option<(Color, PieceType)> {
    if code >= NO_PIECE {
        return None;
    }
    let color = if code < 6 { Color::White } else { Color::Black };
    PieceType::from_index((code % 6) as usize).map(|pt| (color, pt))
}

/// FEN character of a piece code (`'P'`, `'n'`, ...).
pub fn piece_char(code: PieceCode) -> char {
    match decode_piece(code) {
        Some((Color::White, pt)) => pt.upper_char(),
        Some((Color::Black, pt)) => pt.lower_char(),
        None => '.',
    }
}

/// Parses a FEN piece character.
pub fn piece_from_char(c: char) -> Option<PieceCode> {
    let pt = match c.to_ascii_lowercase() {
        'p' => PieceType::Pawn,
        'n' => PieceType::Knight,
        'b' => PieceType::Bishop,
        'r' => PieceType::Rook,
        'q' => PieceType::Queen,
        'k' => PieceType::King,
        _ => return None,
    };
    let color = if c.is_ascii_uppercase() {
        Color::White
    } else {
        Color::Black
    };
    Some(piece_code(color, pt))
}

/// Move flags (upper 4 bits of the move encoding).
pub mod flag {
    pub const QUIET: u16 = 0;
    pub const DOUBLE_PUSH: u16 = 1;
    pub const KING_CASTLE: u16 = 2;
    pub const QUEEN_CASTLE: u16 = 3;
    pub const CAPTURE: u16 = 4;
    pub const EN_PASSANT: u16 = 5;
    pub const PROMO_KNIGHT: u16 = 8;
    pub const PROMO_BISHOP: u16 = 9;
    pub const PROMO_ROOK: u16 = 10;
    pub const PROMO_QUEEN: u16 = 11;
    pub const PROMO_CAPTURE_KNIGHT: u16 = 12;
    pub const PROMO_CAPTURE_BISHOP: u16 = 13;
    pub const PROMO_CAPTURE_ROOK: u16 = 14;
    pub const PROMO_CAPTURE_QUEEN: u16 = 15;
}

/// A move packed into 16 bits: from (6) | to (6) | flag (4).
///
/// The flag carries everything `make_move` needs (capture, en passant,
/// castling side, promotion piece), so a `Move` is only meaningful together
/// with the position it was generated for.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Default)]
pub struct Move(pub u16);

impl Move {
    /// The null move (`a1a1`); never produced by the move generator.
    pub const NULL: Move = Move(0);

    #[inline(always)]
    pub const fn new(from: Square, to: Square, flag: u16) -> Move {
        Move((from as u16) | ((to as u16) << 6) | (flag << 12))
    }

    #[inline(always)]
    pub const fn from_sq(self) -> Square {
        (self.0 & 63) as Square
    }

    #[inline(always)]
    pub const fn to_sq(self) -> Square {
        ((self.0 >> 6) & 63) as Square
    }

    #[inline(always)]
    pub const fn flag(self) -> u16 {
        self.0 >> 12
    }

    #[inline(always)]
    pub const fn is_null(self) -> bool {
        self.0 == 0
    }

    #[inline(always)]
    pub const fn is_capture(self) -> bool {
        self.flag() & 4 != 0
    }

    #[inline(always)]
    pub const fn is_promotion(self) -> bool {
        self.flag() & 8 != 0
    }

    #[inline(always)]
    pub const fn is_en_passant(self) -> bool {
        self.flag() == flag::EN_PASSANT
    }

    #[inline(always)]
    pub const fn is_castle(self) -> bool {
        self.flag() == flag::KING_CASTLE || self.flag() == flag::QUEEN_CASTLE
    }

    #[inline(always)]
    pub const fn is_double_push(self) -> bool {
        self.flag() == flag::DOUBLE_PUSH
    }

    /// Promotion piece, if this is a promotion.
    #[inline]
    pub const fn promotion(self) -> Option<PieceType> {
        if !self.is_promotion() {
            return None;
        }
        Some(match self.flag() & 3 {
            0 => PieceType::Knight,
            1 => PieceType::Bishop,
            2 => PieceType::Rook,
            _ => PieceType::Queen,
        })
    }

    /// UCI long algebraic notation (`e2e4`, `e7e8q`); `0000` for the null move.
    pub fn to_uci(self) -> String {
        if self.is_null() {
            return "0000".to_string();
        }
        let mut s = String::with_capacity(5);
        s.push_str(&square_name(self.from_sq()));
        s.push_str(&square_name(self.to_sq()));
        if let Some(p) = self.promotion() {
            s.push(p.lower_char());
        }
        s
    }
}

impl fmt::Display for Move {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.to_uci())
    }
}

impl fmt::Debug for Move {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}[{}]", self.to_uci(), self.flag())
    }
}
