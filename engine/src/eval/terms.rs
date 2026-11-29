//! The evaluation terms of the twelve groups.
//!
//! `Terms::compute` fills a `Tally` with the raw (unweighted) middlegame and
//! endgame value of every group for both colours. Which terms run, and how
//! precisely, is decided by the `Knowledge` of the parameters; the group
//! multipliers are applied later in `eval::combine`.
//!
//! Colour symmetry: every term is written once for a generic colour `us`
//! and only uses helpers that mirror exactly under a rank flip, so a
//! colour-flipped position yields the same tally with the colours swapped.

use crate::attacks::{bishop_attacks, king_attacks, knight_attacks, pawn_attacks, rook_attacks};
use crate::bitboard::{bit, bits, Bitboard, DARK_SQUARES, LIGHT_SQUARES};
use crate::position::{Position, BLACK_OO, BLACK_OOO, WHITE_OO, WHITE_OOO};
use crate::types::{file_of, rank_of, Color, PieceType, Square};

use super::masks::{
    distance, pawn_attacks_bb, pawn_double_attacks_bb, popcount, rearmost, rel_rank, rel_rank_bb,
    rel_sq, shift_down, shift_up, square_up, ADJACENT_FILES, ATTACK_SPAN, CENTER_FILES, FILES,
    FORWARD_FILE, FORWARD_RANKS, PASSED_MASK, RANKS,
};
use super::params::{EvalParams, Group, Knowledge, NUM_GROUPS};
use super::psqt::BISHOP_PAIR;
use super::score::{s, Score};

pub(crate) const COLORS: [Color; 2] = [Color::White, Color::Black];

/// Largest game phase (all minor and major pieces on the board).
pub const MAX_PHASE: i32 = 24;

// ----- material ---------------------------------------------------------

/// Knights gain and rooks lose value with every own pawn above five
/// (Kaufman's material imbalance observations).
const KNIGHT_PER_PAWN: Score = s(4, 4);
const ROOK_PER_PAWN: Score = s(-6, -6);
/// The second rook is worth a little less than the first.
const ROOK_PAIR: Score = s(-10, -10);

// ----- pawn structure ---------------------------------------------------

const ISOLATED: Score = s(-10, -14);
const ISOLATED_OPEN: Score = s(-18, -18);
const DOUBLED: Score = s(-10, -20);
const BACKWARD: Score = s(-8, -10);
const BACKWARD_OPEN: Score = s(-16, -14);
/// Middlegame bonus of a connected pawn (phalanx or defended) by relative
/// rank; the endgame bonus is half of it.
const CONNECTED: [i32; 8] = [0, 2, 6, 10, 18, 32, 55, 0];
/// A centre pawn on its starting square with a piece directly in front.
const BLOCKED_CENTER: Score = s(-16, 0);

// ----- passed pawns -----------------------------------------------------

const PASSED_MG: [i32; 8] = [0, 4, 6, 12, 28, 55, 90, 0];
const PASSED_EG: [i32; 8] = [0, 10, 14, 26, 50, 90, 150, 0];
/// Weight of the king distances to the stop square, by relative rank.
const PASSED_KING_WEIGHT: [i32; 8] = [0, 0, 0, 1, 2, 4, 6, 0];
const PASSED_PROTECTED: Score = s(8, 16);
const CANDIDATE_MG: [i32; 8] = [0, 2, 4, 8, 16, 30, 0, 0];
const CANDIDATE_EG: [i32; 8] = [0, 4, 8, 16, 30, 55, 0, 0];

// ----- mobility ---------------------------------------------------------

#[rustfmt::skip]
const KNIGHT_MOB: [Score; 9] = [
    s(-35, -40), s(-22, -25), s(-8, -10), s(0, 0), s(6, 6), s(12, 11), s(17, 15), s(21, 18),
    s(24, 20),
];
#[rustfmt::skip]
const BISHOP_MOB: [Score; 14] = [
    s(-25, -35), s(-12, -20), s(0, -6), s(8, 4), s(14, 12), s(19, 18), s(23, 23), s(26, 27),
    s(29, 30), s(31, 33), s(33, 35), s(35, 37), s(37, 38), s(38, 39),
];
#[rustfmt::skip]
const ROOK_MOB: [Score; 15] = [
    s(-25, -40), s(-15, -25), s(-8, -10), s(-3, 0), s(1, 8), s(4, 15), s(7, 21), s(10, 27),
    s(12, 32), s(14, 36), s(16, 40), s(18, 43), s(19, 46), s(20, 48), s(21, 50),
];
#[rustfmt::skip]
const QUEEN_MOB: [Score; 28] = [
    s(-15, -30), s(-10, -20), s(-6, -12), s(-3, -6), s(0, -2), s(2, 2), s(4, 5), s(6, 8),
    s(7, 11), s(8, 14), s(9, 16), s(10, 18), s(11, 20), s(12, 22), s(13, 24), s(14, 26),
    s(15, 27), s(16, 28), s(16, 29), s(17, 30), s(17, 31), s(18, 32), s(18, 33), s(19, 34),
    s(19, 35), s(20, 36), s(20, 36), s(20, 36),
];

