//! The plans of the planner family (docs/m3-families.md 8.2-8.6).
//!
//! Three things live here, all computed on bitboards without making a
//! move (so they cost no nodes):
//!
//! * `analyse`: for the side `us`, which of the eight plans apply in a
//!   position, how well each suits it (an integer `S_p`) and its target.
//!   The plan choice itself (keeping a plan, noise, bans) is the planner's
//!   (`family::planner::state`);
//! * `progress`: the plan term `P` (centipawns, `us`'s view, at most
//!   `PLAN_TERM_CAP` either way) that `PlanEval` adds to the evaluation
//!   through `EvalExtra::adjust`, after the endgame rules and only while
//!   the plain value is below `PLAN_DECIDED_CP`;
//! * `fits`: whether a legal move fits a plan (move ordering, root bonus
//!   and the `planfit` statistic).
//!
//! | id | name                | target            |
//! |----|---------------------|-------------------|
//! | 0  | `kingside_attack`   | enemy king square |
//! | 1  | `queenside_advance` | `wing:q`          |
//! | 2  | `central_break`     | arrival square of the breaking pawn |
//! | 3  | `weak_pawn`         | the weak enemy pawn |
//! | 4  | `open_file`         | the file          |
//! | 5  | `trade_down`        | `-`               |
//! | 6  | `outpost`           | the outpost square |
//! | 7  | `consolidate`       | own king square   |
//!
//! Everything is written once for a generic colour `us` and uses relative
//! ranks and squares (`rel_rank`, `rel_sq`) for every comparison and tie,
//! so a colour-flipped position gets the same plans, the flipped targets
//! and the same numbers. The features do not go through the personality
//! weights (the planner's two layers of personality stay those of the
//! other families). "Pieces" are knights, bishops, rooks and queens unless
//! a line says otherwise; a rank number `n` in the comments is the
//! relative rank counted from 1 (`rel_rank + 1`).

use crate::attacks::{bishop_attacks, king_attacks, knight_attacks, pawn_attacks, rook_attacks};
use crate::bitboard::{bit, bits, Bitboard, FILE_A, FILE_H};
use crate::position::Position;
use crate::types::{file_of, square_name, Color, Move, PieceType, Square};

use super::masks::{
    distance, pawn_attacks_bb, popcount, rel_rank, rel_rank_bb, rel_sq, shift_up, square_up,
    ADJACENT_FILES, ATTACK_SPAN, CENTER_FILES, FILES, FORWARD_RANKS, KING_WING, PASSED_MASK,
    QUEEN_WING,
};
use super::see::{see, SEE_VALUE};
use super::simple::PIECE_VALUE;
use super::terms::shelter_value;
use super::{eval_trace, EvalExtra, EvalParams, Group, MAX_PHASE};

/// Number of plans.
pub const NUM_PLANS: usize = 8;
/// Largest plan term either way (centipawns).
pub const PLAN_TERM_CAP: i32 = 120;
/// Weight of the own plan term (permille): the term reaches
/// `PLAN_TERM_CAP * PLAN_EVAL_PERMILLE / 1000` either way. 3000 since
/// reports/m3-decisions.md, decision 7 (the planner follows its plan more;
/// chosen by the family-distinction probe and screening matches).
pub const PLAN_EVAL_PERMILLE: i32 = 3000;
/// No plan term once the plain evaluation reaches this magnitude.
pub const PLAN_DECIDED_CP: i32 = 1000;
/// Two pieces are "of equal value" for `trade_down` within this margin
/// (the margin of the personality's trade axis), and an exchange that
/// loses no more than this is "not a loss".
pub const TRADE_EQUAL_MARGIN: i32 = 30;

/// One plan.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum PlanId {
    KingsideAttack = 0,
    QueensideAdvance = 1,
    CentralBreak = 2,
    WeakPawn = 3,
    OpenFile = 4,
    TradeDown = 5,
    Outpost = 6,
    Consolidate = 7,
}

impl PlanId {
    pub const ALL: [PlanId; NUM_PLANS] = [
        PlanId::KingsideAttack,
        PlanId::QueensideAdvance,
        PlanId::CentralBreak,
        PlanId::WeakPawn,
        PlanId::OpenFile,
        PlanId::TradeDown,
        PlanId::Outpost,
        PlanId::Consolidate,
    ];

