//! Board representation, make/unmake, attack queries and game-state
//! detection (check, repetition, 50-move rule, insufficient material).
//!
//! Invariants kept by every constructor and by `make_move`:
//! * exactly one king per side, no pawns on the first or eighth rank;
//! * castling rights are "clean": a right is only set while the king and the
//!   rook still stand on their original squares;
//! * `ep` is set only when a LEGAL en-passant capture exists (this is what
//!   python-chess uses for FEN output and for repetition keys);
//! * `key` is the Zobrist key of the position (pieces, side to move, castling
//!   rights, en-passant file when `ep` is set).

use crate::attacks::{
    bishop_attacks, king_attacks, knight_attacks, pawn_attacks, rook_attacks,
};
use crate::bitboard::{bit, bits, lsb, Bitboard, DARK_SQUARES, LIGHT_SQUARES};
use crate::movegen::{generate_legal, MoveList};
use crate::types::{
    decode_piece, file_of, flag, parse_square, piece_code, Color, Move, PieceCode, PieceType,
    Square, NO_PIECE, NO_SQUARE,
};
use crate::zobrist::ZOBRIST;

pub const START_FEN: &str = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

/// Castling-right bits.
pub const WHITE_OO: u8 = 1;
pub const WHITE_OOO: u8 = 2;
pub const BLACK_OO: u8 = 4;
pub const BLACK_OOO: u8 = 8;

const PAWN: usize = 0;
const KNIGHT: usize = 1;
const BISHOP: usize = 2;
const ROOK: usize = 3;
const QUEEN: usize = 4;
const KING: usize = 5;

/// Rights that survive a move touching each square.
const CASTLE_MASK: [u8; 64] = {
    let mut m = [15u8; 64];
    m[0] = 15 & !WHITE_OOO; // a1
    m[4] = 15 & !(WHITE_OO | WHITE_OOO); // e1
    m[7] = 15 & !WHITE_OO; // h1
    m[56] = 15 & !BLACK_OOO; // a8
    m[60] = 15 & !(BLACK_OO | BLACK_OOO); // e8
    m[63] = 15 & !BLACK_OO; // h8
    m
};

/// Result of the game as far as the rules decide it automatically.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Status {
    Ongoing,
    Checkmate,
    Stalemate,
    DrawInsufficient,
    Draw50Move,
    DrawRepetition,
}

impl Status {
    /// Keyword used by the UCI `status` extension.
    pub fn as_str(self) -> &'static str {
        match self {
            Status::Ongoing => "ongoing",
            Status::Checkmate => "checkmate",
            Status::Stalemate => "stalemate",
            Status::DrawInsufficient => "draw_insufficient",
            Status::Draw50Move => "draw_50move",
            Status::DrawRepetition => "draw_repetition",
        }
    }
}

/// Everything needed to take a move back; also the repetition history
/// (`key` is the hash of the position BEFORE the move).
#[derive(Clone, Copy, Debug)]
struct Undo {
    mv: Move,
    captured: PieceCode,
    castling: u8,
    ep: Square,
    halfmove: u32,
    key: u64,
}

#[derive(Clone)]
pub struct Position {
    by_type: [Bitboard; 6],
    by_color: [Bitboard; 2],
    board: [PieceCode; 64],
    side: Color,
    castling: u8,
    ep: Square,
    halfmove: u32,
    fullmove: u32,
    key: u64,
    stack: Vec<Undo>,
}

impl Position {
    /// An empty board; only useful as a starting point for a builder
    /// (see `fen.rs`). Not a valid position until `finish_setup` succeeded.
    pub(crate) fn empty() -> Position {
        Position {
            by_type: [0; 6],
            by_color: [0; 2],
            board: [NO_PIECE; 64],
            side: Color::White,
            castling: 0,
            ep: NO_SQUARE,
            halfmove: 0,
            fullmove: 1,
            key: 0,
            stack: Vec::with_capacity(256),
        }
    }

