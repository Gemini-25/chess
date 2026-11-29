//! The heavy evaluation of the knowledge family (docs/m3-families.md 6.2).
//!
//! A knowledge player evaluates with the regular twelve groups at a
//! knowledge step four above the one of its positional sense
//! (`EvalParams::knowledge_player`: `min(20, ladder_step(positional) + 4)`) and
//! adds up to twelve further terms. Every term is added to one of the
//! regular groups, so the personality factors and the training weights act
//! on it like on the other terms of that group, and profiles keep their
//! group names. Positional sense decides which terms are on
//! (`HeavyKnowledge::for_level`); the set only grows with the level
//! (seven terms at 10, all twelve at 20).
//!
//! | term                | group                  | value (mg, eg)                                   | from |
//! |---------------------|------------------------|--------------------------------------------------|-----:|
//! | `pawn_islands`      | pawn structure         | (-8, -12) per pawn island after the first        |    1 |
//! | `king_tropism`      | king attack            | (7 - distance to the enemy king) x (N 2, B 1, R 1, Q 3), middlegame | 1 |
//! | `rook_coordination` | rooks                  | (8, 4) per pair of connected rooks; (10, 6) per open file with a rook+rook or rook+queen battery | 4 |
//! | `loose_pieces`      | threats                | (-6, -4) per own minor, rook or queen no own unit defends (at most 4) | 6 |
//! | `king_defenders`    | king safety            | (6, 0) per own knight or bishop within distance 2 of the own king (at most 3) | 8 |
//! | `holes`             | pawn structure, minors | (-5, -2) per square of the own 3rd/4th rank, files c-f, no own pawn can ever defend; (-14, -8) to the minors when an enemy knight or bishop stands on it | 10 |
//! | `central_control`   | space                  | (3, 0) per piece attack map (N, B, R, Q) on d4/e4/d5/e5, (4, 0) for the pawn map | 10 |
//! | `bishop_diagonals`  | minors                 | (8, 4) per bishop that sees two centre squares; bishop pair: (16 - pawns on the board) x (1, 1) | 12 |
//! | `pins`              | threats                | own unit pinned to the own king: minor (-18, -12), rook (-25, -18), queen (-40, -30); minor pinned to the own queen (-10, -6) | 14 |
//! | `pinned_mobility`   | mobility               | the mobility of a piece pinned to its king recounted on the pin line | 16 |
//! | `see_threats`       | threats                | the best exchange gain g (at most 900) of an enemy capture: (-g/2, -g/2) when the enemy is to move, (-g/8, -g/8) otherwise | 18 |
//! | `safe_pawn_pushes`  | space                  | (2, 3) per pawn push to an empty square no enemy pawn attacks | 20 |
//!
//! `HeavyKnowledge` is an `EvalExtra`: `evaluate_with(pos, params, &heavy)`
//! adds the terms to the tally right after the regular terms (before the
//! group weights), reading the attack maps `Terms` has built. When the
//! knowledge of `params` does not build those maps (never for a knowledge
//! player, whose step is at least 10) the terms build their own.
//!
//! Every term is written once for a colour `us` with the relative helpers
//! of `masks`, so a colour-flipped position (with the side to move flipped
//! as well) gives the same value. `see_threats` depends on the side to move
//! and is symmetric in the same way.

use crate::attacks::{between, bishop_attacks, king_attacks, knight_attacks, rook_attacks};
use crate::bitboard::{bit, bits, lsb, Bitboard, DARK_SQUARES, LIGHT_SQUARES};
use crate::position::Position;
use crate::types::{file_of, Color, PieceType, Square};

use super::masks::{
    distance, pawn_attacks_bb, popcount, rel_rank_bb, shift_down, shift_up, ATTACK_SPAN,
    CENTER_FILES, FILES,
};
use super::params::{EvalParams, Group, Knowledge};
use super::score::{s, Score};
use super::see::SEE_VALUE;
use super::terms::{compute_with, mobility_value, Tally, Terms, COLORS};
use super::EvalExtra;

/// Number of heavy terms.
pub const HEAVY_TERMS: usize = 12;

