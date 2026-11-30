//! Endgame knowledge: twenty concrete rules that can be switched on one by
//! one. The ability "endgame knowledge" (1..=20) switches on a prefix of the
//! list: level `e` knows the first `round((e - 1) * 20 / 19)` rules, so
//! level 1 knows none and level 20 all of them. The list is ordered from
//! the most generally useful rule to the most special one.
//!
//! Below level 10 the ability also decides how much of the endgame half of
//! the tapered evaluation the player uses at all (`endgame_grasp`).
//!
//! Three kinds of rules exist:
//! * exact results (`Kpk`) replace the evaluation;
//! * bonuses are added to the evaluation (centipawns, White's view);
//! * scale factors pull the evaluation toward a draw (`n / 64`), looked at
//!   from the side that is ahead after the bonuses.
//!
//! The rules look at the position only (never at the evaluation
//! parameters), use integers only and are colour symmetric.

use crate::attacks::{between, bishop_attacks, king_attacks, knight_attacks, pawn_attacks, rook_attacks};
use crate::bitboard::{bit, bits, lsb, Bitboard, DARK_SQUARES, LIGHT_SQUARES};
use crate::position::Position;
use crate::types::{file_of, flag, Color, Move, PieceType, Square};

use super::kpk::kpk_wins;
use super::masks::{
    distance, frontmost, manhattan, pawn_attacks_bb, popcount, rel_rank, rel_rank_bb, rel_sq,
    square_up, ADJACENT_FILES, FILES, FORWARD_FILE, KING_WING, QUEEN_WING,
};
use super::terms::{Facts, COLORS, MAX_PHASE};

/// The endgame rules in the order in which the ability switches them on.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Rule {
    /// 1. The king belongs near the pawns (passed pawns count triple) once
    ///    the heavy pieces are gone.
    KingActivity = 0,
    /// 2. Ahead in material: trade pieces, keep pawns. Behind: the reverse.
    TradeDown = 1,
    /// 3. Without pawns a small material edge cannot win (lone minor piece,
    ///    two knights, rook against minor piece, ...).
    NoMatingMaterial = 2,
    /// 4. Mating a bare king with queen, rook or more: drive the king to
    ///    the edge, bring the own king close, take squares away from it
    ///    and do not stalemate it.
    MateBareKing = 3,
    /// 5. Rule of the square: a passed pawn the enemy king cannot catch.
    UnstoppablePasser = 4,
    /// 6. King and pawn against king: the exact result.
    Kpk = 5,
    /// 7. Rooks belong behind passed pawns, the own ones and the enemy's.
    RookBehindPasser = 6,
    /// 8. Opposite-coloured bishops are drawish.
    OppositeBishops = 7,
    /// 9. The evaluation fades as the fifty-move counter grows.
    FiftyMoveScaling = 8,
    /// 10. With a single pawn left and at most a minor piece more, the
    ///     defender can often give a piece for the pawn.
    FewPawns = 9,
    /// 11. Bishop and rook pawn with the wrong promotion corner.
    WrongRookPawn = 10,
    /// 12. An outside passed pawn decides pawn and minor-piece endings.
    OutsidePasser = 11,
    /// 13. Rook endings: the enemy king is cut off from the passed pawn.
    CutOffKing = 12,
    /// 14. Two connected passed pawns on the sixth rank beat a rook.
    ConnectedPassersSixth = 13,
    /// 15. Rook and pawn against rook with the defending king in front of
    ///     the pawn (Philidor's defence).
    RookPawnVsRook = 14,
    /// 16. Bishop and knight against a bare king: mate only in the corner
    ///     of the bishop's colour.
    BishopKnightMate = 15,
    /// 17. Rook pawns only against a king that reaches the corner.
    RookPawnFortress = 16,
    /// 18. Queen against a pawn on the seventh rank on the a, c, f or h file
    ///     with the attacking king far away.
    QueenVsPawnSeventh = 17,
    /// 19. Pawn endings: the opposition.
    Opposition = 18,
    /// 20. Bishop against knight: the bishop wants pawns on both wings.
    BishopVsKnight = 19,
}

pub const NUM_RULES: usize = 20;
/// Bit mask with every rule switched on.
pub const ALL_RULES: u32 = (1 << NUM_RULES) - 1;

impl Rule {
    pub const ALL: [Rule; NUM_RULES] = [
        Rule::KingActivity,
        Rule::TradeDown,
        Rule::NoMatingMaterial,
        Rule::MateBareKing,
        Rule::UnstoppablePasser,
        Rule::Kpk,
        Rule::RookBehindPasser,
        Rule::OppositeBishops,
        Rule::FiftyMoveScaling,
        Rule::FewPawns,
        Rule::WrongRookPawn,
        Rule::OutsidePasser,
        Rule::CutOffKing,
        Rule::ConnectedPassersSixth,
        Rule::RookPawnVsRook,
        Rule::BishopKnightMate,
        Rule::RookPawnFortress,
        Rule::QueenVsPawnSeventh,
        Rule::Opposition,
        Rule::BishopVsKnight,
    ];

    #[inline(always)]
    pub const fn index(self) -> usize {
        self as usize
    }

    #[inline(always)]
    pub const fn bit(self) -> u32 {
        1 << (self as u32)
    }

    /// Short identifier used in the evaluation trace.
    pub const fn name(self) -> &'static str {
        match self {
            Rule::KingActivity => "king_activity",
            Rule::TradeDown => "trade_down",
            Rule::NoMatingMaterial => "no_mating_material",
            Rule::MateBareKing => "mate_bare_king",
            Rule::UnstoppablePasser => "unstoppable_passer",
            Rule::Kpk => "kpk",
            Rule::RookBehindPasser => "rook_behind_passer",
            Rule::OppositeBishops => "opposite_bishops",
            Rule::FiftyMoveScaling => "fifty_move_scaling",
            Rule::FewPawns => "few_pawns",
            Rule::WrongRookPawn => "wrong_rook_pawn",
            Rule::OutsidePasser => "outside_passer",
            Rule::CutOffKing => "cut_off_king",
            Rule::ConnectedPassersSixth => "connected_passers_sixth",
            Rule::RookPawnVsRook => "rook_pawn_vs_rook",
            Rule::BishopKnightMate => "bishop_knight_mate",
            Rule::RookPawnFortress => "rook_pawn_fortress",
            Rule::QueenVsPawnSeventh => "queen_vs_pawn_seventh",
            Rule::Opposition => "opposition",
            Rule::BishopVsKnight => "bishop_vs_knight",
        }
    }
}