    #[inline(always)]
    pub const fn index(self) -> usize {
        self as usize
    }

    /// The name of the plan line (`plan=<name>`).
    pub const fn name(self) -> &'static str {
        match self {
            PlanId::KingsideAttack => "kingside_attack",
            PlanId::QueensideAdvance => "queenside_advance",
            PlanId::CentralBreak => "central_break",
            PlanId::WeakPawn => "weak_pawn",
            PlanId::OpenFile => "open_file",
            PlanId::TradeDown => "trade_down",
            PlanId::Outpost => "outpost",
            PlanId::Consolidate => "consolidate",
        }
    }

    pub fn from_name(name: &str) -> Option<PlanId> {
        PlanId::ALL.into_iter().find(|p| p.name() == name)
    }
}

/// `plan=` value of an optional plan (`none` without one).
pub fn plan_name(plan: Option<PlanId>) -> &'static str {
    plan.map_or("none", PlanId::name)
}

/// The target of a plan.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Target {
    None,
    Square(Square),
    File(u8),
    QueenWing,
}

impl Target {
    /// `plantarget=` value: `sq:g8`, `file:e`, `wing:q`, `-`.
    pub fn text(self) -> String {
        match self {
            Target::None => "-".to_string(),
            Target::Square(sq) => format!("sq:{}", square_name(sq)),
            Target::File(f) => format!("file:{}", (b'a' + (f & 7)) as char),
            Target::QueenWing => "wing:q".to_string(),
        }
    }

    /// The same target with the board flipped top to bottom (the colours
    /// swapped).
    pub fn flipped(self) -> Target {
        match self {
            Target::Square(sq) => Target::Square(sq ^ 56),
            other => other,
        }
    }
}

const NBRQ: [PieceType; 4] = [PieceType::Knight, PieceType::Bishop, PieceType::Rook, PieceType::Queen];
const NBQ: [PieceType; 3] = [PieceType::Knight, PieceType::Bishop, PieceType::Queen];
/// d4, e4, d5, e5.
const CENTRE4: Bitboard = bit(27) | bit(28) | bit(35) | bit(36);
const FILE_B: Bitboard = FILE_A << 1;
const FILE_G: Bitboard = FILE_H >> 1;

#[inline(always)]
fn is_piece(pt: PieceType) -> bool {
    matches!(pt, PieceType::Knight | PieceType::Bishop | PieceType::Rook | PieceType::Queen)
}

/// Squares on `c`'s relative ranks `from..8` (0-based).
#[inline(always)]
const fn ranks_from(c: Color, from: u32) -> Bitboard {
    match c {
        Color::White => !0u64 << (8 * (from & 7)),
        Color::Black => !0u64 >> (8 * (from & 7)),
    }
}

/// Squares a piece of type `pt` and colour `c` on `sq` attacks.
#[inline(always)]
fn piece_attacks(pt: PieceType, c: Color, sq: Square, occ: Bitboard) -> Bitboard {
    match pt {
        PieceType::Pawn => pawn_attacks(c, sq),
        PieceType::Knight => knight_attacks(sq),
        PieceType::Bishop => bishop_attacks(sq, occ),
        PieceType::Rook => rook_attacks(sq, occ),
        PieceType::Queen => bishop_attacks(sq, occ) | rook_attacks(sq, occ),
        PieceType::King => king_attacks(sq),
    }
}

/// Number of pieces of colour `c` with a type in `types` whose attacks
/// reach `zone`.
#[inline]
fn attackers_of(pos: &Position, c: Color, types: &[PieceType], zone: Bitboard, occ: Bitboard) -> i32 {
    let mut n = 0;
    for &pt in types {
        for sq in bits(pos.pieces(c, pt)) {
            if piece_attacks(pt, c, sq, occ) & zone != 0 {
                n += 1;
            }
        }
    }
    n
}

/// Squares a knight on any square of `bb` reaches.
#[inline]
fn knight_spread(bb: Bitboard) -> Bitboard {
    let l1 = (bb >> 1) & !FILE_H;
    let l2 = (bb >> 2) & !(FILE_G | FILE_H);
    let r1 = (bb << 1) & !FILE_A;
    let r2 = (bb << 2) & !(FILE_A | FILE_B);
    let h1 = l1 | r1;
    let h2 = l2 | r2;
    (h1 << 16) | (h1 >> 16) | (h2 << 8) | (h2 >> 8)
}