// ----- rooks and files --------------------------------------------------

const ROOK_OPEN_FILE: Score = s(22, 10);
const ROOK_SEMI_OPEN_FILE: Score = s(10, 6);
const ROOK_ON_SEVENTH: Score = s(14, 28);
const QUEEN_ON_SEVENTH: Score = s(6, 14);
const DOUBLED_ROOKS: Score = s(8, 6);
const TRAPPED_ROOK: Score = s(-25, -5);

// ----- minor pieces -----------------------------------------------------

/// Outpost on the fourth rank; twice as much on the fifth and sixth.
const KNIGHT_OUTPOST: Score = s(10, 5);
const BISHOP_OUTPOST: Score = s(5, 2);
/// Per own pawn on the bishop's square colour (times 1 + blocked centre
/// pawns, capped at `BAD_BISHOP_CAP` units).
const BAD_BISHOP: Score = s(-1, -3);
const BAD_BISHOP_CAP: i32 = 16;
const MINOR_BEHIND_PAWN: Score = s(5, 1);
const TRAPPED_BISHOP: Score = s(-70, -70);
const TRAPPED_BISHOP_HALF: Score = s(-35, -35);

// ----- king -------------------------------------------------------------

/// Shelter value of one file by the relative rank of the own pawn closest
/// to the king (index 0 = no pawn on the file).
const SHELTER: [i32; 8] = [-16, 15, 9, 2, -3, -6, -8, -8];
/// Extra penalty when the king's own file has no own pawn.
const KING_FILE_OPEN: i32 = -6;
/// Penalty for an enemy pawn storming on a shelter file, by its rank seen
/// from the defender.
const STORM: [i32; 8] = [0, 0, 20, 12, 5, 1, 0, 0];
/// Deduction for a king on the d- or e-file.
const CENTRE_KING_COST: i32 = 10;
/// Deduction for a shelter that still has to be reached by castling.
const CASTLE_SHORT_COST: i32 = 6;
const CASTLE_LONG_COST: i32 = 9;

/// Attack units of a piece that reaches the enemy king ring, by piece type.
const ATTACK_UNITS: [i32; 6] = [0, 2, 2, 3, 5, 0];
const SAFE_CHECK_KNIGHT: i32 = 4;
const SAFE_CHECK_BISHOP: i32 = 3;
const SAFE_CHECK_ROOK: i32 = 5;
const SAFE_CHECK_QUEEN: i32 = 6;
const WEAK_RING_SQUARE: i32 = 2;
/// Upper bound of the king-attack bonus (middlegame centipawns).
const KING_ATTACK_CAP: i32 = 500;

// ----- space ------------------------------------------------------------

/// Space bonus = safe squares x (own pieces - 1)^2 / this.
const SPACE_DIVISOR: i32 = 120;

// ----- threats ----------------------------------------------------------

const THREAT_BY_PAWN: Score = s(45, 30);
const HANGING_PIECE: Score = s(32, 22);
const HANGING_PAWN: Score = s(6, 14);
const MINOR_ON_ROOK: Score = s(22, 18);
const MINOR_ON_QUEEN: Score = s(30, 24);
const ROOK_ON_QUEEN: Score = s(24, 14);
const PAWN_PUSH_THREAT: Score = s(10, 8);

// ----- tempo ------------------------------------------------------------

const TEMPO: Score = s(12, 6);

/// Raw value of every group for both colours.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Tally {
    pub group: [[Score; 2]; NUM_GROUPS],
}

impl Tally {
    pub const ZERO: Tally = Tally { group: [[Score::ZERO; 2]; NUM_GROUPS] };

    #[inline(always)]
    fn add(&mut self, g: Group, c: usize, v: Score) {
        self.group[g.index()][c] += v;
    }
}

/// Facts about the position that the endgame rules reuse.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Facts {
    /// Game phase, 0 (bare kings and pawns) ..= 24 (all pieces).
    pub phase: i32,
    /// Passed pawns of each colour.
    pub passed: [Bitboard; 2],
}

/// The maps and counts the terms are computed from. An evaluation extra
/// (`EvalExtra::add_terms`) may read them once every group is computed;
/// the maps a knowledge level does not need stay empty.
pub struct Terms<'a> {
    pub(crate) pos: &'a Position,
    pub(crate) k: Knowledge,
    pub(crate) occ: Bitboard,
    pub(crate) pawns: [Bitboard; 2],
    pub(crate) ksq: [Square; 2],
    pub(crate) phase: i32,
    pub(crate) passed: [Bitboard; 2],
    pub(crate) candidates: [Bitboard; 2],
    /// Squares attacked by the pawns of each colour.
    pub(crate) pawn_att: [Bitboard; 2],
    pub(crate) att_by: [[Bitboard; 6]; 2],
    pub(crate) att_all: [Bitboard; 2],
    pub(crate) att2: [Bitboard; 2],
    /// Zone around the king of each colour (the target of the other side).
    pub(crate) king_ring: [Bitboard; 2],
    /// Pieces of each colour that reach the enemy king ring.
    pub(crate) k_attackers: [i32; 2],
    pub(crate) k_units: [i32; 2],
    pub(crate) k_ring_hits: [i32; 2],
}