/// Number of rules known at endgame level `level` (1..=20):
/// `round((level - 1) * 20 / 19)`.
pub fn rule_count_for_level(level: u8) -> u32 {
    let e = level.clamp(1, 20) as u32;
    (40 * (e - 1) + 19) / 38
}

/// Bit mask of the rules known at endgame level `level`.
pub fn rules_for_level(level: u8) -> u32 {
    (1u32 << rule_count_for_level(level)) - 1
}

/// Full understanding of the endgame half of the evaluation (64/64).
pub const GRASP_FULL: i32 = 64;
/// Understanding of a player with endgame knowledge 1, in 64ths.
pub const GRASP_MIN: i32 = 0;
/// From this endgame level on the understanding is full.
pub const GRASP_FULL_LEVEL: u8 = 10;
/// Understanding in 64ths at endgame level 1..=10. The first steps are the
/// big ones (the basics of the endgame are worth the most), the later ones
/// small: level 3, where the talent flaw "endgame" pins a player, already
/// has two thirds of it.
const GRASP_BY_LEVEL: [i32; 10] = [GRASP_MIN, 24, 42, 46, 50, 53, 56, 59, 62, GRASP_FULL];

/// How much of the endgame half of the evaluation a player understands, in
/// 64ths, by endgame level.
///
/// The evaluation is a blend of a middlegame and an endgame value. A player
/// without endgame knowledge judges an endgame as if it were a middlegame:
/// its king stays at home and its passed pawns count little. The share of
/// the endgame value such a player actually uses grows from `GRASP_MIN` at
/// level 1 to all of it at level 10 (`GRASP_BY_LEVEL`); from there on the
/// endgame level only adds rules. (The rules alone, measured on their own,
/// were worth about 30 Elo between level 1 and 20, most of it from the
/// first rule: too little for the ability to matter.)
pub fn endgame_grasp(level: u8) -> i32 {
    let e = level.clamp(1, 20);
    if e >= GRASP_FULL_LEVEL {
        GRASP_FULL
    } else {
        GRASP_BY_LEVEL[e as usize - 1]
    }
}

/// Scale factor that leaves the evaluation unchanged.
pub const SCALE_NORMAL: i32 = 64;

/// Value of a won king-and-pawn ending before the progress terms.
const KPK_WIN: i32 = 500;

/// Bonus for a bare king by its square: the nearer the edge, the better for
/// the attacker.
#[rustfmt::skip]
const PUSH_TO_EDGE: [i32; 64] = [
    100, 90, 80, 70, 70, 80, 90, 100,
     90, 70, 60, 50, 50, 60, 70,  90,
     80, 60, 40, 30, 30, 40, 60,  80,
     70, 50, 30, 20, 20, 30, 50,  70,
     70, 50, 30, 20, 20, 30, 50,  70,
     80, 60, 40, 30, 30, 40, 60,  80,
     90, 70, 60, 50, 50, 60, 70,  90,
    100, 90, 80, 70, 70, 80, 90, 100,
];
/// The mating bonuses are multiplied by this so that they outweigh the
/// piece-square and mobility terms, which pull the attacker's pieces
/// toward the centre.
const BARE_KING_SCALE: i32 = 2;
/// Bonus per square taken away from a bare king.
const BARE_KING_SQUARE: i32 = 10;
/// Bonus per square that the bare king's prison is smaller than the board.
const BARE_KING_PRISON: i32 = 4;
/// Bishop and knight: bonus per step that the bare king is closer (in taxi
/// distance) to a corner of the bishop's colour.
const KBN_CORNER_STEP: i32 = 80;
/// Bonus by the distance between the kings when mating a bare king.
const PUSH_CLOSE: [i32; 8] = [0, 0, 100, 80, 60, 40, 20, 10];
/// Bonus of an outside passed pawn by its file distance to the nearest
/// enemy pawn.
const OUTSIDE_PASSER: [i32; 8] = [0, 0, 0, 14, 22, 30, 38, 46];

/// What the endgame rules did to one evaluation.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Outcome {
    /// Evaluation after the rules (centipawns, White's point of view).
    pub value: i32,
    /// Sum of the bonuses that were added (White's point of view).
    pub bonus: i32,
    /// Scale factor that was applied, out of 64.
    pub scale: i32,
    /// Bit mask of the rules that changed something.
    pub fired: u32,
}

/// Piece counts of both sides.
struct Material {
    pawns: [i32; 2],
    knights: [i32; 2],
    bishops: [i32; 2],
    rooks: [i32; 2],
    queens: [i32; 2],
    /// Non-pawn material in fixed units (N 320, B 330, R 500, Q 900).
    npm: [i32; 2],
}

impl Material {
    fn of<B: Board>(pos: &B) -> Material {
        let mut m = Material {
            pawns: [0; 2],
            knights: [0; 2],
            bishops: [0; 2],
            rooks: [0; 2],
            queens: [0; 2],
            npm: [0; 2],
        };
        for us in COLORS {
            let i = us.index();
            m.pawns[i] = popcount(pos.pieces(us, PieceType::Pawn));
            m.knights[i] = popcount(pos.pieces(us, PieceType::Knight));
            m.bishops[i] = popcount(pos.pieces(us, PieceType::Bishop));
            m.rooks[i] = popcount(pos.pieces(us, PieceType::Rook));
            m.queens[i] = popcount(pos.pieces(us, PieceType::Queen));
            m.npm[i] =
                320 * m.knights[i] + 330 * m.bishops[i] + 500 * m.rooks[i] + 900 * m.queens[i];
        }
        m
    }