/// Number of knight moves from `a` to `b` on an empty board.
pub fn knight_distance(a: Square, b: Square) -> i32 {
    if a == b {
        return 0;
    }
    let goal = bit(b);
    let mut seen = bit(a);
    for d in 1..=6 {
        seen |= knight_spread(seen);
        if seen & goal != 0 {
            return d;
        }
    }
    6
}

/// Game phase, 0 (kings and pawns) ..= 24 (all pieces): minor 1, rook 2,
/// queen 4, both colours.
#[inline]
pub fn phase(pos: &Position) -> i32 {
    let n = |pt: PieceType| popcount(pos.type_bb(pt));
    (n(PieceType::Knight) + n(PieceType::Bishop) + 2 * n(PieceType::Rook) + 4 * n(PieceType::Queen))
        .min(MAX_PHASE)
}

/// Material of colour `c` in centipawns (pawns included).
fn material(pos: &Position, c: Color) -> i32 {
    [PieceType::Pawn, PieceType::Knight, PieceType::Bishop, PieceType::Rook, PieceType::Queen]
        .iter()
        .map(|&pt| PIECE_VALUE[pt.index()] * popcount(pos.pieces(c, pt)))
        .sum()
}

/// Minor pieces of `c` that have left their back rank.
#[inline]
fn developed(pos: &Position, c: Color) -> i32 {
    popcount((pos.pieces(c, PieceType::Knight) | pos.pieces(c, PieceType::Bishop)) & !rel_rank_bb(c, 0))
}

/// The pawn shield of a king of colour `c` on `ksq`: its file and the
/// adjacent files, on the two ranks in front of it.
#[inline]
fn shield(c: Color, ksq: Square) -> Bitboard {
    let f = file_of(ksq) as usize;
    let r = rel_rank(c, ksq) as usize;
    let mut ranks = 0;
    for k in r + 1..(r + 3).min(8) {
        ranks |= rel_rank_bb(c, k);
    }
    (FILES[f] | ADJACENT_FILES[f]) & ranks
}

/// `|2f - 7|`: 1 for the d- and e-file, 7 for the a- and h-file.
#[inline(always)]
fn centrality(f: u8) -> i32 {
    (2 * f as i32 - 7).abs()
}

/// The raw pawn-structure group of the full evaluation, blended by the
/// game phase, from `us`'s point of view (`trade_down`).
fn pawn_edge(pos: &Position, us: Color) -> i32 {
    let t = eval_trace(pos, &EvalParams::full());
    let v = t.groups[Group::PawnStructure.index()].value;
    match us {
        Color::White => v,
        Color::Black => -v,
    }
}

/// The central breaks of `us`: pushes of an own c- to f-pawn by one
/// square onto an empty square from which it attacks an enemy pawn, and
/// captures of an enemy c- to f-pawn by an own c- to f-pawn. Returns the
/// number of such moves (pseudo-legal: pins are not looked at) and their
/// arrival squares.
fn breaks(pos: &Position, us: Color) -> (i32, Bitboard) {
    let them = us.flip();
    let theirs = pos.pieces(them, PieceType::Pawn);
    let occ = pos.occupied();
    let mut n = 0;
    let mut squares = 0;
    for p in bits(pos.pieces(us, PieceType::Pawn) & CENTER_FILES) {
        let stop = square_up(us, p);
        if rel_rank(us, stop) < 7 && occ & bit(stop) == 0 && pawn_attacks(us, stop) & theirs != 0 {
            n += 1;
            squares |= bit(stop);
        }
        let takes = pawn_attacks(us, p) & theirs & CENTER_FILES;
        n += popcount(takes);
        squares |= takes;
    }
    (n, squares)
}