/// Computes all groups, then lets `extra` add its own terms to the tally
/// (reading the maps). Returns the facts the endgame rules need.
#[inline]
pub(crate) fn compute_with<F: FnOnce(&Terms<'_>, &mut Tally)>(
    pos: &Position,
    p: &EvalParams,
    tally: &mut Tally,
    extra: F,
) -> Facts {
    let k = p.know;
    let mut t = Terms {
        pos,
        k,
        occ: pos.occupied(),
        pawns: [
            pos.pieces(Color::White, PieceType::Pawn),
            pos.pieces(Color::Black, PieceType::Pawn),
        ],
        ksq: [pos.king_square(Color::White), pos.king_square(Color::Black)],
        phase: 0,
        passed: [0; 2],
        candidates: [0; 2],
        pawn_att: [0; 2],
        att_by: [[0; 6]; 2],
        att_all: [0; 2],
        att2: [0; 2],
        king_ring: [0; 2],
        k_attackers: [0; 2],
        k_units: [0; 2],
        k_ring_hits: [0; 2],
    };

    t.material_and_psqt(p, tally);
    for us in COLORS {
        t.pawn_structure(us, tally);
    }
    // The level table switches mobility on before every other term that
    // needs the piece loop, but a hand-made `Knowledge` must work as well.
    if k.needs_attacks() || k.space || k.rooks > 0 || k.minors > 0 {
        t.init_attacks();
        for us in COLORS {
            t.pieces(us, tally);
        }
    }
    for us in COLORS {
        if k.shelter > 0 {
            t.shelter(us, tally);
        }
        if k.attack > 0 {
            t.king_attack(us, tally);
        }
        if k.passed > 0 {
            t.passed_pawns(us, tally);
        }
        if k.threats > 0 {
            t.threats(us, tally);
        }
        if k.space {
            t.space(us, tally);
        }
    }
    if k.tempo {
        tally.add(Group::Tempo, pos.side_to_move().index(), TEMPO);
    }
    extra(&t, tally);
    Facts { phase: t.phase, passed: t.passed }
}