    fn pieces(&self, i: usize) -> i32 {
        self.knights[i] + self.bishops[i] + self.rooks[i] + self.queens[i]
    }

    fn minors(&self) -> i32 {
        self.knights[0] + self.knights[1] + self.bishops[0] + self.bishops[1]
    }
}

#[inline(always)]
fn signed(us: Color, v: i32) -> i32 {
    match us {
        Color::White => v,
        Color::Black => -v,
    }
}

/// Applies the rules in `rules` to the evaluation `base` (centipawns,
/// White's point of view, already blended by the game phase).
pub(crate) fn apply(pos: &Position, rules: u32, facts: &Facts, base: i32) -> Outcome {
    let mut out = Outcome { value: base, bonus: 0, scale: SCALE_NORMAL, fired: 0 };
    if rules == 0 {
        return out;
    }
    let has = |r: Rule| rules & r.bit() != 0;
    let m = Material::of(pos);
    let phase = facts.phase;
    let stm = pos.side_to_move();
    let total_pawns = m.pawns[0] + m.pawns[1];
    let total_npm = m.npm[0] + m.npm[1];

    // ----- exact result ---------------------------------------------------
    if has(Rule::Kpk) && total_npm == 0 && total_pawns == 1 {
        let strong = if m.pawns[0] == 1 { Color::White } else { Color::Black };
        let pawn = lsb(pos.type_bb(PieceType::Pawn)) & 63;
        let strong_king = pos.king_square(strong);
        let weak_king = pos.king_square(strong.flip());
        let v = if kpk_wins(strong, strong_king, pawn, weak_king, stm) {
            let promo = rel_sq(strong, 56 + file_of(pawn));
            KPK_WIN + 30 * rel_rank(strong, pawn) as i32 + 4 * (7 - distance(strong_king, promo))
        } else {
            0
        };
        out.value = signed(strong, v);
        out.bonus = out.value - base;
        out.fired = Rule::Kpk.bit();
        return out;
    }

    // Mating a bare king (rules 4 and 16): which side attacks, by which
    // rule, and how many squares the bare king has left.
    let mut bare_king: Option<(Color, Rule, i32, i32)> = None;
    if has(Rule::MateBareKing) || has(Rule::BishopKnightMate) {
        for us in COLORS {
            let rule =
                bare_king_rule(pos, us, &m, has(Rule::BishopKnightMate), has(Rule::MateBareKing));
            if let Some(rule) = rule {
                let (freedom, prison) = bare_king_room(pos, us);
                // The bare king is to move, has no square and is not in
                // check: stalemate, an exact draw.
                if freedom == 0 && stm != us && !pos.in_check() {
                    out.value = 0;
                    out.bonus = -base;
                    out.fired = rule.bit();
                    return out;
                }
                bare_king = Some((us, rule, freedom, prison));
            }
        }
    }

    // ----- bonuses --------------------------------------------------------
    let mut bonus = 0;
    let mut fired = 0u32;
    let mut add = |rule: Rule, us: Color, v: i32, bonus: &mut i32| {
        if v != 0 {
            *bonus += signed(us, v);
            fired |= rule.bit();
        }
    };

    if has(Rule::TradeDown) {
        let balance = |i: usize| 100 * m.pawns[i] + m.npm[i];
        let lead = balance(0) - balance(1);
        if lead.abs() >= 200 {
            let leader = if lead > 0 { Color::White } else { Color::Black };
            let l = lead.abs().min(900);
            let pieces = (m.pieces(0) + m.pieces(1)).min(14);
            let v = l * (14 - pieces) / 100 + m.pawns[leader.index()] * l.min(600) / 100;
            add(Rule::TradeDown, leader, v, &mut bonus);
        }
    }
    if has(Rule::Opposition) && total_npm == 0 && total_pawns > 0 {
        let (a, b) = (pos.king_square(Color::White), pos.king_square(Color::Black));
        let df = (file_of(a) as i32 - file_of(b) as i32).abs();
        let dr = ((a >> 3) as i32 - (b >> 3) as i32).abs();
        let v = match (df, dr) {
            (0, 2) | (2, 0) => 16,
            (2, 2) => 8,
            (0, 4) | (4, 0) | (0, 6) | (6, 0) => 6,
            _ => 0,
        };
        // The side that is NOT to move holds the opposition.
        add(Rule::Opposition, stm.flip(), v, &mut bonus);
    }
    if has(Rule::BishopVsKnight) && total_pawns > 0 {
        for us in COLORS {
            let (ui, ti) = (us.index(), 1 - us.index());
            if m.npm[ui] == 330 && m.bishops[ui] == 1 && m.npm[ti] == 320 && m.knights[ti] == 1 {
                let pawns = pos.type_bb(PieceType::Pawn);
                let both_wings = pawns & QUEEN_WING != 0 && pawns & KING_WING != 0;
                add(Rule::BishopVsKnight, us, if both_wings { 18 } else { -10 }, &mut bonus);
            }
        }
    }
    for us in COLORS {
        if has(Rule::KingActivity) {
            add(Rule::KingActivity, us, king_activity(pos, us, facts), &mut bonus);
        }
        if let Some((attacker, rule, freedom, prison)) = bare_king {
            if attacker == us {
                add(rule, us, mate_bare_king(pos, us, rule, freedom, prison), &mut bonus);
            }
        }
        if has(Rule::UnstoppablePasser) {
            add(Rule::UnstoppablePasser, us, unstoppable_passer(pos, us, &m, facts), &mut bonus);
        }
        if has(Rule::RookBehindPasser) {
            add(Rule::RookBehindPasser, us, rook_behind_passer(pos, us, facts), &mut bonus);
        }
        if has(Rule::OutsidePasser) {
            add(Rule::OutsidePasser, us, outside_passer(pos, us, &m, facts), &mut bonus);
        }
        if has(Rule::CutOffKing) {
            add(Rule::CutOffKing, us, cut_off_king(pos, us, &m, facts), &mut bonus);
        }
        if has(Rule::ConnectedPassersSixth) {
            add(Rule::ConnectedPassersSixth, us, connected_passers(pos, us, &m, facts), &mut bonus);
        }
    }
    let mut value = base + bonus;

    // ----- scale factors --------------------------------------------------
    let mut scale = SCALE_NORMAL;
    if value != 0 {
        let strong = if value > 0 { Color::White } else { Color::Black };
        let mut take = |rule: Rule, v: i32| {
            if v < SCALE_NORMAL {
                fired |= rule.bit();
                scale = scale.min(v);
            }
        };
        if has(Rule::NoMatingMaterial) {
            take(Rule::NoMatingMaterial, no_mating_material(pos, strong, &m));
        }
        if has(Rule::OppositeBishops) {
            take(Rule::OppositeBishops, opposite_bishops(pos, &m, phase));
        }
        if has(Rule::FewPawns) {
            take(Rule::FewPawns, few_pawns(strong, &m));
        }
        if has(Rule::WrongRookPawn) {
            take(Rule::WrongRookPawn, wrong_rook_pawn(pos, strong, &m));
        }
        if has(Rule::RookPawnVsRook) {
            take(Rule::RookPawnVsRook, rook_pawn_vs_rook(pos, strong, &m));
        }
        if has(Rule::RookPawnFortress) {
            take(Rule::RookPawnFortress, rook_pawn_fortress(pos, strong, &m));
        }
        if has(Rule::QueenVsPawnSeventh) {
            take(Rule::QueenVsPawnSeventh, queen_vs_pawn_seventh(pos, strong, &m));
        }
        value = value * scale / SCALE_NORMAL;
    }

    if has(Rule::FiftyMoveScaling) {
        let clock = pos.halfmove_clock().min(100) as i32;
        if clock > 16 && value != 0 {
            value = value * (100 - clock) / 84;
            fired |= Rule::FiftyMoveScaling.bit();
        }
    }

    out.value = value;
    out.bonus = bonus;
    out.scale = scale;
    out.fired = fired;
    out
}