/// The regular knowledge of a knowledge player is this many ladder steps
/// above the one of its positional sense (at most step 20).
pub const KN_LADDER_SHIFT: u8 = 4;

const ISLAND: Score = s(-8, -12);
/// Tropism weight by piece type (pawn, knight, bishop, rook, queen, king).
const TROPISM_WEIGHT: [i32; 6] = [0, 2, 1, 1, 3, 0];
const CONNECTED_ROOKS: Score = s(8, 4);
const FILE_BATTERY: Score = s(10, 6);
const LOOSE_PIECE: Score = s(-6, -4);
const LOOSE_MAX: i32 = 4;
const KING_DEFENDER: Score = s(6, 0);
const KING_DEFENDER_MAX: i32 = 3;
const KING_DEFENDER_DISTANCE: i32 = 2;
const HOLE: Score = s(-5, -2);
const HOLE_OCCUPIED: Score = s(-14, -8);
const CENTRE_BY_PIECE: i32 = 3;
const CENTRE_BY_PAWN: i32 = 4;
const BISHOP_CENTRE: Score = s(8, 4);
const BISHOP_CENTRE_SQUARES: i32 = 2;
const PAIR_PER_MISSING_PAWN: Score = s(1, 1);
/// Penalty of a unit pinned to its own king, by piece type.
const PIN_TO_KING: [Score; 6] = [
    Score::ZERO,
    s(-18, -12),
    s(-18, -12),
    s(-25, -18),
    s(-40, -30),
    Score::ZERO,
];
const PIN_TO_QUEEN: Score = s(-10, -6);
const SEE_THREAT_CAP: i32 = 900;
/// `g / this` when the opponent is to move (and can capture now) ...
const SEE_THREAT_WAITING_DIVISOR: i32 = 2;
/// ... and when the threatened side is to move.
const SEE_THREAT_TO_MOVE_DIVISOR: i32 = 8;
const SAFE_PUSH: Score = s(2, 3);

/// d4, e4, d5, e5.
const CENTRE: Bitboard = (1 << 27) | (1 << 28) | (1 << 35) | (1 << 36);

/// One heavy term.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HeavyTerm {
    PawnIslands = 0,
    KingTropism = 1,
    RookCoordination = 2,
    LoosePieces = 3,
    KingDefenders = 4,
    Holes = 5,
    CentralControl = 6,
    BishopDiagonals = 7,
    Pins = 8,
    PinnedMobility = 9,
    SeeThreats = 10,
    SafePawnPushes = 11,
}

impl HeavyTerm {
    pub const ALL: [HeavyTerm; HEAVY_TERMS] = [
        HeavyTerm::PawnIslands,
        HeavyTerm::KingTropism,
        HeavyTerm::RookCoordination,
        HeavyTerm::LoosePieces,
        HeavyTerm::KingDefenders,
        HeavyTerm::Holes,
        HeavyTerm::CentralControl,
        HeavyTerm::BishopDiagonals,
        HeavyTerm::Pins,
        HeavyTerm::PinnedMobility,
        HeavyTerm::SeeThreats,
        HeavyTerm::SafePawnPushes,
    ];

    #[inline(always)]
    pub const fn index(self) -> usize {
        self as usize
    }

    #[inline(always)]
    const fn bit(self) -> u16 {
        1 << self as u16
    }

