//! Candidate selection of the human family (Shannon type B): which moves a
//! position looks at, and in what order (docs/m3-families.md, 5.2 and 5.3).
//!
//! Nothing here makes a move: every judgement is computed on the bitboards
//! of the position, so selection costs no node.
//!
//! ```text
//! forced_tac = captures (en passant included) and queen promotions
//! checks     = the other moves that give check, by forced_order
//! forced     = forced_tac + the first HUM_MAX_CHECKS checks
//! quiet_pool = every other move (later checks keep their +90 in `cheap`)
//! candidates = forced + table move + the K best of quiet_pool by `cheap`
//! ```
//!
//! In check every move is a candidate. Ties in `cheap` and `forced_order`
//! go to the move generated first. The root takes every quiet check (the
//! search passes no limit there) and the moves of `root_awareness`.

use crate::attacks::{bishop_attacks, king_attacks, knight_attacks, pawn_attacks, queen_attacks, rook_attacks};
use crate::bitboard::{bit, bits, Bitboard};
use crate::eval::see::SEE_VALUE;
use crate::eval::{see, Score};
use crate::family::alphabeta::ordering::History;
use crate::movegen::{MoveList, MAX_MOVES};
use crate::position::Position;
use crate::types::{Color, Move, PieceType, Square};

/// Quiet checks that are always candidates (the first ones by
/// `forced_order`); the others compete in the quiet pool.
pub const HUM_MAX_CHECKS: usize = 3;
/// The root looks at this many more quiet moves than an inner position.
pub const HUM_ROOT_EXTRA: usize = 2;
/// From this halfmove clock on (the last 20 plies before the fifty-move
/// draw) every root move that resets the clock is a root candidate.
pub const HUM_FIFTY_ALERT_PLIES: u32 = 80;

/// Root moves a human player always looks at besides the candidates of
/// `select` (docs/m3-families.md 5.3, reports/m3-verification.md): moves
/// that end the game in a draw by the rules (threefold repetition, the
/// fifty-move rule without mate, insufficient material), whose value the
/// cheap score does not know (it matters with a draw value, in armageddon
/// and with contempt), and, from `HUM_FIFTY_ALERT_PLIES` on, every move
/// that resets the fifty-move counter (pawn moves; captures are candidates
/// anyway). In `list` order; only moves of `list`.
pub fn root_awareness(pos: &Position, list: &MoveList) -> Vec<Move> {
    let alert = pos.halfmove_clock() >= HUM_FIFTY_ALERT_PLIES;
    let mut out = Vec::new();
    let mut p = pos.clone();
    for &m in list.as_slice() {
        let resets = m.is_capture() || pos.piece_type_on(m.from_sq()) == Some(PieceType::Pawn);
        if alert && resets {
            out.push(m);
            continue;
        }
        p.make_move(m);
        let claim = p.is_insufficient_material()
            || p.is_search_repetition(1)
            || (p.is_fifty_move_draw() && !(p.in_check() && p.legal_moves().is_empty()));
        p.unmake_move();
        if claim {
            out.push(m);
        }
    }
    out
}
/// Largest game phase (knights and bishops 1, rooks 2, queens 4).
pub const PHASE_MAX: i32 = 24;
/// Victim values of `forced_order` (the king is never captured).
pub const VICTIM: [i32; 6] = [100, 320, 330, 500, 900, 0];

/// `cheap` bonuses.
pub const CHEAP_KILLER_1: i32 = 150;
pub const CHEAP_KILLER_2: i32 = 100;
pub const CHEAP_THREAT_MAX: i32 = 150;
pub const CHEAP_CASTLE: i32 = 60;
pub const CHEAP_CHECK: i32 = 90;
pub const CHEAP_UNDER_PROMOTION: i32 = -500;
/// History values are divided by this (history is within +-16384).
pub const CHEAP_HISTORY_DIVISOR: i32 = 64;
/// `forced_order` bonus of a queen promotion.
pub const FORCED_QUEEN_PROMOTION: i32 = 800;