// ----- bonuses ------------------------------------------------------------

/// Rule 1. Closeness of the king of `us` to all pawns, passed pawns triple.
fn king_activity(pos: &Position, us: Color, facts: &Facts) -> i32 {
    if facts.phase >= 16 {
        return 0;
    }
    let king = pos.king_square(us);
    let passed = facts.passed[0] | facts.passed[1];
    let mut sum = 0;
    for sq in bits(pos.type_bb(PieceType::Pawn)) {
        let weight = if passed & bit(sq) != 0 { 3 } else { 1 };
        sum += weight * (7 - distance(king, sq));
    }
    sum * 2 * (16 - facts.phase) / 16
}

/// What `Material::of` and the bare-king rules (4 and 16) read of a board:
/// a position, or the pieces after a move that is not made
/// (`AfterMove`, `bare_king_bonus_after`).
trait Board {
    fn pieces(&self, c: Color, pt: PieceType) -> Bitboard;
    fn king_square(&self, c: Color) -> Square;
    fn occupied(&self) -> Bitboard;
}

impl Board for Position {
    #[inline(always)]
    fn pieces(&self, c: Color, pt: PieceType) -> Bitboard {
        Position::pieces(self, c, pt)
    }

    #[inline(always)]
    fn king_square(&self, c: Color) -> Square {
        Position::king_square(self, c)
    }

    #[inline(always)]
    fn occupied(&self) -> Bitboard {
        Position::occupied(self)
    }
}

/// The pieces of a position after a legal move, computed on the bitboards
/// without making the move (the move costs no node: the human family's
/// cheap score and the MCTS priors read it, docs/m3-families.md 5.2, 7.6).
struct AfterMove {
    /// Indexed by colour, then piece type.
    pieces: [[Bitboard; 6]; 2],
    /// The side to move after the move.
    side: Color,
}

impl AfterMove {
    /// `m` must be legal in `pos`.
    fn new(pos: &Position, m: Move) -> AfterMove {
        let us = pos.side_to_move();
        let them = us.flip();
        let mut pieces = [[0; 6]; 2];
        for c in COLORS {
            for pt in PieceType::ALL {
                pieces[c.index()][pt.index()] = pos.pieces(c, pt);
            }
        }
        let (from, to) = (m.from_sq(), m.to_sq());
        if m.is_en_passant() {
            let cap = match us {
                Color::White => to - 8,
                Color::Black => to + 8,
            };
            pieces[them.index()][PieceType::Pawn.index()] ^= bit(cap);
        } else if m.is_capture() {
            if let Some(cpt) = pos.piece_type_on(to) {
                pieces[them.index()][cpt.index()] ^= bit(to);
            }
        }
        if let Some(pt) = pos.piece_type_on(from) {
            let mine = &mut pieces[us.index()];
            mine[pt.index()] ^= bit(from);
            mine[m.promotion().unwrap_or(pt).index()] ^= bit(to);
            let rook = match m.flag() {
                flag::KING_CASTLE => Some((to + 1, to - 1)),
                flag::QUEEN_CASTLE => Some((to - 2, to + 1)),
                _ => None,
            };
            if let Some((rf, rt)) = rook {
                mine[PieceType::Rook.index()] ^= bit(rf) | bit(rt);
            }
        }
        AfterMove { pieces, side: them }
    }

    /// Is the side to move in check?
    fn in_check(&self) -> bool {
        let us = self.side;
        let them = us.flip();
        let k = self.king_square(us);
        let occ = self.occupied();
        let p = |pt: PieceType| self.pieces[them.index()][pt.index()];
        let queens = p(PieceType::Queen);
        pawn_attacks(us, k) & p(PieceType::Pawn) != 0
            || knight_attacks(k) & p(PieceType::Knight) != 0
            || bishop_attacks(k, occ) & (p(PieceType::Bishop) | queens) != 0
            || rook_attacks(k, occ) & (p(PieceType::Rook) | queens) != 0
            || king_attacks(k) & p(PieceType::King) != 0
    }
}

impl Board for AfterMove {
    #[inline(always)]
    fn pieces(&self, c: Color, pt: PieceType) -> Bitboard {
        self.pieces[c.index()][pt.index()]
    }