impl Terms<'_> {
    fn material_and_psqt(&mut self, p: &EvalParams, tally: &mut Tally) {
        let pos = self.pos;
        let mut phase = 0;
        for us in COLORS {
            let ui = us.index();
            let mut material = Score::ZERO;
            let mut psq = Score::ZERO;
            let mut count = [0i32; 5];
            for pt in [
                PieceType::Pawn,
                PieceType::Knight,
                PieceType::Bishop,
                PieceType::Rook,
                PieceType::Queen,
            ] {
                let bb = pos.pieces(us, pt);
                let n = popcount(bb);
                count[pt.index()] = n;
                material += p.material[pt.index()] * n;
                let table = &p.pst[pt.index()];
                for sq in bits(bb) {
                    psq += table[rel_sq(us, sq) as usize];
                }
            }
            psq += p.pst[PieceType::King.index()][rel_sq(us, self.ksq[ui]) as usize];
            phase += count[1] + count[2] + 2 * count[3] + 4 * count[4];

            if self.k.bishop_pair {
                let bishops = pos.pieces(us, PieceType::Bishop);
                if bishops & LIGHT_SQUARES != 0 && bishops & DARK_SQUARES != 0 {
                    material += BISHOP_PAIR;
                }
            }
            if self.k.imbalance {
                let d = count[0] - 5;
                material += KNIGHT_PER_PAWN * (d * count[1]);
                material += ROOK_PER_PAWN * (d * count[3]);
                if count[3] >= 2 {
                    material += ROOK_PAIR;
                }
            }
            tally.add(Group::Material, ui, material);
            tally.add(Group::PieceSquare, ui, psq);
        }
        self.phase = phase.min(MAX_PHASE);
    }

    /// Pawn structure of `us`; also finds the passed and candidate pawns
    /// (always, because the endgame rules need the passed pawns).
    fn pawn_structure(&mut self, us: Color, tally: &mut Tally) {
        let them = us.flip();
        let (ui, ti) = (us.index(), them.index());
        let ours = self.pawns[ui];
        let theirs = self.pawns[ti];
        let level = self.k.pawns;
        let want_candidates = self.k.passed >= 3;
        let mut score = Score::ZERO;
        let mut passed = 0u64;
        let mut candidates = 0u64;

        for sq in bits(ours) {
            let si = sq as usize;
            let front = FORWARD_FILE[ui][si];
            let stoppers = PASSED_MASK[ui][si] & theirs;
            // An own pawn further up the file: this is the rear doubled pawn.
            let doubled = front & ours != 0;
            if stoppers == 0 && !doubled {
                passed |= bit(sq);
                if level == 0 {
                    continue;
                }
            }
            if level == 0 && !want_candidates {
                continue;
            }
            let neighbours = ours & ADJACENT_FILES[file_of(sq) as usize];
            let opposed = front & theirs != 0;
            let level_or_behind = neighbours & !FORWARD_RANKS[ui][si];

            if level >= 1 {
                if neighbours == 0 {
                    score += if opposed { ISOLATED } else { ISOLATED_OPEN };
                }
                if doubled {
                    score += DOUBLED;
                }
            }
            if level >= 2 {
                let phalanx = neighbours & RANKS[rank_of(sq) as usize];
                let supported = pawn_attacks(them, sq) & ours;
                if phalanx | supported != 0 {
                    let v = CONNECTED[rel_rank(us, sq) as usize];
                    score += s(v, v / 2);
                } else if neighbours != 0 && level_or_behind == 0 {
                    // Backward: no own pawn beside or behind it on the
                    // adjacent files, and it cannot safely advance.
                    let stop = square_up(us, sq);
                    let stop_controlled = pawn_attacks(us, stop) & theirs != 0;
                    let stop_blocked = theirs & bit(stop) != 0;
                    if stop_controlled || stop_blocked {
                        score += if opposed { BACKWARD } else { BACKWARD_OPEN };
                    }
                }
            }
            if want_candidates && stoppers != 0 && !opposed && !doubled {
                // Candidate: the file is open and the own pawns beside or
                // behind are at least as many as the enemy pawns that guard
                // the way.
                if popcount(level_or_behind) >= popcount(stoppers) {
                    candidates |= bit(sq);
                }
            }
        }
        if level >= 2 {
            let start = ours & rel_rank_bb(us, 1) & (FILES[3] | FILES[4]);
            let blocked = shift_up(us, start) & self.occ;
            score += BLOCKED_CENTER * popcount(blocked);
        }
        self.passed[ui] = passed;
        self.candidates[ui] = candidates;
        if level >= 1 {
            tally.add(Group::PawnStructure, ui, score);
        }
    }

    fn init_attacks(&mut self) {
        for us in COLORS {
            let ui = us.index();
            let king_att = king_attacks(self.ksq[ui]);
            let pawn_att = pawn_attacks_bb(us, self.pawns[ui]);
            self.pawn_att[ui] = pawn_att;
            self.att_by[ui][PieceType::Pawn.index()] = pawn_att;
            self.att_by[ui][PieceType::King.index()] = king_att;
            self.att2[ui] = (pawn_att & king_att) | pawn_double_attacks_bb(us, self.pawns[ui]);
            self.att_all[ui] = pawn_att | king_att;
            let base = king_att | bit(self.ksq[ui]);
            self.king_ring[ui] = base | shift_up(us, base);
        }
    }

    #[inline(always)]
    fn add_attacks(&mut self, ui: usize, pt: PieceType, att: Bitboard) {
        self.att2[ui] |= self.att_all[ui] & att;
        self.att_all[ui] |= att;
        self.att_by[ui][pt.index()] |= att;
    }

    /// Registers a piece of colour `ui` with attack set `att` as an attacker
    /// of the enemy king if it reaches the king ring.
    #[inline(always)]
    fn king_attacker(&mut self, ui: usize, pt: PieceType, att: Bitboard) {
        let ti = 1 - ui;
        if att & self.king_ring[ti] != 0 {
            self.k_attackers[ui] += 1;
            self.k_units[ui] += ATTACK_UNITS[pt.index()];
            self.k_ring_hits[ui] += popcount(att & king_attacks(self.ksq[ti]));
        }
    }

    /// Knights, bishops, rooks and queens of `us`: attack maps, mobility,
    /// minor-piece quality, rooks and files, king attackers.
    fn pieces(&mut self, us: Color, tally: &mut Tally) {
        let them = us.flip();
        let (ui, ti) = (us.index(), them.index());
        let pos = self.pos;
        let k = self.k;
        let occ = self.occ;
        let own = pos.color_bb(us);
        let our_pawns = self.pawns[ui];
        let their_pawns = self.pawns[ti];
        let knights = pos.pieces(us, PieceType::Knight);
        let bishops = pos.pieces(us, PieceType::Bishop);
        let rooks = pos.pieces(us, PieceType::Rook);
        let queens = pos.pieces(us, PieceType::Queen);

        let precise = k.mobility >= 3;
        // Squares that count for mobility. Precise: everything except own
        // blocked or unadvanced pawns, the own king, and squares attacked by
        // enemy pawns. Otherwise: every square not occupied by an own piece.
        let area = if precise {
            let low_or_blocked =
                our_pawns & (shift_down(us, occ) | rel_rank_bb(us, 1) | rel_rank_bb(us, 2));
            !(low_or_blocked | bit(self.ksq[ui]) | self.pawn_att[ti])
        } else {
            !own
        };
        // Precise mobility looks through the own queen (bishops) and the
        // own queen and rooks (rooks): batteries count.
        let occ_b = if precise { occ ^ queens } else { occ };
        let occ_r = if precise { occ ^ queens ^ rooks } else { occ };

        let mut mob = Score::ZERO;
        let mut minors = Score::ZERO;
        let mut rook_score = Score::ZERO;

        for sq in bits(knights) {
            let att = knight_attacks(sq);
            self.add_attacks(ui, PieceType::Knight, att);
            self.king_attacker(ui, PieceType::Knight, att);
            if k.mobility >= 1 {
                let n = popcount(att & area);
                mob += if precise { KNIGHT_MOB[n.min(8) as usize] } else { s(4, 4) * (n - 4) };
            }
            if k.minors >= 1 {
                minors += self.minor_common(us, sq, KNIGHT_OUTPOST);
            }
        }

        for sq in bits(bishops) {
            let att = bishop_attacks(sq, occ_b);
            self.add_attacks(ui, PieceType::Bishop, att);
            self.king_attacker(ui, PieceType::Bishop, att);
            if k.mobility >= 1 {
                let n = popcount(att & area);
                mob += if precise { BISHOP_MOB[n.min(13) as usize] } else { s(5, 5) * (n - 6) };
            }
            if k.minors >= 1 {
                minors += self.minor_common(us, sq, BISHOP_OUTPOST);
                let colour = if bit(sq) & LIGHT_SQUARES != 0 { LIGHT_SQUARES } else { DARK_SQUARES };
                let same = popcount(our_pawns & colour);
                let blocked = popcount(our_pawns & CENTER_FILES & shift_down(us, occ));
                minors += BAD_BISHOP * (same * (1 + blocked)).min(BAD_BISHOP_CAP);
                if k.minors >= 2 {
                    minors += self.trapped_bishop(us, sq);
                }
            }
        }

        let their_king_rank = rel_rank(us, self.ksq[ti]);
        let seventh = rel_rank_bb(us, 6);
        let seventh_matters = their_king_rank == 7 || their_pawns & seventh != 0;

        for sq in bits(rooks) {
            let att = rook_attacks(sq, occ_r);
            self.add_attacks(ui, PieceType::Rook, att);
            self.king_attacker(ui, PieceType::Rook, att);
            if k.mobility >= 2 {
                let n = popcount(att & area);
                mob += if precise { ROOK_MOB[n.min(14) as usize] } else { s(2, 4) * (n - 7) };
            }
            if k.rooks >= 1 {
                let file = FILES[file_of(sq) as usize];
                let open_for_us = file & our_pawns == 0;
                if open_for_us {
                    rook_score +=
                        if file & their_pawns == 0 { ROOK_OPEN_FILE } else { ROOK_SEMI_OPEN_FILE };
                }
                if k.rooks >= 2 && bit(sq) & seventh != 0 && seventh_matters {
                    rook_score += ROOK_ON_SEVENTH;
                }
                if k.rooks >= 3 {
                    if open_for_us && FORWARD_FILE[ui][sq as usize] & rooks != 0 {
                        rook_score += DOUBLED_ROOKS;
                    }
                    // A rook shut in by its own king that has lost (or
                    // used up) the right to castle.
                    if popcount(rook_attacks(sq, occ) & !own) <= 3 {
                        let kf = file_of(self.ksq[ui]);
                        let rf = file_of(sq);
                        if (kf < 4) == (rf < kf) {
                            let rights = pos.castling_rights()
                                & match us {
                                    Color::White => WHITE_OO | WHITE_OOO,
                                    Color::Black => BLACK_OO | BLACK_OOO,
                                };
                            rook_score += TRAPPED_ROOK * if rights == 0 { 2 } else { 1 };
                        }
                    }
                }
            }
        }

        for sq in bits(queens) {
            let att = bishop_attacks(sq, occ) | rook_attacks(sq, occ);
            self.add_attacks(ui, PieceType::Queen, att);
            self.king_attacker(ui, PieceType::Queen, att);
            if k.mobility >= 2 {
                let n = popcount(att & area);
                mob += if precise { QUEEN_MOB[n.min(27) as usize] } else { s(1, 2) * (n - 13) };
            }
            if k.rooks >= 3 && bit(sq) & seventh != 0 && seventh_matters {
                rook_score += QUEEN_ON_SEVENTH;
            }
        }

        if k.mobility >= 1 {
            tally.add(Group::Mobility, ui, mob);
        }
        if k.minors >= 1 {
            tally.add(Group::Minors, ui, minors);
        }
        if k.rooks >= 1 {
            tally.add(Group::Rooks, ui, rook_score);
        }
    }

    /// Outpost and (at the higher level) "behind a pawn" for one minor piece.
    #[inline]
    fn minor_common(&self, us: Color, sq: Square, outpost: Score) -> Score {
        let them = us.flip();
        let (ui, ti) = (us.index(), them.index());
        let mut v = Score::ZERO;
        let r = rel_rank(us, sq);
        if (3..=5).contains(&r)
            && pawn_attacks(them, sq) & self.pawns[ui] != 0
            && ATTACK_SPAN[ui][sq as usize] & self.pawns[ti] == 0
        {
            // An outpost in the enemy half counts double.
            v += if r >= 4 { outpost * 2 } else { outpost };
        }
        if self.k.minors >= 2 && shift_down(us, self.pawns[0] | self.pawns[1]) & bit(sq) != 0 {
            v += MINOR_BEHIND_PAWN;
        }
        v
    }

    /// The classic bishops caught behind enemy pawns on a7/h7, b8/g8 and
    /// (half as bad) a6/h6, seen from `us`.
    fn trapped_bishop(&self, us: Color, sq: Square) -> Score {
        let their_pawns = self.pawns[us.flip().index()];
        let pawn_on = |rel: Square| their_pawns & bit(rel_sq(us, rel)) != 0;
        match rel_sq(us, sq) {
            48 if pawn_on(41) => TRAPPED_BISHOP,
            55 if pawn_on(46) => TRAPPED_BISHOP,
            57 if pawn_on(50) => TRAPPED_BISHOP,
            62 if pawn_on(53) => TRAPPED_BISHOP,
            40 if pawn_on(33) => TRAPPED_BISHOP_HALF,
            47 if pawn_on(38) => TRAPPED_BISHOP_HALF,
            _ => Score::ZERO,
        }
    }

    /// Shelter value (middlegame centipawns, positive = safe) of a king of
    /// colour `us` standing on `ksq`.
    fn shelter_at(&self, us: Color, ksq: Square) -> i32 {
        let ui = us.index();
        let ti = 1 - ui;
        let king_file = file_of(ksq) as usize;
        let centre = king_file.clamp(1, 6);
        // Pawns level with the king or in front of it.
        let zone = FORWARD_RANKS[ui][ksq as usize] | RANKS[rank_of(ksq) as usize];
        let ours = self.pawns[ui] & zone;
        let theirs = self.pawns[ti] & zone;
        let mut v = 0;
        // (`f` is compared with the king's file as well as used as an index.)
        #[allow(clippy::needless_range_loop)]
        for f in centre - 1..=centre + 1 {
            let own_file = ours & FILES[f];
            let r_own = if own_file != 0 { rel_rank(us, rearmost(us, own_file)) as usize } else { 0 };
            v += SHELTER[r_own];
            if r_own == 0 && f == king_file {
                v += KING_FILE_OPEN;
            }
            if self.k.shelter >= 2 {
                let their_file = theirs & FILES[f];
                if their_file != 0 {
                    let r_their = rel_rank(us, rearmost(us, their_file)) as usize;
                    let penalty = STORM[r_their];
                    // A storming pawn that is blocked by our pawn is slow.
                    v -= if r_own != 0 && r_their == r_own + 1 { penalty / 3 } else { penalty };
                }
            }
        }
        // The centre files open sooner or later: a pawn wall there is worth
        // less than the same wall on a wing.
        if king_file == 3 || king_file == 4 {
            v = if v > 0 { v / 2 } else { v } - CENTRE_KING_COST;
        }
        v
    }

    /// Own king safety of `us`: the shelter where the king stands, or the
    /// one it can still castle into if that is better.
    fn shelter(&mut self, us: Color, tally: &mut Tally) {
        let ui = us.index();
        let mut v = self.shelter_at(us, self.ksq[ui]);
        let rights = self.pos.castling_rights();
        let (short, long, g1, c1) = match us {
            Color::White => (WHITE_OO, WHITE_OOO, 6u8, 2u8),
            Color::Black => (BLACK_OO, BLACK_OOO, 62u8, 58u8),
        };
        if rights & short != 0 {
            v = v.max(self.shelter_at(us, g1) - CASTLE_SHORT_COST);
        }
        if rights & long != 0 {
            v = v.max(self.shelter_at(us, c1) - CASTLE_LONG_COST);
        }
        // Without the enemy queen the shelter matters half as much.
        if self.k.shelter >= 2 && self.pos.pieces(us.flip(), PieceType::Queen) == 0 {
            v /= 2;
        }
        tally.add(Group::KingSafety, ui, s(v, 0));
    }

    /// Pressure of the pieces of `us` on the enemy king.
    fn king_attack(&mut self, us: Color, tally: &mut Tally) {
        let (ui, ti) = (us.index(), 1 - us.index());
        if self.k_attackers[ui] < 2 {
            return;
        }
        let mut units = self.k_units[ui];
        if self.k.attack == 1 {
            units = units * 3 / 2;
        } else {
            let their_ksq = self.ksq[ti];
            let around = king_attacks(their_ksq);
            units += self.k_ring_hits[ui];
            // Squares next to the king that we attack and that only the
            // king (or nothing) defends.
            let defended = self.att_by[ti][PieceType::Pawn.index()]
                | self.att_by[ti][PieceType::Knight.index()]
                | self.att_by[ti][PieceType::Bishop.index()]
                | self.att_by[ti][PieceType::Rook.index()]
                | self.att_by[ti][PieceType::Queen.index()];
            let weak = around & self.att_all[ui] & !defended;
            units += WEAK_RING_SQUARE * popcount(weak);
            // Checks from squares the enemy does not control (or controls
            // only with the king while we attack them twice).
            let safe = !self.pos.color_bb(us) & (!self.att_all[ti] | (weak & self.att2[ui]));
            let rook_lines = rook_attacks(their_ksq, self.occ);
            let bishop_lines = bishop_attacks(their_ksq, self.occ);
            if knight_attacks(their_ksq) & self.att_by[ui][PieceType::Knight.index()] & safe != 0 {
                units += SAFE_CHECK_KNIGHT;
            }
            if bishop_lines & self.att_by[ui][PieceType::Bishop.index()] & safe != 0 {
                units += SAFE_CHECK_BISHOP;
            }
            if rook_lines & self.att_by[ui][PieceType::Rook.index()] & safe != 0 {
                units += SAFE_CHECK_ROOK;
            }
            if (rook_lines | bishop_lines) & self.att_by[ui][PieceType::Queen.index()] & safe != 0 {
                units += SAFE_CHECK_QUEEN;
            }
        }
        // An attack without the queen rarely decides the game.
        if self.pos.pieces(us, PieceType::Queen) == 0 {
            units = units * 3 / 5;
        }
        let bonus = (units * units * 2 / 5).min(KING_ATTACK_CAP);
        tally.add(Group::KingAttack, ui, s(bonus, bonus / 8));
    }

    fn passed_pawns(&mut self, us: Color, tally: &mut Tally) {
        let them = us.flip();
        let (ui, ti) = (us.index(), them.index());
        let level = self.k.passed;
        let mut score = Score::ZERO;
        for sq in bits(self.passed[ui]) {
            let r = rel_rank(us, sq) as usize;
            let mut mg = PASSED_MG[r];
            let mut eg = PASSED_EG[r];
            if level == 1 {
                mg = mg * 3 / 5;
                eg = eg * 3 / 5;
            } else {
                let stop = square_up(us, sq);
                let stop_bb = bit(stop);
                if self.pos.color_bb(them) & stop_bb != 0 {
                    // Blockaded by an enemy piece.
                    mg -= mg / 4;
                    eg -= eg / 3;
                } else if self.occ & stop_bb == 0 && self.att_all[ti] & stop_bb == 0 {
                    // Free to take the next step.
                    eg += eg / 6;
                }
                if level >= 3 {
                    let w = PASSED_KING_WEIGHT[r];
                    let their_king = distance(self.ksq[ti], stop).min(5);
                    let our_king = distance(self.ksq[ui], stop).min(5);
                    eg += (their_king * 5 - our_king * 2) * w;
                    if pawn_attacks(them, sq) & self.pawns[ui] != 0 {
                        mg += PASSED_PROTECTED.mg;
                        eg += PASSED_PROTECTED.eg;
                    }
                    let path = FORWARD_FILE[ui][sq as usize];
                    if r >= 4 && path & self.occ == 0 && path & self.att_all[ti] == 0 {
                        eg += PASSED_EG[r] / 4;
                    }
                }
            }
            score += s(mg, eg);
        }
        if level >= 3 {
            for sq in bits(self.candidates[ui]) {
                let r = rel_rank(us, sq) as usize;
                score += s(CANDIDATE_MG[r], CANDIDATE_EG[r]);
            }
        }
        tally.add(Group::PassedPawns, ui, score);
    }

    fn threats(&mut self, us: Color, tally: &mut Tally) {
        let them = us.flip();
        let (ui, ti) = (us.index(), them.index());
        let pos = self.pos;
        let their_all = pos.color_bb(them);
        let their_king = bit(self.ksq[ti]);
        let their_pieces = their_all & !self.pawns[ti] & !their_king;
        let level = self.k.threats;
        let mut score = Score::ZERO;

        // Pawns attacking pieces. At the precise level only pawns that are
        // not themselves hanging count.
        let attacking_pawns = if level >= 2 {
            self.pawns[ui] & (self.att_all[ui] | !self.att_all[ti])
        } else {
            self.pawns[ui]
        };
        let pawn_targets = pawn_attacks_bb(us, attacking_pawns) & their_pieces;
        score += THREAT_BY_PAWN * popcount(pawn_targets);

        // Attacked and not defended at all.
        let hanging = their_all & !their_king & self.att_all[ui] & !self.att_all[ti];
        score += HANGING_PIECE * popcount(hanging & their_pieces);
        score += HANGING_PAWN * popcount(hanging & self.pawns[ti]);

        if level >= 2 {
            let minor_att = self.att_by[ui][PieceType::Knight.index()]
                | self.att_by[ui][PieceType::Bishop.index()];
            let their_rooks = pos.pieces(them, PieceType::Rook);
            let their_queens = pos.pieces(them, PieceType::Queen);
            score += MINOR_ON_ROOK * popcount(minor_att & their_rooks);
            score += MINOR_ON_QUEEN * popcount(minor_att & their_queens);
            score +=
                ROOK_ON_QUEEN * popcount(self.att_by[ui][PieceType::Rook.index()] & their_queens);

            // Safe pawn pushes (one or two steps) that would attack a piece.
            let empty = !self.occ;
            let mut pushes = shift_up(us, self.pawns[ui]) & empty;
            pushes |= shift_up(us, pushes & rel_rank_bb(us, 2)) & empty;
            pushes &= !self.pawn_att[ti] & (self.att_all[ui] | !self.att_all[ti]);
            let push_targets = pawn_attacks_bb(us, pushes) & their_pieces & !pawn_targets;
            score += PAWN_PUSH_THREAT * popcount(push_targets);
        }
        tally.add(Group::Threats, ui, score);
    }

    fn space(&mut self, us: Color, tally: &mut Tally) {
        // Space only matters while the board is full.
        if self.phase < 12 {
            return;
        }
        let (ui, ti) = (us.index(), 1 - us.index());
        let mask = CENTER_FILES & (rel_rank_bb(us, 1) | rel_rank_bb(us, 2) | rel_rank_bb(us, 3));
        let safe = mask & !self.pawns[ui] & !self.pawn_att[ti];
        let mut behind = self.pawns[ui];
        behind |= shift_down(us, behind);
        behind |= shift_down(us, behind);
        let bonus = popcount(safe) + popcount(behind & safe);
        let weight = popcount(self.pos.color_bb(us)) - 1;
        tally.add(Group::Space, ui, s(bonus * weight * weight / SPACE_DIVISOR, 0));
    }
}