    /// Name in the evaluation trace.
    pub const fn name(self) -> &'static str {
        match self {
            HeavyTerm::PawnIslands => "pawn_islands",
            HeavyTerm::KingTropism => "king_tropism",
            HeavyTerm::RookCoordination => "rook_coordination",
            HeavyTerm::LoosePieces => "loose_pieces",
            HeavyTerm::KingDefenders => "king_defenders",
            HeavyTerm::Holes => "holes",
            HeavyTerm::CentralControl => "central_control",
            HeavyTerm::BishopDiagonals => "bishop_diagonals",
            HeavyTerm::Pins => "pins",
            HeavyTerm::PinnedMobility => "pinned_mobility",
            HeavyTerm::SeeThreats => "see_threats",
            HeavyTerm::SafePawnPushes => "safe_pawn_pushes",
        }
    }

    /// The group the term is added to (`holes` adds the enemy minors on
    /// its squares to `Group::Minors` as well).
    pub const fn group(self) -> Group {
        match self {
            HeavyTerm::PawnIslands | HeavyTerm::Holes => Group::PawnStructure,
            HeavyTerm::KingTropism => Group::KingAttack,
            HeavyTerm::RookCoordination => Group::Rooks,
            HeavyTerm::LoosePieces | HeavyTerm::Pins | HeavyTerm::SeeThreats => Group::Threats,
            HeavyTerm::KingDefenders => Group::KingSafety,
            HeavyTerm::CentralControl | HeavyTerm::SafePawnPushes => Group::Space,
            HeavyTerm::BishopDiagonals => Group::Minors,
            HeavyTerm::PinnedMobility => Group::Mobility,
        }
    }

    /// The positional sense from which the term is on.
    pub const fn min_positional(self) -> u8 {
        match self {
            HeavyTerm::PawnIslands | HeavyTerm::KingTropism => 1,
            HeavyTerm::RookCoordination => 4,
            HeavyTerm::LoosePieces => 6,
            HeavyTerm::KingDefenders => 8,
            HeavyTerm::Holes | HeavyTerm::CentralControl => 10,
            HeavyTerm::BishopDiagonals => 12,
            HeavyTerm::Pins => 14,
            HeavyTerm::PinnedMobility => 16,
            HeavyTerm::SeeThreats => 18,
            HeavyTerm::SafePawnPushes => 20,
        }
    }
}

/// Which heavy terms are switched on.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct HeavyKnowledge {
    mask: u16,
}

impl HeavyKnowledge {
    /// No heavy term: `evaluate_with(pos, p, &HeavyKnowledge::NONE)` is
    /// `evaluate(pos, p)`.
    pub const NONE: HeavyKnowledge = HeavyKnowledge { mask: 0 };
    /// Every heavy term.
    pub const ALL: HeavyKnowledge = HeavyKnowledge { mask: (1 << HEAVY_TERMS) - 1 };

    /// The terms of positional sense `positional` (clamped to 1..=20).
    pub fn for_level(positional: u8) -> HeavyKnowledge {
        let level = positional.clamp(1, 20);
        let mut mask = 0;
        for t in HeavyTerm::ALL {
            if t.min_positional() <= level {
                mask |= t.bit();
            }
        }
        HeavyKnowledge { mask }
    }

    /// A hand-made set (bit `i` = term `i`), for measuring single terms.
    pub const fn from_mask(mask: u16) -> HeavyKnowledge {
        HeavyKnowledge { mask: mask & HeavyKnowledge::ALL.mask }
    }

    pub const fn mask(self) -> u16 {
        self.mask
    }

    #[inline(always)]
    pub const fn has(self, t: HeavyTerm) -> bool {
        self.mask & t.bit() != 0
    }

    pub const fn count(self) -> u32 {
        self.mask.count_ones()
    }

    pub const fn is_empty(self) -> bool {
        self.mask == 0
    }

    /// The terms that are on, in table order.
    pub fn terms(self) -> impl Iterator<Item = HeavyTerm> {
        HeavyTerm::ALL.into_iter().filter(move |t| self.has(*t))
    }
}

/// Raw value of every heavy term for White and Black.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HeavyTally {
    /// `term[t][colour]`, added to `t.group()`.
    pub term: [[Score; 2]; HEAVY_TERMS],
    /// The part of `holes` added to `Group::Minors` (enemy minor pieces on
    /// the holes).
    pub hole_minors: [Score; 2],
}

impl HeavyTally {
    pub const ZERO: HeavyTally =
        HeavyTally { term: [[Score::ZERO; 2]; HEAVY_TERMS], hole_minors: [Score::ZERO; 2] };

    /// Everything term `t` contributes for colour `c` (both groups of
    /// `holes`).
    pub fn total(&self, t: HeavyTerm, c: Color) -> Score {
        let v = self.term[t.index()][c.index()];
        if t == HeavyTerm::Holes {
            v + self.hole_minors[c.index()]
        } else {
            v
        }
    }