    #[inline(always)]
    fn king_square(&self, c: Color) -> Square {
        lsb(self.pieces[c.index()][PieceType::King.index()]) & 63
    }

    #[inline(always)]
    fn occupied(&self) -> Bitboard {
        self.pieces.iter().flatten().fold(0, |a, &b| a | b)
    }
}

/// Which bare-king rule applies to `us` as the attacker, if any.
fn bare_king_rule<B: Board>(
    pos: &B,
    us: Color,
    m: &Material,
    corner_rule: bool,
    edge_rule: bool,
) -> Option<Rule> {
    let (ui, ti) = (us.index(), 1 - us.index());
    if m.pawns[ti] != 0 || m.npm[ti] != 0 {
        return None;
    }
    let heavy = m.rooks[ui] + m.queens[ui];
    if corner_rule && heavy == 0 && m.pawns[ui] == 0 && m.bishops[ui] == 1 && m.knights[ui] == 1 {
        return Some(Rule::BishopKnightMate);
    }
    let bishops = pos.pieces(us, PieceType::Bishop);
    let bishop_pair = bishops & LIGHT_SQUARES != 0 && bishops & DARK_SQUARES != 0;
    let can_mate = heavy > 0
        || bishop_pair
        || (m.bishops[ui] >= 1 && m.knights[ui] >= 1)
        || m.knights[ui] >= 3;
    if edge_rule && can_mate {
        Some(Rule::MateBareKing)
    } else {
        None
    }
}

/// How much room the bare king of the opponent of `us` has: the number of
/// squares it can step to right now (0..=8) and the size of its "prison",
/// the set of squares it could ever walk to without stepping onto an
/// attacked square (1..=64, the attackers standing still). Squares behind
/// the king on a slider's line count as attacked.
fn bare_king_room<B: Board>(pos: &B, us: Color) -> (i32, i32) {
    let weak_king = pos.king_square(us.flip());
    let occ = pos.occupied() ^ bit(weak_king);
    let queens = pos.pieces(us, PieceType::Queen);
    let mut attacked = king_attacks(pos.king_square(us))
        | pawn_attacks_bb(us, pos.pieces(us, PieceType::Pawn));
    for sq in bits(pos.pieces(us, PieceType::Knight)) {
        attacked |= knight_attacks(sq);
    }
    for sq in bits(pos.pieces(us, PieceType::Bishop) | queens) {
        attacked |= bishop_attacks(sq, occ);
    }
    for sq in bits(pos.pieces(us, PieceType::Rook) | queens) {
        attacked |= rook_attacks(sq, occ);
    }
    let safe = !attacked;
    let freedom = popcount(king_attacks(weak_king) & safe);
    // Flood fill with king steps over the safe squares.
    let mut reach = bit(weak_king);
    loop {
        let side = reach | ((reach & !FILES[7]) << 1) | ((reach & !FILES[0]) >> 1);
        let grown = (side | (side << 8) | (side >> 8)) & safe | reach;
        if grown == reach {
            break;
        }
        reach = grown;
    }
    (freedom, popcount(reach))
}

/// What rules 4 and 16 say about `pos` with the rule set `rules`, outside
/// the evaluation (the human family's cheap score reads it, docs/m3-families.md
/// 5.2): the side that mates a bare king and the bonus `apply` gives it
/// (before scale factors), `None` as the bonus when the bare king is
/// stalemated. `None` when neither rule applies.
pub(crate) fn bare_king_bonus(pos: &Position, rules: u32) -> Option<(Color, Option<i32>)> {
    let has = |r: Rule| rules & r.bit() != 0;
    if !has(Rule::MateBareKing) && !has(Rule::BishopKnightMate) {
        return None;
    }
    let m = Material::of(pos);
    for us in COLORS {
        if let Some(rule) = bare_king_rule(pos, us, &m, has(Rule::BishopKnightMate), has(Rule::MateBareKing)) {
            let (freedom, prison) = bare_king_room(pos, us);
            if freedom == 0 && pos.side_to_move() != us && !pos.in_check() {
                return Some((us, None));
            }
            return Some((us, Some(mate_bare_king(pos, us, rule, freedom, prison))));
        }
    }
    None
}

/// `bare_king_bonus` of the position after the legal move `m`, computed on
/// the bitboards of `pos` without making the move (`AfterMove`), so that it
/// costs no node. Always equal to making `m` and calling `bare_king_bonus`.
pub(crate) fn bare_king_bonus_after(pos: &Position, m: Move, rules: u32) -> Option<(Color, Option<i32>)> {
    let has = |r: Rule| rules & r.bit() != 0;
    if !has(Rule::MateBareKing) && !has(Rule::BishopKnightMate) {
        return None;
    }
    let after = AfterMove::new(pos, m);
    let mat = Material::of(&after);
    for us in COLORS {
        if let Some(rule) = bare_king_rule(&after, us, &mat, has(Rule::BishopKnightMate), has(Rule::MateBareKing)) {
            let (freedom, prison) = bare_king_room(&after, us);
            if freedom == 0 && after.side != us && !after.in_check() {
                return Some((us, None));
            }
            return Some((us, Some(mate_bare_king(&after, us, rule, freedom, prison))));
        }
    }
    None
}

/// Rules 4 and 16. The bonus of `us` against a bare king: drive it to the
/// edge (or, with bishop and knight, to a corner of the bishop's colour),
/// bring the own king close and take room away from it.
fn mate_bare_king<B: Board>(pos: &B, us: Color, rule: Rule, freedom: i32, prison: i32) -> i32 {
    let weak_king = pos.king_square(us.flip());
    let mut v = PUSH_CLOSE[distance(pos.king_square(us), weak_king) as usize]
        + PUSH_TO_EDGE[weak_king as usize];
    if rule == Rule::BishopKnightMate {
        // Mate is only possible in a corner of the bishop's colour. A king
        // with little room in the other corner is no progress, so room is
        // not counted here.
        let light = pos.pieces(us, PieceType::Bishop) & LIGHT_SQUARES != 0;
        let (c1, c2): (Square, Square) = if light { (7, 56) } else { (0, 63) };
        let d = manhattan(weak_king, c1).min(manhattan(weak_king, c2)).min(7);
        v += KBN_CORNER_STEP * (7 - d);
    } else {
        v += BARE_KING_SQUARE * (8 - freedom) + BARE_KING_PRISON * (64 - prison);
    }
    v * BARE_KING_SCALE
}