    /// The standard starting position.
    pub fn startpos() -> Position {
        match Position::from_fen(START_FEN) {
            Ok(p) => p,
            // START_FEN is a compile-time constant covered by the test suite.
            Err(e) => panic!("start position rejected: {e}"),
        }
    }

    // ----- setup helpers (used by the FEN parser) -------------------------

    pub(crate) fn put_piece(&mut self, code: PieceCode, sq: Square) {
        if code >= NO_PIECE || sq >= 64 {
            return;
        }
        let b = bit(sq);
        self.by_type[(code % 6) as usize] |= b;
        self.by_color[(code / 6) as usize] |= b;
        self.board[sq as usize] = code;
    }

    pub(crate) fn set_side(&mut self, side: Color) {
        self.side = side;
    }

    pub(crate) fn set_counters(&mut self, halfmove: u32, fullmove: u32) {
        self.halfmove = halfmove;
        self.fullmove = fullmove.max(1);
    }

    /// Validates the piece placement and finishes construction. `castling`
    /// and `ep` are the raw values from the FEN; rights that are not backed
    /// by king and rook on their home squares are dropped, and the
    /// en-passant square is kept only when a legal capture exists.
    pub(crate) fn finish_setup(&mut self, castling: u8, ep: Square) -> Result<(), &'static str> {
        for c in [Color::White, Color::Black] {
            let own = self.by_color[c.index()];
            if (self.by_type[KING] & own).count_ones() != 1 {
                return Err("each side needs exactly one king");
            }
            if own.count_ones() > 16 {
                return Err("too many pieces");
            }
            if (self.by_type[PAWN] & own).count_ones() > 8 {
                return Err("too many pawns");
            }
        }
        if self.by_type[PAWN] & 0xFF00_0000_0000_00FF != 0 {
            return Err("pawn on first or eighth rank");
        }
        let them = self.side.flip();
        if self.attackers_to(self.king_square(them), self.occupied())
            & self.by_color[self.side.index()]
            != 0
        {
            return Err("side not to move is in check");
        }

        let mut rights = castling & 15;
        let wk = piece_code(Color::White, PieceType::King);
        let wr = piece_code(Color::White, PieceType::Rook);
        let bk = piece_code(Color::Black, PieceType::King);
        let br = piece_code(Color::Black, PieceType::Rook);
        if self.board[4] != wk {
            rights &= !(WHITE_OO | WHITE_OOO);
        }
        if self.board[7] != wr {
            rights &= !WHITE_OO;
        }
        if self.board[0] != wr {
            rights &= !WHITE_OOO;
        }
        if self.board[60] != bk {
            rights &= !(BLACK_OO | BLACK_OOO);
        }
        if self.board[63] != br {
            rights &= !BLACK_OO;
        }
        if self.board[56] != br {
            rights &= !BLACK_OOO;
        }
        self.castling = rights;