    #[inline]
    fn add_to(&self, tally: &mut Tally) {
        for t in HeavyTerm::ALL {
            let g = t.group().index();
            for c in 0..2 {
                tally.group[g][c] += self.term[t.index()][c];
            }
        }
        let minors = Group::Minors.index();
        for c in 0..2 {
            tally.group[minors][c] += self.hole_minors[c];
        }
    }
}

impl EvalExtra for HeavyKnowledge {
    #[inline]
    fn add_terms(&self, pos: &Position, terms: &Terms<'_>, tally: &mut Tally) {
        if self.is_empty() {
            return;
        }
        compute(pos, terms, *self).add_to(tally);
    }
}

/// The heavy terms of `pos` for the parameters `params` (for the trace).
pub fn heavy_tally(pos: &Position, params: &EvalParams, heavy: HeavyKnowledge) -> HeavyTally {
    let mut tally = Tally::ZERO;
    let mut out = HeavyTally::ZERO;
    compute_with(pos, params, &mut tally, |t, _| out = compute(pos, t, heavy));
    out
}

/// `trace heavy ...` lines: one per term that is on, raw values per colour.
pub fn trace_lines(pos: &Position, params: &EvalParams, heavy: HeavyKnowledge) -> Vec<String> {
    let h = heavy_tally(pos, params, heavy);
    let pair = |v: Score| format!("{}/{}", v.mg, v.eg);
    heavy
        .terms()
        .map(|t| {
            format!(
                "heavy {} white {} black {}",
                t.name(),
                pair(h.total(t, Color::White)),
                pair(h.total(t, Color::Black))
            )
        })
        .collect()
}

/// The attack maps the terms read.
struct Maps {
    att_by: [[Bitboard; 6]; 2],
    att_all: [Bitboard; 2],
    pawn_att: [Bitboard; 2],
}

impl Maps {
    /// The maps of `t`, or (when its knowledge did not build them) maps
    /// built here with plain occupancy.
    fn of(pos: &Position, t: &Terms<'_>) -> Maps {
        let k = t.k;
        if k.needs_attacks() || k.space || k.rooks > 0 || k.minors > 0 {
            return Maps { att_by: t.att_by, att_all: t.att_all, pawn_att: t.pawn_att };
        }
        let occ = t.occ;
        let mut m = Maps { att_by: [[0; 6]; 2], att_all: [0; 2], pawn_att: [0; 2] };
        for us in COLORS {
            let ui = us.index();
            let pawn = pawn_attacks_bb(us, t.pawns[ui]);
            m.pawn_att[ui] = pawn;
            m.att_by[ui][PieceType::Pawn.index()] = pawn;
            m.att_by[ui][PieceType::King.index()] = king_attacks(t.ksq[ui]);
            for sq in bits(pos.pieces(us, PieceType::Knight)) {
                m.att_by[ui][PieceType::Knight.index()] |= knight_attacks(sq);
            }
            for sq in bits(pos.pieces(us, PieceType::Bishop)) {
                m.att_by[ui][PieceType::Bishop.index()] |= bishop_attacks(sq, occ);
            }
            for sq in bits(pos.pieces(us, PieceType::Rook)) {
                m.att_by[ui][PieceType::Rook.index()] |= rook_attacks(sq, occ);
            }
            for sq in bits(pos.pieces(us, PieceType::Queen)) {
                m.att_by[ui][PieceType::Queen.index()] |= bishop_attacks(sq, occ) | rook_attacks(sq, occ);
            }
            m.att_all[ui] = m.att_by[ui].iter().fold(0, |a, &b| a | b);
        }
        m
    }
}

/// Units of one colour pinned to their king: (square, pin line), where the
/// pin line is every square between the king and the pinner plus the
/// pinner's square.
struct Pins {
    list: [(Square, Bitboard); 8],
    len: usize,
}