/// Rule 5. A passed pawn of `us` that the bare enemy king cannot catch.
fn unstoppable_passer(pos: &Position, us: Color, m: &Material, facts: &Facts) -> i32 {
    let (ui, ti) = (us.index(), 1 - us.index());
    if m.npm[ti] != 0 || facts.passed[ui] == 0 {
        return 0;
    }
    let them = us.flip();
    let their_king = pos.king_square(them);
    let head_start = if pos.side_to_move() == them { 1 } else { 0 };
    let occ = pos.occupied();
    let mut best: Option<i32> = None;
    for sq in bits(facts.passed[ui]) {
        if FORWARD_FILE[ui][sq as usize] & occ != 0 {
            continue;
        }
        let r = rel_rank(us, sq) as i32;
        // A pawn on its starting square saves one move with the double step.
        let steps = 7 - r - if r == 1 { 1 } else { 0 };
        let promo = rel_sq(us, 56 + file_of(sq));
        if distance(their_king, promo) - head_start > steps {
            best = Some(best.map_or(steps, |b: i32| b.min(steps)));
        }
    }
    match best {
        Some(steps) => 500 - 20 * steps,
        None => 0,
    }
}

/// Rule 7. Rooks of `us` behind passed pawns of either colour.
fn rook_behind_passer(pos: &Position, us: Color, facts: &Facts) -> i32 {
    let rooks = pos.pieces(us, PieceType::Rook);
    if rooks == 0 || facts.passed[0] | facts.passed[1] == 0 {
        return 0;
    }
    let them = us.flip();
    let (ui, ti) = (us.index(), them.index());
    let occ = pos.occupied();
    let clear_rook_behind = |pawn: Square, behind: Bitboard| -> bool {
        bits(behind & rooks).any(|r| between(r, pawn) & occ == 0)
    };
    let mut v = 0;
    for sq in bits(facts.passed[ui]) {
        let r = rel_rank(us, sq) as i32;
        if r >= 3 && clear_rook_behind(sq, FORWARD_FILE[ti][sq as usize]) {
            v += 12 + 5 * (r - 3);
        }
    }
    for sq in bits(facts.passed[ti]) {
        let r = rel_rank(them, sq) as i32;
        if r >= 3 && clear_rook_behind(sq, FORWARD_FILE[ui][sq as usize]) {
            v += 8 + 3 * (r - 3);
        }
    }
    v * (MAX_PHASE - facts.phase) / MAX_PHASE
}

/// Rule 12. The most distant passed pawn of `us` in a pawn or minor-piece
/// ending.
fn outside_passer(pos: &Position, us: Color, m: &Material, facts: &Facts) -> i32 {
    let (ui, ti) = (us.index(), 1 - us.index());
    if m.npm[0] > 330 || m.npm[1] > 330 || facts.passed[ui] == 0 {
        return 0;
    }
    let their_pawns = pos.pieces(us.flip(), PieceType::Pawn);
    if their_pawns == 0 || m.pawns[ui] < 2 || m.pawns[ti] == 0 {
        return 0;
    }
    let mut best = 0;
    for sq in bits(facts.passed[ui]) {
        let f = file_of(sq) as i32;
        let mut nearest = 7;
        for other in bits(their_pawns) {
            nearest = nearest.min((file_of(other) as i32 - f).abs());
        }
        best = best.max(OUTSIDE_PASSER[nearest as usize]);
    }
    best
}

/// Rule 13. Rook ending: a rook of `us` stands on a file between its passed
/// pawn and the enemy king.
fn cut_off_king(pos: &Position, us: Color, m: &Material, facts: &Facts) -> i32 {
    let ui = us.index();
    if m.rooks[ui] == 0 || m.queens[0] + m.queens[1] + m.minors() != 0 || facts.passed[ui] == 0 {
        return 0;
    }
    let their_king = pos.king_square(us.flip());
    let fk = file_of(their_king) as i32;
    let rooks = pos.pieces(us, PieceType::Rook);
    let mut best = 0;
    for sq in bits(facts.passed[ui]) {
        let fp = file_of(sq) as i32;
        let gap = (fk - fp).abs() - 1;
        if gap < 1 {
            continue;
        }
        let (lo, hi) = (fp.min(fk), fp.max(fk));
        for rook in bits(rooks) {
            let fr = file_of(rook) as i32;
            if fr > lo && fr < hi && distance(rook, their_king) > 1 {
                best = best.max(12 + 8 * gap.min(4));
            }
        }
    }
    best * (MAX_PHASE - facts.phase) / MAX_PHASE
}

/// Rule 14. Two connected passed pawns of `us` on the sixth rank or beyond
/// against at most a rook.
fn connected_passers(pos: &Position, us: Color, m: &Material, facts: &Facts) -> i32 {
    let (ui, ti) = (us.index(), 1 - us.index());
    if m.npm[ti] > 500 {
        return 0;
    }
    let advanced = facts.passed[ui] & (rel_rank_bb(us, 5) | rel_rank_bb(us, 6));
    let mut pair = 0u64;
    for sq in bits(advanced) {
        if ADJACENT_FILES[file_of(sq) as usize] & advanced != 0 {
            pair |= bit(sq);
        }
    }
    if pair == 0 {
        return 0;
    }
    let mut v = 180;
    // A king right in front of the pawns still holds them up.
    let their_king = pos.king_square(us.flip());
    let kf = file_of(their_king) as usize;
    if rel_rank(us, their_king) >= 6 && (FILES[kf] | ADJACENT_FILES[kf]) & pair != 0 {
        v /= 2;
    }
    v * (MAX_PHASE - facts.phase) / MAX_PHASE
}

// ----- scale factors ------------------------------------------------------