        self.ep = NO_SQUARE;
        if ep < 64 {
            let us = self.side;
            // The pawn that just made a double step stands "behind" the
            // en-passant square from the capturer's point of view.
            let (ep_rank, pawn_sq, origin_sq) = match us {
                Color::White => (5u8, ep.wrapping_sub(8), ep.wrapping_add(8)),
                Color::Black => (2u8, ep.wrapping_add(8), ep.wrapping_sub(8)),
            };
            if (ep >> 3) == ep_rank
                && pawn_sq < 64
                && origin_sq < 64
                && self.board[pawn_sq as usize] == piece_code(them, PieceType::Pawn)
                && self.board[ep as usize] == NO_PIECE
                && self.board[origin_sq as usize] == NO_PIECE
            {
                let capturers =
                    pawn_attacks(them, ep) & self.by_type[PAWN] & self.by_color[us.index()];
                if capturers != 0 && self.any_legal_ep(ep, capturers) {
                    self.ep = ep;
                }
            }
        }
        self.key = self.compute_key();
        self.stack.clear();
        Ok(())
    }

    // ----- accessors ------------------------------------------------------

    #[inline(always)]
    pub fn side_to_move(&self) -> Color {
        self.side
    }

    #[inline(always)]
    pub fn occupied(&self) -> Bitboard {
        self.by_color[0] | self.by_color[1]
    }

    #[inline(always)]
    pub fn color_bb(&self, c: Color) -> Bitboard {
        self.by_color[c.index()]
    }

    #[inline(always)]
    pub fn type_bb(&self, pt: PieceType) -> Bitboard {
        self.by_type[pt.index()]
    }

    #[inline(always)]
    pub fn pieces(&self, c: Color, pt: PieceType) -> Bitboard {
        self.by_type[pt.index()] & self.by_color[c.index()]
    }

    /// Raw mailbox code of a square (`NO_PIECE` when empty).
    #[inline(always)]
    pub fn piece_code_on(&self, sq: Square) -> PieceCode {
        self.board[(sq & 63) as usize]
    }

    pub fn piece_on(&self, sq: Square) -> Option<(Color, PieceType)> {
        if sq >= 64 {
            return None;
        }
        decode_piece(self.board[sq as usize])
    }

    pub fn piece_type_on(&self, sq: Square) -> Option<PieceType> {
        self.piece_on(sq).map(|(_, pt)| pt)
    }

    #[inline(always)]
    pub fn king_square(&self, c: Color) -> Square {
        lsb(self.by_type[KING] & self.by_color[c.index()]) & 63
    }

    #[inline(always)]
    pub fn castling_rights(&self) -> u8 {
        self.castling
    }

    /// En-passant target square, or `NO_SQUARE`. Only set when a legal
    /// en-passant capture exists.
    #[inline(always)]
    pub fn ep_square(&self) -> Square {
        self.ep
    }

    #[inline(always)]
    pub fn halfmove_clock(&self) -> u32 {
        self.halfmove
    }

    #[inline(always)]
    pub fn fullmove_number(&self) -> u32 {
        self.fullmove
    }

    /// Zobrist key (maintained incrementally).
    #[inline(always)]
    pub fn key(&self) -> u64 {
        self.key
    }

    /// Number of moves made on this object since it was set up.
    #[inline(always)]
    pub fn history_len(&self) -> usize {
        self.stack.len()
    }

    /// The moves made on this object since it was set up, oldest first.
    pub fn history_moves(&self) -> Vec<Move> {
        self.stack.iter().map(|u| u.mv).collect()
    }

    /// The last move made on this object (`Move::NULL` for a null move),
    /// `None` when none was made since it was set up. The alpha-beta search
    /// does not use it.
    #[inline]
    pub fn last_move(&self) -> Option<Move> {
        self.stack.last().map(|u| u.mv)
    }

    /// Zobrist key of the position this object was set up with (every move
    /// taken back).
    pub fn start_key(&self) -> u64 {
        self.stack.first().map(|u| u.key).unwrap_or(self.key)
    }

    /// Would the legal move `m` give check? Answered without making the
    /// move: direct checks, discovered checks, the rook of a castling move,
    /// en-passant captures (both pawns leave their squares) and promotions
    /// (by the new piece). The search of the alpha-beta family does not use
    /// it (it makes the move and asks `in_check`).
    pub fn gives_check(&self, m: Move) -> bool {
        let us = self.side;
        let them = us.flip();
        let ksq = self.king_square(them);
        let from = m.from_sq();
        let to = m.to_sq();
        let fl = m.flag();
        let moving = (self.board[from as usize] % 6) as usize;
        let landing = m.promotion().map(|p| p.index()).unwrap_or(moving);

        // Occupancy and our pieces by type after the move.
        let mut occ = (self.occupied() & !bit(from)) | bit(to);
        let mut ours = self.by_type;
        for bb in ours.iter_mut() {
            *bb &= self.by_color[us.index()] & !bit(from);
        }
        ours[landing] |= bit(to);
        if fl == flag::EN_PASSANT {
            let cap_sq = match us {
                Color::White => to - 8,
                Color::Black => to + 8,
            };
            occ &= !bit(cap_sq);
        } else if fl == flag::KING_CASTLE || fl == flag::QUEEN_CASTLE {
            let (rf, rt) = if fl == flag::KING_CASTLE { (to + 1, to - 1) } else { (to - 2, to + 1) };
            occ = (occ & !bit(rf)) | bit(rt);
            ours[ROOK] = (ours[ROOK] & !bit(rf)) | bit(rt);
        }

        let bq = ours[BISHOP] | ours[QUEEN];
        let rq = ours[ROOK] | ours[QUEEN];
        (pawn_attacks(them, ksq) & ours[PAWN]) != 0
            || (knight_attacks(ksq) & ours[KNIGHT]) != 0
            || (bq != 0 && bishop_attacks(ksq, occ) & bq != 0)
            || (rq != 0 && rook_attacks(ksq, occ) & rq != 0)
    }

    /// Zobrist key computed from scratch (for verification).
    pub fn compute_key(&self) -> u64 {
        let mut key = 0u64;
        for sq in 0..64usize {
            let code = self.board[sq];
            if code < NO_PIECE {
                key ^= ZOBRIST.piece[code as usize][sq];
            }
        }
        if self.side == Color::Black {
            key ^= ZOBRIST.side;
        }
        key ^= ZOBRIST.castling[(self.castling & 15) as usize];
        if self.ep < 64 {
            key ^= ZOBRIST.ep_file[file_of(self.ep) as usize];
        }
        key
    }

    // ----- attack queries -------------------------------------------------

    /// All pieces (both colours) attacking `sq`, given occupancy `occ`.
    #[inline]
    pub fn attackers_to(&self, sq: Square, occ: Bitboard) -> Bitboard {
        let bq = self.by_type[BISHOP] | self.by_type[QUEEN];
        let rq = self.by_type[ROOK] | self.by_type[QUEEN];
        (pawn_attacks(Color::White, sq) & self.by_type[PAWN] & self.by_color[1])
            | (pawn_attacks(Color::Black, sq) & self.by_type[PAWN] & self.by_color[0])
            | (knight_attacks(sq) & self.by_type[KNIGHT])
            | (king_attacks(sq) & self.by_type[KING])
            | (bishop_attacks(sq, occ) & bq)
            | (rook_attacks(sq, occ) & rq)
    }

    /// Is `sq` attacked by a piece of colour `by`, given occupancy `occ`?
    #[inline]
    pub fn is_attacked_by(&self, sq: Square, by: Color, occ: Bitboard) -> bool {
        let theirs = self.by_color[by.index()];
        if pawn_attacks(by.flip(), sq) & self.by_type[PAWN] & theirs != 0 {
            return true;
        }
        if knight_attacks(sq) & self.by_type[KNIGHT] & theirs != 0 {
            return true;
        }
        if king_attacks(sq) & self.by_type[KING] & theirs != 0 {
            return true;
        }
        let bq = (self.by_type[BISHOP] | self.by_type[QUEEN]) & theirs;
        if bq != 0 && bishop_attacks(sq, occ) & bq != 0 {
            return true;
        }
        let rq = (self.by_type[ROOK] | self.by_type[QUEEN]) & theirs;
        rq != 0 && rook_attacks(sq, occ) & rq != 0
    }

    /// Enemy pieces giving check to the side to move.
    #[inline]
    pub fn checkers(&self) -> Bitboard {
        self.attackers_to(self.king_square(self.side), self.occupied())
            & self.by_color[self.side.flip().index()]
    }

    #[inline]
    pub fn in_check(&self) -> bool {
        self.checkers() != 0
    }

    /// Would the en-passant capture `from` x `ep` by the side to move leave
    /// its own king safe? Handles every special case uniformly (pinned
    /// capturer, the two-pawns-leave-the-rank discovery, check evasion).
    pub fn ep_capture_is_legal(&self, from: Square, ep: Square) -> bool {
        if from >= 64 || ep >= 64 {
            return false;
        }
        let us = self.side;
        let them = us.flip();
        let cap_sq = match us {
            Color::White => ep.wrapping_sub(8),
            Color::Black => ep.wrapping_add(8),
        };
        if cap_sq >= 64 {
            return false;
        }
        let occ = (self.occupied() ^ bit(from) ^ bit(cap_sq)) | bit(ep);
        let ksq = self.king_square(us);
        let theirs = self.by_color[them.index()] & !bit(cap_sq);
        let bq = (self.by_type[BISHOP] | self.by_type[QUEEN]) & theirs;
        let rq = (self.by_type[ROOK] | self.by_type[QUEEN]) & theirs;
        (bishop_attacks(ksq, occ) & bq) == 0
            && (rook_attacks(ksq, occ) & rq) == 0
            && (knight_attacks(ksq) & self.by_type[KNIGHT] & theirs) == 0
            && (pawn_attacks(us, ksq) & self.by_type[PAWN] & theirs) == 0
            && (king_attacks(ksq) & self.by_type[KING] & theirs) == 0
    }

    fn any_legal_ep(&self, ep: Square, capturers: Bitboard) -> bool {
        bits(capturers).any(|from| self.ep_capture_is_legal(from, ep))
    }

    // ----- make / unmake --------------------------------------------------

    /// Plays a move produced by the legal move generator for this position.
    /// Passing any other move is a programming error.
    pub fn make_move(&mut self, m: Move) {
        let us = self.side;
        let them = us.flip();
        let (ui, ti) = (us.index(), them.index());
        let from = m.from_sq();
        let to = m.to_sq();
        let fl = m.flag();
        let (fi, toi) = (from as usize, to as usize);
        let moving = self.board[fi];
        debug_assert!(moving < NO_PIECE && (moving / 6) as usize == ui);
        let pt = (moving % 6) as usize;
        let z = &ZOBRIST;

        let mut undo = Undo {
            mv: m,
            captured: NO_PIECE,
            castling: self.castling,
            ep: self.ep,
            halfmove: self.halfmove,
            key: self.key,
        };
        let mut key = self.key;

        if self.ep < 64 {
            key ^= z.ep_file[file_of(self.ep) as usize];
            self.ep = NO_SQUARE;
        }
        self.halfmove = self.halfmove.saturating_add(1);

        if fl == flag::EN_PASSANT {
            let cap_sq = match us {
                Color::White => to - 8,
                Color::Black => to + 8,
            };
            let cap = piece_code(them, PieceType::Pawn);
            self.by_type[PAWN] ^= bit(cap_sq);
            self.by_color[ti] ^= bit(cap_sq);
            self.board[cap_sq as usize] = NO_PIECE;
            key ^= z.piece[cap as usize][cap_sq as usize];
            undo.captured = cap;
            self.halfmove = 0;
        } else if m.is_capture() {
            let cap = self.board[toi];
            debug_assert!(cap < NO_PIECE && (cap / 6) as usize == ti);
            self.by_type[(cap % 6) as usize] ^= bit(to);
            self.by_color[ti] ^= bit(to);
            key ^= z.piece[cap as usize][toi];
            undo.captured = cap;
            self.halfmove = 0;
        }

        let from_to = bit(from) | bit(to);
        self.by_color[ui] ^= from_to;
        self.board[fi] = NO_PIECE;
        if let Some(promo) = m.promotion() {
            let pcode = piece_code(us, promo);
            self.by_type[PAWN] ^= bit(from);
            self.by_type[promo.index()] ^= bit(to);
            self.board[toi] = pcode;
            key ^= z.piece[moving as usize][fi] ^ z.piece[pcode as usize][toi];
            self.halfmove = 0;
        } else {
            self.by_type[pt] ^= from_to;
            self.board[toi] = moving;
            key ^= z.piece[moving as usize][fi] ^ z.piece[moving as usize][toi];
            if pt == PAWN {
                self.halfmove = 0;
            }
        }

        if fl == flag::KING_CASTLE || fl == flag::QUEEN_CASTLE {
            let (rf, rt) = if fl == flag::KING_CASTLE {
                (to + 1, to - 1)
            } else {
                (to - 2, to + 1)
            };
            let rook = piece_code(us, PieceType::Rook);
            let rb = bit(rf) | bit(rt);
            self.by_type[ROOK] ^= rb;
            self.by_color[ui] ^= rb;
            self.board[rf as usize] = NO_PIECE;
            self.board[rt as usize] = rook;
            key ^= z.piece[rook as usize][rf as usize] ^ z.piece[rook as usize][rt as usize];
        }

        let rights = self.castling & CASTLE_MASK[fi] & CASTLE_MASK[toi];
        if rights != self.castling {
            key ^= z.castling[self.castling as usize] ^ z.castling[rights as usize];
            self.castling = rights;
        }

        key ^= z.side;
        self.side = them;
        if us == Color::Black {
            self.fullmove = self.fullmove.saturating_add(1);
        }

        if fl == flag::DOUBLE_PUSH {
            let ep = (from + to) / 2;
            let capturers = pawn_attacks(us, ep) & self.by_type[PAWN] & self.by_color[ti];
            if capturers != 0 && self.any_legal_ep(ep, capturers) {
                self.ep = ep;
                key ^= z.ep_file[file_of(ep) as usize];
            }
        }

        self.key = key;
        self.stack.push(undo);
        debug_assert_eq!(self.key, self.compute_key(), "incremental Zobrist key diverged");
    }

    /// Takes back the last move (no-op when there is none).
    pub fn unmake_move(&mut self) {
        let undo = match self.stack.pop() {
            Some(u) => u,
            None => return,
        };
        let m = undo.mv;
        let them = self.side;
        let us = them.flip();
        self.side = us;
        if us == Color::Black {
            self.fullmove = self.fullmove.saturating_sub(1).max(1);
        }
        self.castling = undo.castling;
        self.ep = undo.ep;
        self.halfmove = undo.halfmove;
        self.key = undo.key;
        if m.is_null() {
            return;
        }

        let (ui, ti) = (us.index(), them.index());
        let from = m.from_sq();
        let to = m.to_sq();
        let fl = m.flag();
        let (fi, toi) = (from as usize, to as usize);

        if fl == flag::KING_CASTLE || fl == flag::QUEEN_CASTLE {
            let (rf, rt) = if fl == flag::KING_CASTLE {
                (to + 1, to - 1)
            } else {
                (to - 2, to + 1)
            };
            let rb = bit(rf) | bit(rt);
            self.by_type[ROOK] ^= rb;
            self.by_color[ui] ^= rb;
            self.board[rt as usize] = NO_PIECE;
            self.board[rf as usize] = piece_code(us, PieceType::Rook);
        }

        let from_to = bit(from) | bit(to);
        self.by_color[ui] ^= from_to;
        if let Some(promo) = m.promotion() {
            self.by_type[promo.index()] ^= bit(to);
            self.by_type[PAWN] ^= bit(from);
            self.board[fi] = piece_code(us, PieceType::Pawn);
        } else {
            let moving = self.board[toi];
            self.by_type[(moving % 6) as usize] ^= from_to;
            self.board[fi] = moving;
        }
        self.board[toi] = NO_PIECE;

        if fl == flag::EN_PASSANT {
            let cap_sq = match us {
                Color::White => to - 8,
                Color::Black => to + 8,
            };
            self.by_type[PAWN] ^= bit(cap_sq);
            self.by_color[ti] ^= bit(cap_sq);
            self.board[cap_sq as usize] = undo.captured;
        } else if undo.captured < NO_PIECE {
            self.by_type[(undo.captured % 6) as usize] ^= bit(to);
            self.by_color[ti] ^= bit(to);
            self.board[toi] = undo.captured;
        }
        debug_assert_eq!(self.key, self.compute_key(), "unmake did not restore the position");
    }

    /// Passes the turn (for search techniques such as null-move pruning).
    /// Must not be used while in check. Taken back with `unmake_move`.
    pub fn make_null_move(&mut self) {
        let undo = Undo {
            mv: Move::NULL,
            captured: NO_PIECE,
            castling: self.castling,
            ep: self.ep,
            halfmove: self.halfmove,
            key: self.key,
        };
        if self.ep < 64 {
            self.key ^= ZOBRIST.ep_file[file_of(self.ep) as usize];
            self.ep = NO_SQUARE;
        }
        self.key ^= ZOBRIST.side;
        self.halfmove = self.halfmove.saturating_add(1);
        if self.side == Color::Black {
            self.fullmove = self.fullmove.saturating_add(1);
        }
        self.side = self.side.flip();
        self.stack.push(undo);
    }

    // ----- moves ----------------------------------------------------------

    /// All legal moves of the side to move.
    pub fn legal_moves(&self) -> MoveList {
        let mut list = MoveList::new();
        generate_legal(self, &mut list);
        list
    }

    /// Parses a move in UCI notation and matches it against the legal moves.
    /// Returns `None` for anything that is not a legal move here.
    pub fn parse_uci_move(&self, s: &str) -> Option<Move> {
        if !s.is_ascii() || s.len() < 4 || s.len() > 5 {
            return None;
        }
        let from = parse_square(s.get(0..2)?)?;
        let to = parse_square(s.get(2..4)?)?;
        let promo = match s.as_bytes().get(4) {
            None => None,
            Some(b'q') => Some(PieceType::Queen),
            Some(b'r') => Some(PieceType::Rook),
            Some(b'b') => Some(PieceType::Bishop),
            Some(b'n') => Some(PieceType::Knight),
            Some(_) => return None,
        };
        self.legal_moves()
            .iter()
            .copied()
            .find(|m| m.from_sq() == from && m.to_sq() == to && m.promotion() == promo)
    }

    // ----- game state -----------------------------------------------------

    /// How often the current position has occurred in the game so far,
    /// including the current occurrence (1 = first time).
    pub fn repetition_count(&self) -> u32 {
        let n = self.stack.len();
        let limit = (self.halfmove as usize).min(n);
        let mut count = 1;
        let mut d = 1;
        while d <= limit {
            let u = &self.stack[n - d];
            if u.mv.is_null() {
                break;
            }
            if d % 2 == 0 && u.key == self.key {
                count += 1;
            }
            d += 1;
        }
        count
    }

    /// Repetition test for search trees: true when the current position
    /// already occurred once inside the search tree (within the last `ply`
    /// plies) or at least twice anywhere in the game history.
    pub fn is_search_repetition(&self, ply: usize) -> bool {
        let n = self.stack.len();
        let limit = (self.halfmove as usize).min(n);
        let mut seen = 0;
        let mut d = 1;
        while d <= limit {
            let u = &self.stack[n - d];
            if u.mv.is_null() {
                break;
            }
            if d % 2 == 0 && u.key == self.key {
                if d <= ply {
                    return true;
                }
                seen += 1;
                if seen >= 2 {
                    return true;
                }
            }
            d += 1;
        }
        false
    }

    /// Neither side can possibly deliver mate: K v K, K+N v K, K+B v K, or
    /// kings plus any number of bishops that all stand on one square colour.
    pub fn is_insufficient_material(&self) -> bool {
        if self.by_type[PAWN] | self.by_type[ROOK] | self.by_type[QUEEN] != 0 {
            return false;
        }
        let knights = self.by_type[KNIGHT];
        let bishops = self.by_type[BISHOP];
        if knights != 0 {
            return bishops == 0 && knights.count_ones() == 1;
        }
        bishops & DARK_SQUARES == 0 || bishops & LIGHT_SQUARES == 0
    }

    /// 50-move rule counter reached (the caller decides about mate first).
    #[inline]
    pub fn is_fifty_move_draw(&self) -> bool {
        self.halfmove >= 100
    }

    /// Game status including the history given to this object. Precedence:
    /// checkmate, stalemate, insufficient material, 50-move rule, threefold
    /// repetition.
    pub fn status(&self) -> Status {
        if self.legal_moves().is_empty() {
            return if self.in_check() {
                Status::Checkmate
            } else {
                Status::Stalemate
            };
        }
        if self.is_insufficient_material() {
            Status::DrawInsufficient
        } else if self.is_fifty_move_draw() {
            Status::Draw50Move
        } else if self.repetition_count() >= 3 {
            Status::DrawRepetition
        } else {
            Status::Ongoing
        }
    }

    /// Human-readable diagram (rank 8 at the top).
    pub fn diagram(&self) -> String {
        let mut s = String::new();
        let sep = " +---+---+---+---+---+---+---+---+\n";
        s.push_str(sep);
        for rank in (0..8u8).rev() {
            for file in 0..8u8 {
                let code = self.board[(rank * 8 + file) as usize];
                let c = if code < NO_PIECE {
                    crate::types::piece_char(code)
                } else {
                    ' '
                };
                s.push_str(" | ");
                s.push(c);
            }
            s.push_str(" | ");
            s.push((b'1' + rank) as char);
            s.push('\n');
            s.push_str(sep);
        }
        s.push_str("   a   b   c   d   e   f   g   h");
        s
    }
}