/// Is the enemy pawn on `q` weak for `us` (isolated or backward, and not
/// defended by an enemy pawn)? Returns its weakness score (isolated 2,
/// backward 1, on a file without own pawn 1), or `None`.
fn weakness(pos: &Position, us: Color, q: Square) -> Option<i32> {
    let them = us.flip();
    let ours = pos.pieces(us, PieceType::Pawn);
    let theirs = pos.pieces(them, PieceType::Pawn);
    let f = file_of(q) as usize;
    let neighbours = theirs & ADJACENT_FILES[f];
    let isolated = neighbours == 0;
    let backward = !isolated && neighbours & !FORWARD_RANKS[them.index()][q as usize] == 0 && {
        let stop = square_up(them, q);
        pawn_attacks(them, stop) & ours != 0 || ours & bit(stop) != 0
    };
    let defended = pawn_attacks(us, q) & theirs != 0;
    if !(isolated || backward) || defended {
        return None;
    }
    let half_open = ours & FILES[f] == 0;
    Some(2 * isolated as i32 + backward as i32 + half_open as i32)
}

/// The plan picture of one side in one position (`analyse`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Analysis {
    /// Suitability `S_p` and target of every plan that applies.
    pub suit: [Option<(i32, Target)>; NUM_PLANS],
    /// Arrival squares of the central breaks.
    breaks: Bitboard,
    /// Enemy pawns that are weak.
    weak: Bitboard,
    /// Files without any pawn / without an own pawn but with an enemy one.
    open_files: u8,
    half_files: u8,
    has_rook: bool,
    /// Outpost squares (`outpost`), and the same with the squares an own
    /// knight already holds (a target stays valid while the knight is on
    /// it).
    outposts: Bitboard,
    held_posts: Bitboard,
}

impl Analysis {
    /// When `plan` with `target` still holds in the analysed position: its
    /// target (refreshed for the plans whose target is a king square).
    /// `None` when the plan no longer applies or its target is gone.
    pub fn holds(&self, plan: PlanId, target: Target) -> Option<Target> {
        let applies = self.suit[plan.index()].is_some();
        match (plan, target) {
            (PlanId::CentralBreak, Target::Square(sq)) => {
                (applies && self.breaks & bit(sq) != 0).then_some(target)
            }
            (PlanId::WeakPawn, Target::Square(sq)) => (applies && self.weak & bit(sq) != 0).then_some(target),
            (PlanId::OpenFile, Target::File(f)) => {
                (self.has_rook && (self.open_files | self.half_files) & (1 << f) != 0).then_some(target)
            }
            (PlanId::Outpost, Target::Square(sq)) => (self.held_posts & bit(sq) != 0).then_some(target),
            (PlanId::KingsideAttack, _)
            | (PlanId::QueensideAdvance, _)
            | (PlanId::TradeDown, _)
            | (PlanId::Consolidate, _) => self.suit[plan.index()].map(|(_, t)| t),
            _ => None,
        }
    }
}

