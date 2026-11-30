//! Prior probabilities of the moves of an expanded position
//! (docs/m3-families.md 7.6). Computed on the bitboards, without making a
//! move (the bare-king term included, `bare_king_gain`), so they cost no
//! node.
//!
//! ```text
//! raw(m) = capture        : 1000 + see(pos, m) + (see >= 0 ? 200 : 0)
//!          queen promotion: 1600          (a capturing one: the larger of the two)
//!          quiet move     : 500 + pst_gain(m)
//!          under-promotion: 0
//!        + (gives_check ? 400 : 0) + (castling ? 100 : 0)
//! rank r = position by raw, highest first (ties: generation order)
//! prior  = max(1, PRIOR_RANK_W[min(r, 31)] * 1000 / sum of the weights)   (permille)
//! ```
//!
//! `pst_gain` is the change of the piece-square value of the moving piece
//! in the player's evaluation, blended by the game phase (the human
//! family's formula, docs 5.2).
//!
//! `PriorOpts` (reports/m3-decisions.md 4 and 8; league builds use rule 1
//! and the bare-king term, docs 7.19): rule 1 adds to a quiet move the
//! human family's threat and escape terms and the exchange loss
//! `min(0, see)` (docs 5.2); rule 2 (a screening variant that lost) leaves
//! the exchange loss out for checking moves; `bare_king` (the player's
//! bare-king rules, 0: off) adds the change of the bare-king bonus
//! (`human::select::bare_king_gain`). `priors` and `raw_prior` are rule 0.

use crate::eval::endgame::bare_king_bonus;
use crate::eval::{see, EvalParams, Score};
use crate::family::human::select::{bare_king_gain, escape_gain, has_bare_king, phase, threat_gain, PHASE_MAX};
use crate::position::Position;
use crate::types::{Color, Move, PieceType};

/// Weight of the move ranked `r` (0 = best); every rank from 31 on has the
/// last weight.
pub const PRIOR_RANK_W: [u32; 32] = [
    1000, 720, 540, 410, 320, 250, 200, 160, 130, 105, 85, 70, 58, 48, 40, 33, 28, 23, 19, 16, 13, 11, 9,
    8, 7, 6, 5, 4, 4, 3, 3, 2,
];

pub const PRIOR_CAPTURE_BASE: i32 = 1000;
pub const PRIOR_SAFE_CAPTURE: i32 = 200;
pub const PRIOR_QUEEN_PROMOTION: i32 = 1600;
pub const PRIOR_QUIET_BASE: i32 = 500;
pub const PRIOR_UNDER_PROMOTION: i32 = 0;
pub const PRIOR_CHECK: i32 = 400;
pub const PRIOR_CASTLE: i32 = 100;

/// Square `sq` as seen by `us` (White's tables, Black mirrored).
#[inline(always)]
fn relative(us: Color, sq: u8) -> usize {
    match us {
        Color::White => sq as usize,
        Color::Black => (sq ^ 56) as usize,
    }
}

/// Phase-blended change of the moving piece's square value.
pub fn pst_gain(pos: &Position, m: Move, pst: &[[Score; 64]; 6], phase: i32) -> i32 {
    let us = pos.side_to_move();
    let Some(pt) = pos.piece_type_on(m.from_sq()) else {
        return 0;
    };
    let a = pst[pt.index()][relative(us, m.to_sq())];
    let b = pst[pt.index()][relative(us, m.from_sq())];
    let phase = phase.clamp(0, PHASE_MAX);
    ((a.mg - b.mg) * phase + (a.eg - b.eg) * (PHASE_MAX - phase)) / PHASE_MAX
}

/// How priors are computed (league builds: rule `MCTS_PRIOR_RULE` (1) and,
/// for a player who knows rule 4, the bare-king term; `PriorOpts::PLAIN`
/// is rule 0 without it).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PriorOpts {
    /// 0: `raw_prior`; 1: quiet moves also get threat, escape and exchange
    /// terms; 2: as 1, without the exchange loss of a checking move.
    pub rule: u8,
    /// Bare-king rules of the player for the bare-king term (0: off).
    pub bare_king: u32,
}

impl PriorOpts {
    pub const PLAIN: PriorOpts = PriorOpts { rule: 0, bare_king: 0 };
}

/// The raw prior score of the legal move `m`.
pub fn raw_prior(pos: &Position, m: Move, pst: &[[Score; 64]; 6], phase: i32) -> i32 {
    raw_prior_with(pos, m, pst, phase, 0)
}