/// Rule 3. `strong` has no pawns and too small a material edge.
fn no_mating_material(pos: &Position, strong: Color, m: &Material) -> i32 {
    let (si, wi) = (strong.index(), 1 - strong.index());
    if m.pawns[si] != 0 {
        return SCALE_NORMAL;
    }
    if m.npm[si] <= 330 {
        return 0;
    }
    let heavy = m.rooks[si] + m.queens[si];
    if heavy == 0 && m.knights[si] == 0 {
        // Bishops only: they must cover both square colours.
        let bishops = pos.pieces(strong, PieceType::Bishop);
        if bishops & LIGHT_SQUARES == 0 || bishops & DARK_SQUARES == 0 {
            return 0;
        }
    }
    if heavy == 0 && m.bishops[si] == 0 && m.knights[si] == 2 {
        // Two knights cannot force mate against a bare king.
        return if m.pawns[wi] == 0 && m.npm[wi] == 0 { 0 } else { 8 };
    }
    if m.npm[si] - m.npm[wi] <= 330 {
        return 8;
    }
    SCALE_NORMAL
}

/// Rule 8. One bishop each, on squares of opposite colours.
fn opposite_bishops(pos: &Position, m: &Material, phase: i32) -> i32 {
    if m.bishops[0] != 1 || m.bishops[1] != 1 {
        return SCALE_NORMAL;
    }
    let white_light = pos.pieces(Color::White, PieceType::Bishop) & LIGHT_SQUARES != 0;
    let black_light = pos.pieces(Color::Black, PieceType::Bishop) & LIGHT_SQUARES != 0;
    if white_light == black_light {
        return SCALE_NORMAL;
    }
    if m.npm[0] == 330 && m.npm[1] == 330 {
        30
    } else {
        // With more pieces on the board the effect grows toward the endgame.
        SCALE_NORMAL - 14 * (MAX_PHASE - phase) / MAX_PHASE
    }
}

/// Rule 10. `strong` has one pawn left and at most a minor piece more.
fn few_pawns(strong: Color, m: &Material) -> i32 {
    let (si, wi) = (strong.index(), 1 - strong.index());
    if m.pawns[si] == 1 && m.npm[wi] >= 320 && m.npm[si] - m.npm[wi] <= 330 {
        if m.npm[si] <= m.npm[wi] {
            32
        } else {
            48
        }
    } else {
        SCALE_NORMAL
    }
}

/// The rook file all pawns of `c` stand on, if there is exactly one.
fn single_rook_file(pos: &Position, c: Color) -> Option<u8> {
    let pawns = pos.pieces(c, PieceType::Pawn);
    if pawns == 0 {
        None
    } else if pawns & !FILES[0] == 0 {
        Some(0)
    } else if pawns & !FILES[7] == 0 {
        Some(7)
    } else {
        None
    }
}

/// Rule 11. Bishop(s) of one colour plus rook pawns whose promotion square
/// the bishop does not control.
fn wrong_rook_pawn(pos: &Position, strong: Color, m: &Material) -> i32 {
    let si = strong.index();
    if m.bishops[si] == 0 || m.knights[si] + m.rooks[si] + m.queens[si] != 0 {
        return SCALE_NORMAL;
    }
    let Some(file) = single_rook_file(pos, strong) else {
        return SCALE_NORMAL;
    };
    let bishops = pos.pieces(strong, PieceType::Bishop);
    let light = bishops & LIGHT_SQUARES != 0;
    let dark = bishops & DARK_SQUARES != 0;
    if light == dark {
        return SCALE_NORMAL;
    }
    let promo = rel_sq(strong, 56 + file);
    if (bit(promo) & LIGHT_SQUARES != 0) == light {
        return SCALE_NORMAL;
    }
    let weak = strong.flip();
    let d = distance(pos.king_square(weak), promo);
    if d <= 1 {
        return 0;
    }
    // The defender wins the race to the corner.
    let lead = frontmost(strong, pos.pieces(strong, PieceType::Pawn));
    let steps = 7 - rel_rank(strong, lead) as i32;
    let d = d - if pos.side_to_move() == weak { 1 } else { 0 };
    if d < distance(pos.king_square(strong), promo) && d <= steps {
        return 16;
    }
    SCALE_NORMAL
}

/// Rule 15. Rook and pawn against rook, defending king in front of the pawn.
fn rook_pawn_vs_rook(pos: &Position, strong: Color, m: &Material) -> i32 {
    let (si, wi) = (strong.index(), 1 - strong.index());
    if m.npm[si] != 500 || m.npm[wi] != 500 || m.rooks[si] != 1 || m.rooks[wi] != 1 {
        return SCALE_NORMAL;
    }
    if m.pawns[si] != 1 || m.pawns[wi] != 0 {
        return SCALE_NORMAL;
    }
    let pawn = lsb(pos.pieces(strong, PieceType::Pawn)) & 63;
    let weak_king = pos.king_square(strong.flip());
    let file_gap = (file_of(weak_king) as i32 - file_of(pawn) as i32).abs();
    if file_gap <= 1 && rel_rank(strong, weak_king) > rel_rank(strong, pawn) {
        let promo = rel_sq(strong, 56 + file_of(pawn));
        if distance(weak_king, promo) <= 1 {
            8
        } else {
            16
        }
    } else {
        SCALE_NORMAL
    }
}

/// Rule 17. Only rook pawns, and the defending king gets in front of them.
fn rook_pawn_fortress(pos: &Position, strong: Color, m: &Material) -> i32 {
    let si = strong.index();
    if m.npm[si] != 0 {
        return SCALE_NORMAL;
    }
    let Some(file) = single_rook_file(pos, strong) else {
        return SCALE_NORMAL;
    };
    let weak_king = pos.king_square(strong.flip());
    let promo = rel_sq(strong, 56 + file);
    let lead = frontmost(strong, pos.pieces(strong, PieceType::Pawn));
    let file_gap = (file_of(weak_king) as i32 - file as i32).abs();
    if distance(weak_king, promo) <= 1
        || (file_gap <= 1 && rel_rank(strong, weak_king) > rel_rank(strong, lead))
    {
        0
    } else {
        SCALE_NORMAL
    }
}