/// Which plans apply for `us` in `pos`, with their suitability and target
/// (docs/m3-families.md 8.3). Integer arithmetic only.
pub fn analyse(pos: &Position, us: Color) -> Analysis {
    let them = us.flip();
    let occ = pos.occupied();
    let own = pos.color_bb(us);
    let ours = pos.pieces(us, PieceType::Pawn);
    let theirs = pos.pieces(them, PieceType::Pawn);
    let our_ksq = pos.king_square(us);
    let their_ksq = pos.king_square(them);
    let ph = phase(pos);
    let d = material(pos, us) - material(pos, them);
    let a = attackers_of(pos, us, &NBRQ, king_attacks(their_ksq), occ);
    let aen = attackers_of(pos, them, &NBRQ, king_attacks(our_ksq), occ);
    let mut suit: [Option<(i32, Target)>; NUM_PLANS] = [None; NUM_PLANS];

    // 0. King-side attack: the enemy king on the f- to h-file, own queen.
    if file_of(their_ksq) >= 5 && pos.pieces(us, PieceType::Queen) != 0 && ph >= 10 {
        let storm = popcount(ours & KING_WING & ranks_from(us, 3));
        let mut s = 40 + 10 * a + 8 * storm + (-shelter_value(pos, them, their_ksq)).max(0) / 2;
        if file_of(our_ksq) >= 5 && pos.pieces(them, PieceType::Queen) != 0 {
            s -= 15;
        }
        suit[PlanId::KingsideAttack.index()] = Some((s, Target::Square(their_ksq)));
    }

    // 1. Queen-side advance: a majority on the a- to c-files (or b- against
    // c-pawn).
    let own_q = ours & QUEEN_WING;
    let majority = popcount(own_q) - popcount(theirs & QUEEN_WING);
    if own_q != 0 && (majority >= 1 || (ours & FILES[1] != 0 && theirs & FILES[2] != 0)) {
        let mut s = 30 + 25 * majority.max(0) + 10 * popcount(own_q & ranks_from(us, 3));
        if file_of(their_ksq) <= 2 {
            s -= 20;
        }
        suit[PlanId::QueensideAdvance.index()] = Some((s, Target::QueenWing));
    }

    // 2. Central break.
    let (levers, break_squares) = breaks(pos, us);
    if levers >= 1 {
        let dv = developed(pos, us) - developed(pos, them);
        let uncastled = matches!(file_of(their_ksq), 3 | 4) && castling_rights_of(pos, them) != 0;
        let s = 30 + 20 * levers.min(3) + 15 * dv.max(0) + if uncastled { 20 } else { 0 };
        let target = bits(break_squares)
            .min_by_key(|&sq| (centrality(file_of(sq)), rel_sq(us, sq)))
            .expect("a break square");
        suit[PlanId::CentralBreak.index()] = Some((s, Target::Square(target)));
    }

    // 3. Weak pawn.
    let mut weak = 0;
    let mut best_weak: Option<(i32, Square)> = None;
    for q in bits(theirs) {
        if let Some(w) = weakness(pos, us, q) {
            weak |= bit(q);
            let better = match best_weak {
                None => true,
                Some((bw, bq)) => w > bw || (w == bw && rel_sq(us, q) < rel_sq(us, bq)),
            };
            if better {
                best_weak = Some((w, q));
            }
        }
    }
    if let Some((_, q)) = best_weak {
        let attackers = popcount(pos.attackers_to(q, occ) & own & !pos.pieces(us, PieceType::King));
        let half_open = ours & FILES[file_of(q) as usize] == 0;
        let s = 45 + 10 * attackers + 10 * half_open as i32;
        suit[PlanId::WeakPawn.index()] = Some((s, Target::Square(q)));
    }

    // 4. Open file.
    let rooks = pos.pieces(us, PieceType::Rook);
    let mut open_files = 0u8;
    let mut half_files = 0u8;
    for (f, &mask) in FILES.iter().enumerate() {
        if (ours | theirs) & mask == 0 {
            open_files |= 1 << f;
        } else if ours & mask == 0 {
            half_files |= 1 << f;
        }
    }
    if rooks != 0 && open_files | half_files != 0 {
        let free_open = (0..8).filter(|&f| open_files & (1 << f) != 0 && rooks & FILES[f] == 0).count() as i32;
        let s = 25 + 20 * free_open + 10 * popcount(rooks);
        let file = (0u8..8)
            .filter(|&f| (open_files | half_files) & (1 << f) != 0)
            .min_by_key(|&f| (open_files & (1 << f) == 0, centrality(f), f))
            .expect("an open file");
        suit[PlanId::OpenFile.index()] = Some((s, Target::File(file)));
    }

    // 5. Trade into an endgame: ahead in material (or in pawn structure
    // with fewer pieces left).
    if d >= 150 || (d >= 0 && ph <= 16 && pawn_edge(pos, us) >= 30) {
        let s = 20 + ((d - 100) / 4).min(120) + 10 * (16 - ph.min(16)) / 4;
        suit[PlanId::TradeDown.index()] = Some((s, Target::None));
    }

    // 6. Outpost: own ranks 4 to 6, defended by an own pawn, never to be
    // attacked by an enemy pawn, free of own pieces, an own knight within
    // two knight moves.
    let knights = pos.pieces(us, PieceType::Knight);
    let mut outposts = 0;
    let mut held_posts = 0;
    if knights != 0 {
        let near = knight_spread(knights);
        let reach = near | knight_spread(near) | knights;
        let ranks = rel_rank_bb(us, 3) | rel_rank_bb(us, 4) | rel_rank_bb(us, 5);
        for sq in bits(ranks & reach & (!own | knights)) {
            if pawn_attacks(them, sq) & ours != 0 && ATTACK_SPAN[us.index()][sq as usize] & theirs == 0 {
                held_posts |= bit(sq);
            }
        }
        outposts = held_posts & !own;
    }
    if outposts != 0 {
        let sq = bits(outposts)
            .min_by_key(|&sq| (centrality(file_of(sq)), -(rel_rank(us, sq) as i32), rel_sq(us, sq)))
            .expect("an outpost");
        let s = 50 + if (2..=5).contains(&file_of(sq)) { 10 } else { 0 };
        suit[PlanId::Outpost.index()] = Some((s, Target::Square(sq)));
    }

    // 7. Consolidate: the own king under fire, a bad shelter or a material
    // deficit. The shelter counts only while the enemy queen is on the
    // board (in the endgame the king is not meant to hide).
    let own_shelter =
        if pos.pieces(them, PieceType::Queen) != 0 { shelter_value(pos, us, our_ksq) } else { 0 };
    if aen >= 2 || own_shelter <= -20 || d <= -150 {
        let s = 20 + 15 * aen + (-own_shelter).max(0) / 2 + if d <= -150 { 20 } else { 0 };
        suit[PlanId::Consolidate.index()] = Some((s, Target::Square(our_ksq)));
    }

    Analysis { suit, breaks: break_squares, weak, open_files, half_files, has_rook: rooks != 0, outposts, held_posts }
}