/// `raw_prior` under prior rule `rule`.
fn raw_prior_with(pos: &Position, m: Move, pst: &[[Score; 64]; 6], phase: i32, rule: u8) -> i32 {
    let promotion = m.promotion();
    let mut raw = if matches!(promotion, Some(p) if p != PieceType::Queen) {
        PRIOR_UNDER_PROMOTION
    } else if m.is_capture() {
        let s = see(pos, m);
        let capture = PRIOR_CAPTURE_BASE + s + if s >= 0 { PRIOR_SAFE_CAPTURE } else { 0 };
        if promotion.is_some() {
            capture.max(PRIOR_QUEEN_PROMOTION)
        } else {
            capture
        }
    } else if promotion.is_some() {
        PRIOR_QUEEN_PROMOTION
    } else if rule == 0 {
        PRIOR_QUIET_BASE + pst_gain(pos, m, pst, phase)
    } else {
        let pt = pos.piece_type_on(m.from_sq()).unwrap_or(PieceType::Pawn);
        let s = see(pos, m);
        // Rule 2: a checking move keeps its rank whatever it leaves en prise.
        let loss = if rule == 2 && pos.gives_check(m) { 0 } else { s.min(0) };
        PRIOR_QUIET_BASE + pst_gain(pos, m, pst, phase) + threat_gain(pos, m, pt, pt) + escape_gain(pos, m, pt, s) + loss
    };
    if pos.gives_check(m) {
        raw += PRIOR_CHECK;
    }
    if m.is_castle() {
        raw += PRIOR_CASTLE;
    }
    raw
}

/// Raw prior of a root move that ends the game in a draw by the rules (at
/// least that of a queen promotion): the root opens it among its first
/// children, so the player's draw value (armageddon, contempt) can choose
/// it. Its value is known after one visit.
pub const PRIOR_ROOT_DRAW_CLAIM: i32 = PRIOR_QUEEN_PROMOTION;

/// The priors (permille) of `n` moves by rank, best first.
pub fn rank_priors(n: usize) -> Vec<u16> {
    let total: u32 = (0..n).map(|r| PRIOR_RANK_W[r.min(31)]).sum();
    (0..n).map(|r| (PRIOR_RANK_W[r.min(31)] * 1000 / total).max(1) as u16).collect()
}

/// The moves of `pos` (all legal, in generation order) with their priors,
/// sorted by prior (ties: generation order).
pub fn priors(pos: &Position, moves: &[Move], eval: &EvalParams, out: &mut Vec<(Move, u16)>) {
    priors_with(pos, moves, eval, PriorOpts::PLAIN, &[], out);
}

/// `priors` under `opts`.
pub fn priors_opt(pos: &Position, moves: &[Move], eval: &EvalParams, opts: PriorOpts, out: &mut Vec<(Move, u16)>) {
    priors_with(pos, moves, eval, opts, &[], out);
}

/// The root's priors: as `priors_opt`, with the raw prior of the moves in
/// `draw_claims` raised to at least `PRIOR_ROOT_DRAW_CLAIM`.
pub fn root_priors(
    pos: &Position,
    moves: &[Move],
    eval: &EvalParams,
    opts: PriorOpts,
    out: &mut Vec<(Move, u16)>,
) {
    let mut p = pos.clone();
    let claims: Vec<Move> = moves
        .iter()
        .copied()
        .filter(|&m| {
            p.make_move(m);
            let no_moves = p.legal_moves().is_empty();
            let draw = (no_moves && !p.in_check())
                || (!no_moves
                    && (p.is_insufficient_material() || p.is_fifty_move_draw() || p.is_search_repetition(1)));
            p.unmake_move();
            draw
        })
        .collect();
    priors_with(pos, moves, eval, opts, &claims, out);
}

fn priors_with(
    pos: &Position,
    moves: &[Move],
    eval: &EvalParams,
    opts: PriorOpts,
    draw_claims: &[Move],
    out: &mut Vec<(Move, u16)>,
) {
    out.clear();
    if moves.is_empty() {
        return;
    }
    let ph = phase(pos);
    // The bare-king term: (attacker, bonus now).
    let mut bare = None;
    if opts.bare_king != 0 && has_bare_king(pos) {
        if let Some((attacker, Some(before))) = bare_king_bonus(pos, opts.bare_king) {
            bare = Some((attacker, before));
        }
    }
    let mut ranked: Vec<(i32, usize)> = moves
        .iter()
        .enumerate()
        .map(|(i, &m)| {
            let mut raw = raw_prior_with(pos, m, &eval.pst, ph, opts.rule);
            if let Some((attacker, before)) = bare {
                if !m.is_capture() && !m.is_promotion() {
                    raw += bare_king_gain(pos, m, opts.bare_king, attacker, before);
                }
            }
            (if draw_claims.contains(&m) { raw.max(PRIOR_ROOT_DRAW_CLAIM) } else { raw }, i)
        })
        .collect();
    // Highest raw first; equal raw: generation order. Total order.
    ranked.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
    let total: u32 = (0..ranked.len()).map(|r| PRIOR_RANK_W[r.min(31)]).sum();
    for (r, &(_, i)) in ranked.iter().enumerate() {
        let p = (PRIOR_RANK_W[r.min(31)] * 1000 / total).max(1);
        out.push((moves[i], p as u16));
    }
}