/// Number of quiet candidates K of a vision level: 2 at vision 1, 5 at 10,
/// 8 at 20 (1-2: 2, 3-5: 3, 6-8: 4, 9-12: 5, 13-15: 6, 16-18: 7, 19-20: 8).
pub const fn quiet_candidates(vision: u8) -> usize {
    let v = if vision < 1 {
        1
    } else if vision > 20 {
        20
    } else {
        vision
    } as usize;
    2 + (6 * (v - 1) + 9) / 19
}

/// The game phase of `pos`: knights and bishops 1, rooks 2, queens 4,
/// at most `PHASE_MAX`.
pub fn phase(pos: &Position) -> i32 {
    let minors = (pos.type_bb(PieceType::Knight) | pos.type_bb(PieceType::Bishop)).count_ones() as i32;
    let rooks = pos.type_bb(PieceType::Rook).count_ones() as i32;
    let queens = pos.type_bb(PieceType::Queen).count_ones() as i32;
    (minors + 2 * rooks + 4 * queens).min(PHASE_MAX)
}

/// What `cheap` needs besides the position and the move.
pub struct CheapCtx<'a> {
    /// Piece-square tables of the player's evaluation (`EvalParams`).
    pub pst: &'a [[Score; 64]; 6],
    /// `phase(pos)`.
    pub phase: i32,
    pub history: &'a History,
    /// Killer moves of the ply (`Move::NULL` when empty).
    pub killers: [Move; 2],
}

/// Squares a piece of type `pt` and colour `us` on `sq` attacks.
#[inline]
fn attacks_of(pt: PieceType, us: Color, sq: Square, occ: Bitboard) -> Bitboard {
    match pt {
        PieceType::Pawn => pawn_attacks(us, sq),
        PieceType::Knight => knight_attacks(sq),
        PieceType::Bishop => bishop_attacks(sq, occ),
        PieceType::Rook => rook_attacks(sq, occ),
        PieceType::Queen => queen_attacks(sq, occ),
        PieceType::King => king_attacks(sq),
    }
}

/// Square `sq` as seen by `us` (White's tables, Black mirrored).
#[inline(always)]
fn relative(us: Color, sq: Square) -> usize {
    match us {
        Color::White => sq as usize,
        Color::Black => (sq ^ 56) as usize,
    }
}

/// The opposing pieces (king excluded) the move newly attacks from its
/// destination, when one of them is undefended or worth more than the
/// moving piece: `min(150, (v - value(P) / 2) / 4)` for the most valuable
/// such victim `v`, never below 0.
fn threat_gain(pos: &Position, m: Move, pt: PieceType, landing: PieceType) -> i32 {
    let us = pos.side_to_move();
    let them = us.flip();
    let from = m.from_sq();
    let to = m.to_sq();
    let occ = pos.occupied();
    let occ_after = (occ & !bit(from)) | bit(to);
    let before = attacks_of(pt, us, from, occ);
    let after = attacks_of(landing, us, to, occ_after);
    let targets = pos.color_bb(them) & !pos.pieces(them, PieceType::King);
    let newly = after & !before & targets;
    if newly == 0 {
        return 0;
    }
    let mover = SEE_VALUE[landing.index()];
    let mut top = 0;
    for sq in bits(newly) {
        let Some(victim) = pos.piece_type_on(sq) else {
            continue;
        };
        let v = SEE_VALUE[victim.index()];
        if v <= top {
            continue;
        }
        let defended = pos.attackers_to(sq, occ_after) & pos.color_bb(them) != 0;
        if !defended || v > mover {
            top = v;
        }
    }
    if top == 0 {
        return 0;
    }
    ((top - mover / 2) / 4).clamp(0, CHEAP_THREAT_MAX)
}