/// Castling rights of colour `c` (bit mask, 0 = none left).
#[inline]
fn castling_rights_of(pos: &Position, c: Color) -> u8 {
    let rights = pos.castling_rights();
    match c {
        Color::White => rights & 0b0011,
        Color::Black => rights & 0b1100,
    }
}

/// The plan term `P` of `plan` with `target` for `us` in `pos`
/// (docs/m3-families.md 8.4), clamped to `PLAN_TERM_CAP`.
pub fn progress(pos: &Position, us: Color, plan: PlanId, target: Target) -> i32 {
    let them = us.flip();
    let occ = pos.occupied();
    let p = match (plan, target) {
        (PlanId::KingsideAttack, _) => {
            let zone = king_attacks(pos.king_square(them));
            let mut attackers = 0;
            let mut hit = pawn_attacks_bb(us, pos.pieces(us, PieceType::Pawn)) & zone;
            for &pt in &NBRQ {
                for sq in bits(pos.pieces(us, pt)) {
                    let att = piece_attacks(pt, us, sq, occ) & zone;
                    if att != 0 {
                        attackers += 1;
                        hit |= att;
                    }
                }
            }
            let mut storm = 0;
            for p in bits(pos.pieces(us, PieceType::Pawn) & KING_WING) {
                storm += 5 * (rel_rank(us, p) as i32 - 1).max(0);
            }
            let majors = popcount((pos.pieces(us, PieceType::Rook) | pos.pieces(us, PieceType::Queen)) & KING_WING);
            6 * attackers + 3 * popcount(hit).min(10) + storm.min(40) + 8 * majors
        }
        (PlanId::QueensideAdvance, _) => {
            let pawns = pos.pieces(us, PieceType::Pawn) & QUEEN_WING;
            let theirs = pos.pieces(them, PieceType::Pawn);
            let mut advance = 0;
            let mut passed = 0;
            for p in bits(pawns) {
                advance += 6 * (rel_rank(us, p) as i32 - 1).max(0);
                if PASSED_MASK[us.index()][p as usize] & theirs == 0 {
                    passed += 1;
                }
            }
            let support = attackers_of(pos, us, &NBRQ, shift_up(us, pawns), occ).min(5);
            advance.min(48) + 20 * passed + 4 * support
        }
        (PlanId::CentralBreak, _) => {
            let theirs = pos.pieces(them, PieceType::Pawn);
            let levers = popcount(pos.pieces(us, PieceType::Pawn) & CENTER_FILES & pawn_attacks_bb(them, theirs));
            let centre = attackers_of(pos, us, &NBRQ, CENTRE4, occ);
            let mut v = 12 * levers + 10 * centre;
            if developed(pos, us) > developed(pos, them) {
                let pawns = pos.type_bb(PieceType::Pawn);
                v += 6 * ((pawns & FILES[3] == 0) as i32 + (pawns & FILES[4] == 0) as i32);
            }
            v
        }
        (PlanId::WeakPawn, Target::Square(sq)) => {
            if pos.pieces(them, PieceType::Pawn) & bit(sq) != 0 {
                let own = pos.color_bb(us);
                let attackers = popcount(pos.attackers_to(sq, occ) & own & !pos.pieces(us, PieceType::King));
                let blockade = own & bit(square_up(them, sq)) != 0;
                10 * attackers + 15 * blockade as i32
            } else {
                30
            }
        }
        (PlanId::OpenFile, Target::File(f)) => {
            let file = FILES[(f & 7) as usize];
            let rooks = pos.pieces(us, PieceType::Rook);
            let queens = pos.pieces(us, PieceType::Queen);
            15 * popcount(rooks & file)
                + 10 * popcount(queens & file)
                + 10 * (popcount((rooks | queens) & file) >= 2) as i32
                + 15 * popcount(rooks & rel_rank_bb(us, 6))
        }
        (PlanId::TradeDown, _) => {
            let ph = phase(pos);
            let mut v = 4 * (MAX_PHASE - ph);
            if ph <= 8 {
                let k = pos.king_square(us);
                let near = bits(CENTRE4).map(|c| distance(k, c)).min().unwrap_or(0);
                v += 3 * (7 - near);
            }
            v
        }
        (PlanId::Outpost, Target::Square(sq)) => {
            let knights = pos.pieces(us, PieceType::Knight);
            25 * (knights & bit(sq) != 0) as i32
                + 8 * popcount(knight_attacks(sq) & knights)
                + 6 * popcount(pawn_attacks(them, sq) & pos.pieces(us, PieceType::Pawn))
        }
        (PlanId::Consolidate, _) => {
            let ksq = pos.king_square(us);
            let zone = king_attacks(ksq);
            let defenders = attackers_of(pos, us, &NBQ, zone, occ);
            let shield_pawns = popcount(pos.pieces(us, PieceType::Pawn) & shield(us, ksq));
            let aen = attackers_of(pos, them, &NBRQ, zone, occ);
            8 * defenders + 6 * shield_pawns - 8 * aen
        }
        _ => 0,
    };
    p.clamp(-PLAN_TERM_CAP, PLAN_TERM_CAP)
}