/// Mobility value of one piece of type `pt` that reaches `n` squares, as
/// `Terms::pieces` counts it at knowledge `k` (zero for a piece type `k`
/// does not count). For evaluation extras that recount the mobility of a
/// piece (`heavy`); the piece loop itself does not call it.
pub(crate) fn mobility_value(k: &Knowledge, pt: PieceType, n: i32) -> Score {
    let precise = k.mobility >= 3;
    let n = n.max(0);
    match pt {
        PieceType::Knight if k.mobility >= 1 => {
            if precise {
                KNIGHT_MOB[n.min(8) as usize]
            } else {
                s(4, 4) * (n - 4)
            }
        }
        PieceType::Bishop if k.mobility >= 1 => {
            if precise {
                BISHOP_MOB[n.min(13) as usize]
            } else {
                s(5, 5) * (n - 6)
            }
        }
        PieceType::Rook if k.mobility >= 2 => {
            if precise {
                ROOK_MOB[n.min(14) as usize]
            } else {
                s(2, 4) * (n - 7)
            }
        }
        PieceType::Queen if k.mobility >= 2 => {
            if precise {
                QUEEN_MOB[n.min(27) as usize]
            } else {
                s(1, 2) * (n - 13)
            }
        }
        _ => Score::ZERO,
    }
}