impl Pins {
    fn to_king(pos: &Position, us: Color, occ: Bitboard) -> Pins {
        let them = us.flip();
        let ksq = pos.king_square(us);
        let queens = pos.pieces(them, PieceType::Queen);
        let straight = pos.pieces(them, PieceType::Rook) | queens;
        let diagonal = pos.pieces(them, PieceType::Bishop) | queens;
        let snipers = (rook_attacks(ksq, 0) & straight) | (bishop_attacks(ksq, 0) & diagonal);
        let mut pins = Pins { list: [(0, 0); 8], len: 0 };
        for sn in bits(snipers) {
            let path = between(ksq, sn);
            let blockers = path & occ;
            if blockers != 0 && blockers & (blockers - 1) == 0 && blockers & pos.color_bb(us) != 0 && pins.len < 8 {
                pins.list[pins.len] = (lsb(blockers) & 63, path | bit(sn));
                pins.len += 1;
            }
        }
        pins
    }

    fn iter(&self) -> impl Iterator<Item = &(Square, Bitboard)> {
        self.list[..self.len].iter()
    }
}

/// Material gain (centipawns, for the capturing side) of the capture of the
/// unit on `to` by the piece on `from`, both sides then recapturing with
/// their least valuable piece and stopping when that is better for them:
/// the exchange evaluation of `see` for a capture of either colour (no en
/// passant, no promotion, pins ignored).
fn capture_gain(pos: &Position, from: Square, to: Square) -> i32 {
    let (Some((side, mover)), Some(victim)) = (pos.piece_on(from), pos.piece_type_on(to)) else {
        return 0;
    };
    let mut occ = pos.occupied() ^ bit(from);
    let mut gain = [0i32; 34];
    let mut depth = 0usize;
    gain[0] = SEE_VALUE[victim.index()];
    let mut on_square = SEE_VALUE[mover.index()];
    let diagonal = pos.type_bb(PieceType::Bishop) | pos.type_bb(PieceType::Queen);
    let straight = pos.type_bb(PieceType::Rook) | pos.type_bb(PieceType::Queen);
    let mut attackers = pos.attackers_to(to, occ) & occ & !bit(to);
    let mut turn = side.flip();
    loop {
        let mine = attackers & pos.color_bb(turn);
        if mine == 0 {
            break;
        }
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
        if pt == PieceType::King && attackers & pos.color_bb(turn.flip()) != 0 {
            break;
        }
        depth += 1;
        gain[depth] = on_square - gain[depth - 1];
        on_square = SEE_VALUE[pt.index()];
        occ ^= bit(sq);
        attackers |= (bishop_attacks(to, occ) & diagonal) | (rook_attacks(to, occ) & straight);
        attackers &= occ & !bit(to);
        turn = turn.flip();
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

/// The mobility area and the slider occupancies `Terms::pieces` uses for
/// colour `us` (so that `pinned_mobility` recounts exactly what the
/// mobility group counted).
fn mobility_setup(pos: &Position, t: &Terms<'_>, us: Color) -> (Bitboard, Bitboard, Bitboard) {
    let (ui, ti) = (us.index(), us.flip().index());
    let occ = t.occ;
    if t.k.mobility >= 3 {
        let low_or_blocked = t.pawns[ui] & (shift_down(us, occ) | rel_rank_bb(us, 1) | rel_rank_bb(us, 2));
        let area = !(low_or_blocked | bit(t.ksq[ui]) | t.pawn_att[ti]);
        let queens = pos.pieces(us, PieceType::Queen);
        let rooks = pos.pieces(us, PieceType::Rook);
        (area, occ ^ queens, occ ^ queens ^ rooks)
    } else {
        (!pos.color_bb(us), occ, occ)
    }
}

/// Computes every term that is on.
fn compute(pos: &Position, t: &Terms<'_>, heavy: HeavyKnowledge) -> HeavyTally {
    let maps = Maps::of(pos, t);
    let occ = t.occ;
    let all_pawns = t.pawns[0] | t.pawns[1];
    let mut h = HeavyTally::ZERO;
    let mut add = |term: HeavyTerm, ui: usize, v: Score| h.term[term.index()][ui] += v;
    let mut hole_minors = [Score::ZERO; 2];

    for us in COLORS {
        let them = us.flip();
        let (ui, ti) = (us.index(), them.index());
        let own = pos.color_bb(us);
        let knights = pos.pieces(us, PieceType::Knight);
        let bishops = pos.pieces(us, PieceType::Bishop);
        let rooks = pos.pieces(us, PieceType::Rook);
        let queens = pos.pieces(us, PieceType::Queen);
        let minors = knights | bishops;
        let our_pawns = t.pawns[ui];

        if heavy.has(HeavyTerm::PawnIslands) {
            let mut files = 0u32;
            for (f, &mask) in FILES.iter().enumerate() {
                if our_pawns & mask != 0 {
                    files |= 1 << f;
                }
            }
            let islands = (files & !(files << 1)).count_ones() as i32;
            if islands > 1 {
                add(HeavyTerm::PawnIslands, ui, ISLAND * (islands - 1));
            }
        }

        if heavy.has(HeavyTerm::KingTropism) {
            let their_king = t.ksq[ti];
            let mut v = 0;
            for pt in [PieceType::Knight, PieceType::Bishop, PieceType::Rook, PieceType::Queen] {
                for sq in bits(pos.pieces(us, pt)) {
                    v += (7 - distance(sq, their_king)) * TROPISM_WEIGHT[pt.index()];
                }
            }
            add(HeavyTerm::KingTropism, ui, s(v, 0));
        }

        if heavy.has(HeavyTerm::RookCoordination) && rooks != 0 {
            let mut seen = 0;
            let mut battery_files = 0u32;
            for sq in bits(rooks) {
                let att = rook_attacks(sq, occ);
                seen += popcount(att & rooks);
                let file = FILES[file_of(sq) as usize];
                if file & all_pawns == 0 && att & file & (rooks | queens) != 0 {
                    battery_files |= 1 << file_of(sq);
                }
            }
            // Every connected pair sees each other: counted twice.
            add(HeavyTerm::RookCoordination, ui, CONNECTED_ROOKS * (seen / 2));
            add(HeavyTerm::RookCoordination, ui, FILE_BATTERY * battery_files.count_ones() as i32);
        }

        if heavy.has(HeavyTerm::LoosePieces) {
            let loose = popcount((minors | rooks | queens) & !maps.att_all[ui]).min(LOOSE_MAX);
            add(HeavyTerm::LoosePieces, ui, LOOSE_PIECE * loose);
        }

        if heavy.has(HeavyTerm::KingDefenders) {
            let ksq = t.ksq[ui];
            let near = bits(minors).filter(|&sq| distance(sq, ksq) <= KING_DEFENDER_DISTANCE).count() as i32;
            add(HeavyTerm::KingDefenders, ui, KING_DEFENDER * near.min(KING_DEFENDER_MAX));
        }

        if heavy.has(HeavyTerm::Holes) {
            let camp = (rel_rank_bb(us, 2) | rel_rank_bb(us, 3)) & CENTER_FILES;
            let their_minors = pos.pieces(them, PieceType::Knight) | pos.pieces(them, PieceType::Bishop);
            let mut holes = 0;
            let mut occupied = 0;
            for sq in bits(camp) {
                // Our pawns that could still advance to defend the square.
                if ATTACK_SPAN[ti][sq as usize] & our_pawns == 0 {
                    holes += 1;
                    if their_minors & bit(sq) != 0 {
                        occupied += 1;
                    }
                }
            }
            add(HeavyTerm::Holes, ui, HOLE * holes);
            hole_minors[ui] += HOLE_OCCUPIED * occupied;
        }

        if heavy.has(HeavyTerm::CentralControl) {
            let mut v = CENTRE_BY_PAWN * popcount(maps.pawn_att[ui] & CENTRE);
            for pt in [PieceType::Knight, PieceType::Bishop, PieceType::Rook, PieceType::Queen] {
                v += CENTRE_BY_PIECE * popcount(maps.att_by[ui][pt.index()] & CENTRE);
            }
            add(HeavyTerm::CentralControl, ui, s(v, 0));
        }

        if heavy.has(HeavyTerm::BishopDiagonals) && bishops != 0 {
            for sq in bits(bishops) {
                if popcount(bishop_attacks(sq, occ) & CENTRE) >= BISHOP_CENTRE_SQUARES {
                    add(HeavyTerm::BishopDiagonals, ui, BISHOP_CENTRE);
                }
            }
            if bishops & LIGHT_SQUARES != 0 && bishops & DARK_SQUARES != 0 {
                add(HeavyTerm::BishopDiagonals, ui, PAIR_PER_MISSING_PAWN * (16 - popcount(all_pawns)).max(0));
            }
        }

        let want_pins = heavy.has(HeavyTerm::Pins) || heavy.has(HeavyTerm::PinnedMobility);
        if want_pins {
            let pins = Pins::to_king(pos, us, occ);
            if heavy.has(HeavyTerm::Pins) {
                for &(sq, _) in pins.iter() {
                    if let Some(pt) = pos.piece_type_on(sq) {
                        add(HeavyTerm::Pins, ui, PIN_TO_KING[pt.index()]);
                    }
                }
                // Minor pieces pinned to the own queen by a cheaper slider.
                for q in bits(queens) {
                    let snipers = (rook_attacks(q, 0) & pos.pieces(them, PieceType::Rook))
                        | (bishop_attacks(q, 0) & pos.pieces(them, PieceType::Bishop));
                    for sn in bits(snipers) {
                        let blockers = between(q, sn) & occ;
                        if blockers != 0 && blockers & (blockers - 1) == 0 && blockers & minors != 0 {
                            add(HeavyTerm::Pins, ui, PIN_TO_QUEEN);
                        }
                    }
                }
            }
            if heavy.has(HeavyTerm::PinnedMobility) && pins.len > 0 {
                let (area, occ_b, occ_r) = mobility_setup(pos, t, us);
                for &(sq, line) in pins.iter() {
                    let Some(pt) = pos.piece_type_on(sq) else {
                        continue;
                    };
                    let att = match pt {
                        PieceType::Knight => knight_attacks(sq),
                        PieceType::Bishop => bishop_attacks(sq, occ_b),
                        PieceType::Rook => rook_attacks(sq, occ_r),
                        PieceType::Queen => bishop_attacks(sq, occ) | rook_attacks(sq, occ),
                        _ => continue,
                    };
                    let full = popcount(att & area);
                    // A pinned knight cannot move at all; a slider only
                    // along the pin line.
                    let on_line = if pt == PieceType::Knight { 0 } else { popcount(att & line & area) };
                    let k: &Knowledge = &t.k;
                    add(HeavyTerm::PinnedMobility, ui, mobility_value(k, pt, on_line) - mobility_value(k, pt, full));
                }
            }
        }

        if heavy.has(HeavyTerm::SeeThreats) {
            let targets = own & !bit(t.ksq[ui]) & maps.att_all[ti];
            let enemy = pos.color_bb(them);
            let mut best = 0;
            for sq in bits(targets) {
                let attackers = pos.attackers_to(sq, occ) & enemy;
                if attackers == 0 {
                    continue;
                }
                // The least valuable attacker takes first.
                for pt in PieceType::ALL {
                    let bb = attackers & pos.type_bb(pt);
                    if bb != 0 {
                        best = best.max(capture_gain(pos, lsb(bb) & 63, sq));
                        break;
                    }
                }
            }
            let g = best.min(SEE_THREAT_CAP);
            let divisor =
                if pos.side_to_move() == us { SEE_THREAT_TO_MOVE_DIVISOR } else { SEE_THREAT_WAITING_DIVISOR };
            add(HeavyTerm::SeeThreats, ui, s(-g / divisor, -g / divisor));
        }

        if heavy.has(HeavyTerm::SafePawnPushes) {
            let pushes = shift_up(us, our_pawns) & !occ & !maps.pawn_att[ti];
            add(HeavyTerm::SafePawnPushes, ui, SAFE_PUSH * popcount(pushes));
        }
    }
    h.hole_minors = hole_minors;
    h
}

#[cfg(test)]
mod tests;