/// Does the legal move `m` of `pos` fit `plan` with `target` for the side
/// to move (docs/m3-families.md 8.6)? Computed without making the move.
pub fn fits(plan: PlanId, target: Target, pos: &Position, m: Move) -> bool {
    let us = pos.side_to_move();
    let them = us.flip();
    let from = m.from_sq();
    let to = m.to_sq();
    let Some(mover) = pos.piece_type_on(from) else {
        return false;
    };
    let placed = m.promotion().unwrap_or(mover);
    let occ = pos.occupied();
    let occ_after = (occ & !bit(from)) | bit(to);
    // The moved piece attacks `zone` after the move and did not before.
    let gains = |zone: Bitboard| {
        piece_attacks(mover, us, from, occ) & zone == 0 && piece_attacks(placed, us, to, occ_after) & zone != 0
    };
    match (plan, target) {
        (PlanId::KingsideAttack, _) => {
            let ksq = pos.king_square(them);
            if is_piece(placed) && gains(king_attacks(ksq)) {
                return true;
            }
            if mover == PieceType::Pawn && !m.is_capture() && file_of(from) >= 5 {
                return true;
            }
            if matches!(mover, PieceType::Rook | PieceType::Queen)
                && ((file_of(to) >= 5 && file_of(from) < 5) || (rel_rank(us, to) == 2 && rel_rank(us, from) != 2))
            {
                return true;
            }
            m.is_capture() && pos.pieces(them, PieceType::Pawn) & bit(to) & shield(them, ksq) != 0
        }
        (PlanId::QueensideAdvance, _) => {
            if mover == PieceType::Pawn && !m.is_capture() && file_of(from) <= 2 {
                return true;
            }
            let fronts = shift_up(us, pos.pieces(us, PieceType::Pawn) & QUEEN_WING);
            is_piece(mover) && gains(fronts)
        }
        (PlanId::CentralBreak, Target::Square(t)) => {
            if mover == PieceType::Pawn && (2..=5).contains(&file_of(from)) {
                let theirs = pos.pieces(them, PieceType::Pawn);
                if !m.is_capture() && !m.is_promotion() && pawn_attacks(us, to) & theirs != 0 {
                    return true;
                }
                if m.is_en_passant() || (m.is_capture() && theirs & bit(to) != 0) {
                    return true;
                }
            }
            is_piece(mover) && gains(bit(t))
        }
        (PlanId::WeakPawn, Target::Square(t)) => {
            if pos.pieces(them, PieceType::Pawn) & bit(t) == 0 {
                return false;
            }
            if to == t && m.is_capture() {
                return true;
            }
            if to == square_up(them, t) {
                return true;
            }
            mover != PieceType::King && gains(bit(t))
        }
        (PlanId::OpenFile, Target::File(f)) => {
            matches!(mover, PieceType::Rook | PieceType::Queen)
                && file_of(to) == f
                && (file_of(from) != f || rel_rank(us, to) == 6)
        }
        (PlanId::TradeDown, _) => {
            let equal = |a: PieceType, b: PieceType| {
                (SEE_VALUE[a.index()] - SEE_VALUE[b.index()]).abs() <= TRADE_EQUAL_MARGIN
            };
            if m.is_capture() {
                return match pos.piece_type_on(to) {
                    Some(victim) if is_piece(victim) && is_piece(mover) && equal(victim, mover) => {
                        see(pos, m) >= -TRADE_EQUAL_MARGIN
                    }
                    _ => false,
                };
            }
            if m.is_promotion() || !is_piece(mover) {
                return false;
            }
            let new = piece_attacks(mover, us, to, occ_after) & !piece_attacks(mover, us, from, occ) & pos.color_bb(them);
            let offered = bits(new).any(|sq| pos.piece_type_on(sq).is_some_and(|t| is_piece(t) && equal(t, mover)));
            offered && see(pos, m) >= 0
        }
        (PlanId::Outpost, Target::Square(t)) => match mover {
            PieceType::Knight => to == t || knight_distance(to, t) < knight_distance(from, t),
            PieceType::Pawn => pawn_attacks(us, to) & bit(t) != 0 && pawn_attacks(us, from) & bit(t) == 0,
            _ => false,
        },
        (PlanId::Consolidate, _) => {
            let ksq = pos.king_square(us);
            let zone = king_attacks(ksq);
            if matches!(mover, PieceType::Knight | PieceType::Bishop | PieceType::Queen) && gains(zone) {
                return true;
            }
            if mover == PieceType::King {
                return shelter_value(pos, us, to) > shelter_value(pos, us, from);
            }
            if m.is_capture() {
                if let Some(victim) = pos.piece_type_on(to) {
                    return is_piece(victim) && piece_attacks(victim, them, to, occ) & zone != 0;
                }
            }
            false
        }
        _ => false,
    }
}

