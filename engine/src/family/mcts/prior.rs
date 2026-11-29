//! Prior probabilities of the moves of an expanded position
//! (docs/m3-families.md 7.6). Computed on the bitboards, without making a
//! move, so they cost no node.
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

use crate::eval::{see, EvalParams, Score};
use crate::family::human::select::{phase, PHASE_MAX};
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

/// The raw prior score of the legal move `m`.
pub fn raw_prior(pos: &Position, m: Move, pst: &[[Score; 64]; 6], phase: i32) -> i32 {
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
    } else {
        PRIOR_QUIET_BASE + pst_gain(pos, m, pst, phase)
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

/// The moves of `pos` (all legal, in generation order) with their priors,
/// sorted by prior (ties: generation order).
pub fn priors(pos: &Position, moves: &[Move], eval: &EvalParams, out: &mut Vec<(Move, u16)>) {
    priors_with(pos, moves, eval, &[], out);
}

/// The root's priors: as `priors`, with the raw prior of the moves in
/// `draw_claims` raised to at least `PRIOR_ROOT_DRAW_CLAIM`.
pub fn root_priors(pos: &Position, moves: &[Move], eval: &EvalParams, out: &mut Vec<(Move, u16)>) {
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
    priors_with(pos, moves, eval, &claims, out);
}

fn priors_with(pos: &Position, moves: &[Move], eval: &EvalParams, draw_claims: &[Move], out: &mut Vec<(Move, u16)>) {
    out.clear();
    if moves.is_empty() {
        return;
    }
    let ph = phase(pos);
    let mut ranked: Vec<(i32, usize)> = moves
        .iter()
        .enumerate()
        .map(|(i, &m)| {
            let raw = raw_prior(pos, m, &eval.pst, ph);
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