impl std::fmt::Debug for Position {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Position({})", self.to_fen())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::rng::SplitMix64;

    /// `gives_check` agrees with making the move and asking `in_check`, on
    /// random games (with a bias toward captures, promotions and checks)
    /// and on positions full of special moves.
    #[test]
    fn gives_check_matches_make_move() {
        let starts = [
            START_FEN,
            "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
            "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
            "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
            "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
            "4k3/8/8/2KPp2r/8/8/8/8 w - e6 0 1",
            "3k4/8/8/8/8/8/8/R3K2R w KQ - 0 1",
            "r3k2r/8/8/8/8/8/8/4K3 b kq - 0 1",
            "8/1P4k1/8/8/8/8/6p1/4K3 w - - 0 1",
        ];
        let mut rng = SplitMix64::new(20_261_129);
        let mut checked = 0u64;
        let mut checks = 0u64;
        let mut round = 0usize;
        while checked < 100_000 {
            let mut pos = Position::from_fen(starts[round % starts.len()]).unwrap();
            round += 1;
            for _ in 0..120 {
                let legal = pos.legal_moves();
                if legal.is_empty() {
                    break;
                }
                for &m in legal.as_slice() {
                    let mut after = pos.clone();
                    after.make_move(m);
                    let expect = after.in_check();
                    assert_eq!(pos.gives_check(m), expect, "{} in {}", m.to_uci(), pos.to_fen());
                    checked += 1;
                    checks += expect as u64;
                }
                let moves = legal.as_slice();
                let special: Vec<Move> = moves
                    .iter()
                    .copied()
                    .filter(|&m| m.is_capture() || m.is_promotion() || pos.gives_check(m))
                    .collect();
                let m = if !special.is_empty() && rng.below(3) == 0 {
                    special[rng.below(special.len() as u64) as usize]
                } else {
                    moves[rng.below(moves.len() as u64) as usize]
                };
                pos.make_move(m);
            }
        }
        assert!(checks > 2_000, "only {checks} checking moves among {checked}");
    }

    #[test]
    fn start_key_is_the_key_before_the_first_move() {
        let mut pos = Position::startpos();
        let start = pos.key();
        assert_eq!(pos.start_key(), start);
        for uci in ["e2e4", "e7e5", "g1f3"] {
            let m = pos.parse_uci_move(uci).unwrap();
            pos.make_move(m);
            assert_eq!(pos.start_key(), start);
        }
        assert_ne!(pos.key(), start);
    }
}