/// The plan terms of one planner search (`EvalExtra::adjust`): the own
/// plan's progress, minus (family pack level 2 and up) a share of the
/// opponent's, both seen from the planner's colour, which stays fixed for
/// the whole tree.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PlanEval {
    /// The planner's plan and target (`None`: no plan).
    pub plan: Option<(PlanId, Target)>,
    /// The planner's colour.
    pub colour: Color,
    /// Weight of the own term (permille).
    pub permille: i32,
    /// The opponent's plan, target and the weight of its term (permille).
    pub opp: Option<(PlanId, Target, i32)>,
}

impl PlanEval {
    /// No plan terms at all.
    pub const fn none(colour: Color) -> PlanEval {
        PlanEval { plan: None, colour, permille: PLAN_EVAL_PERMILLE, opp: None }
    }

    pub const fn is_empty(&self) -> bool {
        self.plan.is_none() && self.opp.is_none()
    }

    /// The plan terms from the planner's point of view.
    pub fn term(&self, pos: &Position) -> i32 {
        let mut v = 0;
        if let Some((plan, target)) = self.plan {
            v += progress(pos, self.colour, plan, target) * self.permille / 1000;
        }
        if let Some((plan, target, permille)) = self.opp {
            v -= progress(pos, self.colour.flip(), plan, target) * permille / 1000;
        }
        v
    }
}

impl EvalExtra for PlanEval {
    #[inline]
    fn adjust(&self, pos: &Position, white: i32) -> i32 {
        if self.is_empty() || white.abs() >= PLAN_DECIDED_CP {
            return white;
        }
        let v = self.term(pos);
        match self.colour {
            Color::White => white + v,
            Color::Black => white - v,
        }
    }
}

#[cfg(test)]
mod tests;