/// The shelter value `Terms::shelter_at` gives at the full shelter level
/// (pawn storms included) for a king of colour `us` standing on `ksq`,
/// computed from the position alone. For the plan features of the planner
/// family (`plan`); the evaluation itself does not call it.
pub(crate) fn shelter_value(pos: &Position, us: Color, ksq: Square) -> i32 {
    let ui = us.index();
    let them = us.flip();
    let king_file = file_of(ksq) as usize;
    let centre = king_file.clamp(1, 6);
    let zone = FORWARD_RANKS[ui][ksq as usize] | RANKS[rank_of(ksq) as usize];
    let ours = pos.pieces(us, PieceType::Pawn) & zone;
    let theirs = pos.pieces(them, PieceType::Pawn) & zone;
    let mut v = 0;
    #[allow(clippy::needless_range_loop)]
    for f in centre - 1..=centre + 1 {
        let own_file = ours & FILES[f];
        let r_own = if own_file != 0 { rel_rank(us, rearmost(us, own_file)) as usize } else { 0 };
        v += SHELTER[r_own];
        if r_own == 0 && f == king_file {
            v += KING_FILE_OPEN;
        }
        let their_file = theirs & FILES[f];
        if their_file != 0 {
            let r_their = rel_rank(us, rearmost(us, their_file)) as usize;
            let penalty = STORM[r_their];
            v -= if r_own != 0 && r_their == r_own + 1 { penalty / 3 } else { penalty };
        }
    }
    if king_file == 3 || king_file == 4 {
        v = if v > 0 { v / 2 } else { v } - CENTRE_KING_COST;
    }
    v
}