/// Half the moving piece's value when it stands attacked by a cheaper
/// piece (or attacked and undefended) and its destination is safe by the
/// exchange evaluation; else 0.
fn escape_gain(pos: &Position, m: Move, pt: PieceType, see_value: i32) -> i32 {
    if pt == PieceType::King || see_value < 0 {
        return 0;
    }
    let us = pos.side_to_move();
    let them = us.flip();
    let from = m.from_sq();
    let occ = pos.occupied();
    let attackers = pos.attackers_to(from, occ);
    let theirs = attackers & pos.color_bb(them);
    if theirs == 0 {
        return 0;
    }
    let value = SEE_VALUE[pt.index()];
    let cheaper = PieceType::ALL
        .iter()
        .any(|&a| SEE_VALUE[a.index()] < value && theirs & pos.type_bb(a) != 0);
    let defended = attackers & pos.color_bb(us) != 0;
    if cheaper || !defended {
        value / 2
    } else {
        0
    }
}

/// The cheap score of a legal non-forced move `m` (docs 5.2). `gives_check`
/// and `see_value` are `pos.gives_check(m)` and `see(pos, m)`.
pub fn cheap(pos: &Position, m: Move, ctx: &CheapCtx<'_>, gives_check: bool, see_value: i32) -> i32 {
    let us = pos.side_to_move();
    let from = m.from_sq();
    let to = m.to_sq();
    let Some(pt) = pos.piece_type_on(from) else {
        return 0;
    };
    let landing = m.promotion().unwrap_or(pt);
    let a = ctx.pst[pt.index()][relative(us, to)];
    let b = ctx.pst[pt.index()][relative(us, from)];
    let phase = ctx.phase.clamp(0, PHASE_MAX);
    let mut score = ((a.mg - b.mg) * phase + (a.eg - b.eg) * (PHASE_MAX - phase)) / PHASE_MAX;
    score += ctx.history.get(us, m) / CHEAP_HISTORY_DIVISOR;
    if m == ctx.killers[0] {
        score += CHEAP_KILLER_1;
    } else if m == ctx.killers[1] {
        score += CHEAP_KILLER_2;
    }
    score += threat_gain(pos, m, pt, landing);
    score += escape_gain(pos, m, pt, see_value);
    score += see_value.min(0);
    if m.is_castle() {
        score += CHEAP_CASTLE;
    }
    if gives_check {
        score += CHEAP_CHECK;
    }
    if matches!(m.promotion(), Some(p) if p != PieceType::Queen) {
        score += CHEAP_UNDER_PROMOTION;
    }
    score
}

/// Ordering value of a forced move (capture, queen promotion or one of the
/// first checks): `see + VICTIM / 8 + 800 (queen promotion) + 90 (check)`.
pub fn forced_order(pos: &Position, m: Move, see_value: i32, gives_check: bool) -> i32 {
    let victim = if m.is_en_passant() {
        Some(PieceType::Pawn)
    } else if m.is_capture() {
        pos.piece_type_on(m.to_sq())
    } else {
        None
    };
    let mut v = see_value + victim.map_or(0, |p| VICTIM[p.index()] / 8);
    if m.promotion() == Some(PieceType::Queen) {
        v += FORCED_QUEEN_PROMOTION;
    }
    if gives_check {
        v += CHEAP_CHECK;
    }
    v
}

/// A capture (en passant included) or a queen promotion.
#[inline]
pub fn is_forced_tactic(m: Move) -> bool {
    m.is_capture() || m.promotion() == Some(PieceType::Queen)
}

/// Where a move stands in the search order of a node.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Tag {
    /// The transposition-table move (searched first).
    Table,
    /// A forced move that does not lose material (`see >= 0`).
    Good,
    /// A quiet candidate.
    Quiet,
    /// A forced move that loses material (`see < 0`), searched last.
    Bad,
    /// Not a candidate: a quiet move only the mate guard and the pack's
    /// re-look ever search.
    Dropped,
}

/// The moves of one position in search order: `moves[..main]` are the
/// candidates (table move, good forced moves by `forced_order`, quiet
/// candidates by `cheap`, bad forced moves by `see`), `moves[main..len]`
/// the dropped quiet moves by `cheap`.
#[derive(Clone)]
pub struct Selection {
    pub moves: [Move; MAX_MOVES],
    pub tags: [Tag; MAX_MOVES],
    pub len: usize,
    pub main: usize,
}