/// Rule 18. Queen against a rook or bishop pawn on the seventh rank that is
/// escorted by its king while the attacking king is far away.
fn queen_vs_pawn_seventh(pos: &Position, strong: Color, m: &Material) -> i32 {
    let (si, wi) = (strong.index(), 1 - strong.index());
    if m.npm[si] != 900 || m.queens[si] != 1 || m.pawns[si] != 0 {
        return SCALE_NORMAL;
    }
    if m.npm[wi] != 0 || m.pawns[wi] != 1 {
        return SCALE_NORMAL;
    }
    let weak = strong.flip();
    let pawn = lsb(pos.pieces(weak, PieceType::Pawn)) & 63;
    if rel_rank(weak, pawn) != 6 || !matches!(file_of(pawn), 0 | 2 | 5 | 7) {
        return SCALE_NORMAL;
    }
    let promo = square_up(weak, pawn);
    if distance(pos.king_square(weak), pawn) <= 1 && distance(pos.king_square(strong), promo) >= 4 {
        8
    } else {
        SCALE_NORMAL
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bare_king_bonus_after_equals_making_the_move() {
        // Every legal move of positions reached by random play from bare-king
        // and near-bare-king starts (castling, promotions, captures that
        // leave a bare king, bishop and knight): the bitboard computation
        // must equal making the move.
        let starts = [
            "4k3/8/8/8/8/8/8/R3K2R w KQ - 0 1",
            "r3k2r/8/8/8/8/8/8/4K3 b kq - 0 1",
            "4k3/P7/8/8/8/8/8/4K2R w K - 0 1",
            "8/8/8/8/8/8/1p6/R3K1k1 b Q - 0 1",
            "4k3/8/8/8/8/8/3r4/R3K2R w KQ - 0 1",
            "8/8/8/4k3/8/8/8/2B1KN2 w - - 0 1",
            "8/8/8/4k3/8/8/2N5/2B1KB2 w - - 0 1",
            "8/8/2k5/5K2/8/4Q3/8/8 w - - 0 1",
            "8/8/8/8/8/2K5/7R/k7 w - - 0 1",
            "7k/8/8/8/8/8/2q5/K7 b - - 0 1",
            "8/5k2/8/8/8/8/1PPN4/4K3 w - - 0 1",
            "k7/8/1K6/8/8/8/8/1N1NN3 w - - 0 1",
            // Ordinary positions: checks by every piece type, en passant.
            crate::START_FEN,
            "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
            "rnbqkb1r/ppp1pppp/5n2/3pP3/8/8/PPPP1PPP/RNBQKBNR w KQkq d6 0 3",
        ];
        let all = Rule::MateBareKing.bit() | Rule::BishopKnightMate.bit();
        let rule_sets = [Rule::MateBareKing.bit(), Rule::BishopKnightMate.bit(), all, 0];
        let mut rng: u64 = 0x9E37_79B9_7F4A_7C15;
        let mut next = move || {
            rng ^= rng << 13;
            rng ^= rng >> 7;
            rng ^= rng << 17;
            rng
        };
        let (mut moves_checked, mut applied) = (0u32, 0u32);
        for fen in starts {
            for _game in 0..12 {
                let mut pos = Position::from_fen(fen).unwrap();
                for _ply in 0..40 {
                    let legal = pos.legal_moves();
                    if legal.is_empty() {
                        break;
                    }
                    for &m in legal.as_slice() {
                        let mut made = pos.clone();
                        made.make_move(m);
                        // The board view itself equals the made move.
                        let view = AfterMove::new(&pos, m);
                        for c in COLORS {
                            for pt in PieceType::ALL {
                                assert_eq!(Board::pieces(&view, c, pt), made.pieces(c, pt), "{} {m}", pos.to_fen());
                            }
                        }
                        assert_eq!(Board::occupied(&view), made.occupied());
                        assert_eq!(view.side, made.side_to_move());
                        assert_eq!(view.in_check(), made.in_check(), "{} {m}", pos.to_fen());
                        for rules in rule_sets {
                            let want = bare_king_bonus(&made, rules);
                            assert_eq!(bare_king_bonus_after(&pos, m, rules), want, "{} {m} rules {rules}", pos.to_fen());
                            applied += want.is_some() as u32;
                        }
                        moves_checked += 1;
                    }
                    let m = legal.as_slice()[(next() % legal.len() as u64) as usize];
                    pos.make_move(m);
                }
            }
        }
        assert!(moves_checked > 20_000 && applied > 20_000, "{moves_checked} moves, {applied} with a rule");
    }

    #[test]
    fn level_to_rule_count() {
        let expected = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20];
        for (i, want) in expected.iter().enumerate() {
            let level = (i + 1) as u8;
            // round((e - 1) * 20 / 19) with exact integer arithmetic.
            assert_eq!(rule_count_for_level(level), *want, "level {level}");
            assert_eq!(rules_for_level(level), (1u32 << want) - 1);
        }
        assert_eq!(rules_for_level(0), 0);
        assert_eq!(rules_for_level(200), ALL_RULES);
        // The flaw "endgame" pins the ability at 3: the first two rules.
        assert_eq!(rules_for_level(3), Rule::KingActivity.bit() | Rule::TradeDown.bit());
    }

    #[test]
    fn rule_table_is_consistent() {
        for (i, r) in Rule::ALL.iter().enumerate() {
            assert_eq!(r.index(), i);
            assert_eq!(r.bit(), 1 << i);
            assert!(!r.name().is_empty());
        }
        let mut names: Vec<&str> = Rule::ALL.iter().map(|r| r.name()).collect();
        names.sort_unstable();
        names.dedup();
        assert_eq!(names.len(), NUM_RULES);
    }

    #[test]
    fn edge_table_is_symmetric() {
        for sq in 0..64usize {
            assert_eq!(PUSH_TO_EDGE[sq], PUSH_TO_EDGE[sq ^ 56]);
            assert_eq!(PUSH_TO_EDGE[sq], PUSH_TO_EDGE[sq ^ 7]);
        }
    }
}