impl Selection {
    pub fn candidates(&self) -> &[Move] {
        &self.moves[..self.main]
    }

    pub fn dropped(&self) -> &[Move] {
        &self.moves[self.main..self.len]
    }
}

/// Stable insertion sort of `idx` by `key` descending (ties keep the order
/// of `idx`, i.e. generation order).
fn sort_desc(idx: &mut [u8], key: &[i32; MAX_MOVES]) {
    for i in 1..idx.len() {
        let cur = idx[i];
        let k = key[cur as usize];
        let mut j = i;
        while j > 0 && key[idx[j - 1] as usize] < k {
            idx[j] = idx[j - 1];
            j -= 1;
        }
        idx[j] = cur;
    }
}

/// How many moves of a position are candidates.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Width {
    /// Quiet candidates (K).
    pub k: usize,
    /// Quiet checks that are always candidates (`HUM_MAX_CHECKS`; tests
    /// lift the limit to see what it saves).
    pub max_checks: usize,
    /// Every move is a candidate (in check, or a position the pack's check
    /// reads in full).
    pub all: bool,
}

/// Chooses the candidates of `pos` among its legal moves `list`.
/// `tt_move` (`Move::NULL` when none) is always a candidate.
pub fn select(pos: &Position, list: &MoveList, ctx: &CheapCtx<'_>, width: Width, tt_move: Move) -> Selection {
    let Width { k, max_checks, all } = width;
    let n = list.len().min(MAX_MOVES);
    let moves = list.as_slice();
    let mut see_v = [0i32; MAX_MOVES];
    let mut order_key = [0i32; MAX_MOVES];
    let mut forced: [u8; MAX_MOVES] = [0; MAX_MOVES];
    let mut checks: [u8; MAX_MOVES] = [0; MAX_MOVES];
    let mut pool: [u8; MAX_MOVES] = [0; MAX_MOVES];
    let (mut nf, mut nc, mut np) = (0usize, 0usize, 0usize);
    let mut gc = [false; MAX_MOVES];
    for (i, &m) in moves.iter().enumerate().take(n) {
        gc[i] = pos.gives_check(m);
        see_v[i] = see(pos, m);
        if is_forced_tactic(m) {
            order_key[i] = forced_order(pos, m, see_v[i], gc[i]);
            forced[nf] = i as u8;
            nf += 1;
        } else if gc[i] {
            order_key[i] = forced_order(pos, m, see_v[i], true);
            checks[nc] = i as u8;
            nc += 1;
        } else {
            pool[np] = i as u8;
            np += 1;
        }
    }
    // The first quiet checks join the forced moves, the rest the pool.
    sort_desc(&mut checks[..nc], &order_key);
    for &c in &checks[..nc.min(max_checks)] {
        forced[nf] = c;
        nf += 1;
    }
    for &c in &checks[nc.min(max_checks)..nc] {
        pool[np] = c;
        np += 1;
    }
    // The pool is ranked by the cheap score (ties: generation order).
    pool[..np].sort_unstable();
    let mut cheap_key = [0i32; MAX_MOVES];
    for &p in &pool[..np] {
        let i = p as usize;
        cheap_key[i] = cheap(pos, moves[i], ctx, gc[i], see_v[i]);
    }
    sort_desc(&mut pool[..np], &cheap_key);
    // Forced moves: the good ones by forced_order, then the bad by SEE.
    forced[..nf].sort_unstable();
    let mut good: [u8; MAX_MOVES] = [0; MAX_MOVES];
    let mut bad: [u8; MAX_MOVES] = [0; MAX_MOVES];
    let (mut ng, mut nb) = (0usize, 0usize);
    for &f in &forced[..nf] {
        if see_v[f as usize] >= 0 {
            good[ng] = f;
            ng += 1;
        } else {
            bad[nb] = f;
            nb += 1;
        }
    }
    sort_desc(&mut good[..ng], &order_key);
    sort_desc(&mut bad[..nb], &see_v);

    let mut sel = Selection { moves: [Move::NULL; MAX_MOVES], tags: [Tag::Dropped; MAX_MOVES], len: 0, main: 0 };
    let push = |sel: &mut Selection, m: Move, tag: Tag| {
        sel.moves[sel.len] = m;
        sel.tags[sel.len] = tag;
        sel.len += 1;
    };
    let tt = if !tt_move.is_null() && moves[..n].contains(&tt_move) { tt_move } else { Move::NULL };
    if !tt.is_null() {
        push(&mut sel, tt, Tag::Table);
    }
    for &g in &good[..ng] {
        if moves[g as usize] != tt {
            push(&mut sel, moves[g as usize], Tag::Good);
        }
    }
    let quiet_count = if all { np } else { k.min(np) };
    for &q in &pool[..quiet_count] {
        if moves[q as usize] != tt {
            push(&mut sel, moves[q as usize], Tag::Quiet);
        }
    }
    for &b in &bad[..nb] {
        if moves[b as usize] != tt {
            push(&mut sel, moves[b as usize], Tag::Bad);
        }
    }
    sel.main = sel.len;
    for &q in &pool[quiet_count..np] {
        if moves[q as usize] != tt {
            push(&mut sel, moves[q as usize], Tag::Dropped);
        }
    }
    sel
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::eval::EvalParams;
    use crate::movegen::generate_legal;

    fn legal(pos: &Position) -> MoveList {
        let mut list = MoveList::new();
        generate_legal(pos, &mut list);
        list
    }

    fn select_in(fen: &str, k: usize, tt: &str) -> (Position, Selection) {
        let pos = Position::from_fen(fen).unwrap();
        let eval = EvalParams::standard();
        let history = History::new();
        let ctx = CheapCtx { pst: &eval.pst, phase: phase(&pos), history: &history, killers: [Move::NULL; 2] };
        let tt_move = if tt.is_empty() { Move::NULL } else { pos.parse_uci_move(tt).unwrap() };
        let list = legal(&pos);
        let sel = select(&pos, &list, &ctx, Width { k, max_checks: HUM_MAX_CHECKS, all: pos.in_check() }, tt_move);
        (pos, sel)
    }

    fn names(moves: &[Move]) -> Vec<String> {
        moves.iter().map(|m| m.to_uci()).collect()
    }

    #[test]
    fn quiet_candidates_follow_vision() {
        assert_eq!(quiet_candidates(1), 2);
        assert_eq!(quiet_candidates(10), 5);
        assert_eq!(quiet_candidates(20), 8);
        let expected = [2, 2, 3, 3, 3, 4, 4, 4, 5, 5, 5, 5, 6, 6, 6, 7, 7, 7, 8, 8];
        for v in 1..=20u8 {
            assert_eq!(quiet_candidates(v), expected[v as usize - 1], "vision {v}");
            if v > 1 {
                assert!(quiet_candidates(v) >= quiet_candidates(v - 1));
            }
        }
        assert_eq!(quiet_candidates(0), 2);
        assert_eq!(quiet_candidates(99), 8);
    }

    #[test]
    fn every_move_lands_exactly_once() {
        for fen in [
            crate::START_FEN,
            "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
            "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11",
            "8/2P5/8/8/8/5k2/8/R3K2R w KQ - 0 1",
        ] {
            for k in [2usize, 5, 8, 50] {
                let (pos, sel) = select_in(fen, k, "");
                let mut all = names(&sel.moves[..sel.len]);
                all.sort();
                let mut expect = names(legal(&pos).as_slice());
                expect.sort();
                assert_eq!(all, expect, "{fen} k {k}");
            }
        }
    }

    #[test]
    fn captures_promotions_and_the_table_move_are_always_candidates() {
        // Kiwipete: many captures; K = 2 leaves only two quiet moves.
        let fen = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";
        let (pos, sel) = select_in(fen, 2, "a2a3");
        let cands = sel.candidates();
        assert_eq!(cands[0].to_uci(), "a2a3", "table move first");
        for &m in legal(&pos).as_slice() {
            if m.is_capture() {
                assert!(cands.contains(&m), "capture {m} missing");
            }
        }
        let quiet = sel.tags[..sel.main].iter().filter(|&&t| t == Tag::Quiet).count();
        assert_eq!(quiet, 2);
        // Queen promotions are forced; under-promotions are not.
        let (pos, sel) = select_in("8/2P5/8/8/8/5k2/8/R3K2R w KQ - 0 1", 2, "");
        let q = pos.parse_uci_move("c7c8q").unwrap();
        assert!(sel.candidates().contains(&q));
        let n = pos.parse_uci_move("c7c8n").unwrap();
        assert!(sel.dropped().contains(&n), "{:?}", names(sel.candidates()));
    }

    #[test]
    fn the_first_three_checks_are_forced_and_the_rest_compete() {
        // A queen and a rook with many checks against a lone king.
        let fen = "6k1/8/8/8/8/8/1Q6/1R4K1 w - - 0 1";
        let (pos, sel) = select_in(fen, 2, "");
        let checks: Vec<Move> = legal(&pos).iter().copied().filter(|&m| pos.gives_check(m)).collect();
        assert!(checks.len() > HUM_MAX_CHECKS + 2, "{}", checks.len());
        let forced_checks = sel.tags[..sel.main]
            .iter()
            .zip(&sel.moves[..sel.main])
            .filter(|(t, m)| matches!(t, Tag::Good | Tag::Bad) && pos.gives_check(**m))
            .count();
        assert_eq!(forced_checks, HUM_MAX_CHECKS);
        // Checks beyond the first three may still be quiet candidates or be
        // dropped; the quiet candidates are exactly K.
        let quiet = sel.tags[..sel.main].iter().filter(|&&t| t == Tag::Quiet).count();
        assert_eq!(quiet, 2);
        // A discovered check is a check too.
        let disc = Position::from_fen("4k3/8/8/8/4N3/8/8/4R1K1 w - - 0 1").unwrap();
        let (_, sel) = select_in("4k3/8/8/8/4N3/8/8/4R1K1 w - - 0 1", 2, "");
        let discovered = disc.parse_uci_move("e4f6").unwrap();
        assert!(disc.gives_check(discovered));
        let forced: Vec<Move> = (0..sel.main).filter(|&i| sel.tags[i] != Tag::Quiet).map(|i| sel.moves[i]).collect();
        assert_eq!(forced.len(), HUM_MAX_CHECKS, "{:?}", names(&forced));
        assert!(forced.iter().all(|&m| disc.gives_check(m)));
    }

    #[test]
    fn in_check_every_reply_is_a_candidate() {
        let (pos, sel) = select_in("4k3/8/8/8/8/8/3q4/4K3 w - - 0 1", 2, "");
        assert!(pos.in_check());
        assert_eq!(sel.main, sel.len);
        assert_eq!(sel.len, legal(&pos).len());
    }

    #[test]
    fn selection_is_pure_and_ties_keep_generation_order() {
        let fen = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
        let (pos, a) = select_in(fen, 5, "");
        let key = pos.key();
        let (_, b) = select_in(fen, 5, "");
        assert_eq!(names(&a.moves[..a.len]), names(&b.moves[..b.len]));
        assert_eq!(pos.key(), key);
        // Ties: two quiet moves with the same cheap score stay in
        // generation order (a lone king's symmetric steps).
        let p = Position::from_fen("8/8/8/3k4/8/8/8/K7 w - - 0 1").unwrap();
        let eval = EvalParams::standard();
        let history = History::new();
        let ctx = CheapCtx { pst: &eval.pst, phase: phase(&p), history: &history, killers: [Move::NULL; 2] };
        let list = legal(&p);
        let sel = select(&p, &list, &ctx, Width { k: 10, max_checks: HUM_MAX_CHECKS, all: false }, Move::NULL);
        let scores: Vec<i32> = sel.candidates().iter().map(|&m| cheap(&p, m, &ctx, false, see(&p, m))).collect();
        for w in 0..scores.len().saturating_sub(1) {
            assert!(scores[w] >= scores[w + 1]);
            if scores[w] == scores[w + 1] {
                let gen = |m: Move| list.iter().position(|&x| x == m).unwrap();
                assert!(gen(sel.moves[w]) < gen(sel.moves[w + 1]));
            }
        }
    }

    #[test]
    fn cheap_score_terms() {
        let eval = EvalParams::standard();
        let history = History::new();
        // A knight that can move away from a pawn attack to a safe square
        // gets half its value.
        let pos = Position::from_fen("4k3/8/8/3p4/4N3/8/8/4K3 w - - 0 1").unwrap();
        let attacked = Position::from_fen("4k3/8/5p2/8/4N3/8/8/4K3 w - - 0 1").unwrap();
        let ctx = |p: &Position| CheapCtx { pst: &eval.pst, phase: phase(p), history: &history, killers: [Move::NULL; 2] };
        let flee = |p: &Position| {
            let m = p.parse_uci_move("e4c3").unwrap();
            cheap(p, m, &ctx(p), p.gives_check(m), see(p, m))
        };
        // The d5 pawn attacks the knight on e4; f6 does not.
        assert!(flee(&pos) >= 100, "{}", flee(&pos));
        assert!(flee(&pos) > flee(&attacked) + 100);
        // Killers and history move a quiet move up.
        let quiet = Position::from_fen(crate::START_FEN).unwrap();
        let m = quiet.parse_uci_move("a2a3").unwrap();
        let base = cheap(&quiet, m, &ctx(&quiet), false, 0);
        let killer = CheapCtx { killers: [m, Move::NULL], ..ctx(&quiet) };
        assert_eq!(cheap(&quiet, m, &killer, false, 0), base + CHEAP_KILLER_1);
        let second = CheapCtx { killers: [Move::NULL, m], ..ctx(&quiet) };
        assert_eq!(cheap(&quiet, m, &second, false, 0), base + CHEAP_KILLER_2);
        let mut boosted_history = History::new();
        boosted_history.resize(crate::family::alphabeta::params::HISTORY_FULL_SLOTS);
        boosted_history.update(Color::White, m, 16_384);
        let boosted_ctx = CheapCtx { history: &boosted_history, ..ctx(&quiet) };
        let boosted = cheap(&quiet, m, &boosted_ctx, false, 0);
        assert_eq!(boosted, base + boosted_history.get(Color::White, m) / CHEAP_HISTORY_DIVISOR);
        // A threat on an undefended piece.
        let threat = Position::from_fen("4k3/8/8/1r6/8/8/8/1N2K3 w - - 0 1").unwrap();
        let hit = threat.parse_uci_move("b1c3").unwrap();
        let none = threat.parse_uci_move("b1d2").unwrap();
        assert_eq!(threat_gain(&threat, hit, PieceType::Knight, PieceType::Knight), (500 - 160) / 4);
        assert_eq!(threat_gain(&threat, none, PieceType::Knight, PieceType::Knight), 0);
    }

    #[test]
    fn forced_order_values() {
        let pos = Position::from_fen("4k3/8/8/3q4/4P3/8/8/4K3 w - - 0 1").unwrap();
        let m = pos.parse_uci_move("e4d5").unwrap();
        assert_eq!(forced_order(&pos, m, see(&pos, m), pos.gives_check(m)), 900 + 900 / 8);
        let promo = Position::from_fen("8/2P5/8/8/8/5k2/8/4K3 w - - 0 1").unwrap();
        let q = promo.parse_uci_move("c7c8q").unwrap();
        assert_eq!(forced_order(&promo, q, see(&promo, q), promo.gives_check(q)), see(&promo, q) + 800);
    }
}
