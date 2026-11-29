//! The family pack of the alpha-beta family: the search of an awakened
//! talent with `talent.pack_level >= 1`.
//!
//! The pack replaces the two tree functions of the normal search
//! (`negamax`, `quiescence`) by `pack_negamax` and `pack_quiescence`. They
//! do everything the normal ones do, in the same way (same node accounting,
//! same draw and mate handling, same vision limit, same noise), and add the
//! features `params::PackFeatures` switches on:
//!
//! * level 1: static exchange evaluation (captures that lose material are
//!   skipped in the quiescence search and ordered behind the quiet moves),
//!   delta pruning;
//! * level 2: reverse futility pruning, futility pruning, internal
//!   iterative reduction;
//! * level 3: counter moves and continuation history, late move pruning,
//!   SEE pruning near the horizon, the "improving" flag, a steeper
//!   reduction table adjusted by history, a deeper null-move reduction,
//!   singular extensions (with multi-cut and negative extensions), ProbCut,
//!   razoring.
//!
//! With `pack_level` 0 nothing in this file runs: the root dispatches to
//! the normal functions, which do not know about the pack.
//!
//! Everything here uses integers only and reads no clock.

use crate::eval::see::{see, SEE_VALUE};
use crate::family::baseline::QS_FULL_PLIES;
use crate::family::{MATE_BOUND, MATE_SCORE, MAX_PLY};
use crate::movegen::{generate_legal, generate_noisy, MoveList, MAX_MOVES};
use crate::types::{Color, Move, PieceType, Square, NO_SQUARE};

use super::super::ordering::{
    mvv_lva, pick_next, piece_to, score_noisy, NO_PIECE_TO, SCORE_BAD_CAPTURE, SCORE_CAPTURE,
    SCORE_COUNTER_MOVE, SCORE_KILLER, SCORE_TT_MOVE, SCORE_UNDER_PROMOTION,
};
use crate::family::common::tt::{score_from_tt, score_to_tt, Bound};
use super::{
    lmr_reduction, lmr_reduction_deep, Searcher, INFINITY, LMR_MIN_DEPTH, LMR_MIN_MOVES,
    MAX_QUIETS_TRACKED, NULL_DEEP_DEPTH, NULL_MIN_DEPTH, NULL_REDUCTION,
};

/// "No static evaluation" (the side to move is in check).
pub(crate) const EVAL_NONE: i32 = INFINITY + 1;

/// Reverse futility pruning: up to this depth, with this margin per ply.
const RFP_MAX_DEPTH: i32 = 7;
const RFP_MARGIN: i32 = 80;
/// Futility pruning of quiet moves: `base + per_depth * reduced depth`.
const FUTILITY_MAX_DEPTH: i32 = 6;
const FUTILITY_BASE: i32 = 100;
const FUTILITY_PER_DEPTH: i32 = 90;
/// Late move pruning: up to this depth, after `(3 + depth^2) / 2` quiet
/// moves (twice as many while the position is improving).
const LMP_MAX_DEPTH: i32 = 7;
/// SEE pruning: quiet moves that lose more than `margin * reduced depth`,
/// captures that lose more than `margin * depth`.
const SEE_PRUNE_MAX_DEPTH: i32 = 7;
const SEE_QUIET_MARGIN: i32 = 60;
const SEE_CAPTURE_MARGIN: i32 = 100;
/// Delta pruning in the quiescence search.
const DELTA_MARGIN: i32 = 200;
/// From this value of the fifty-move counter on the evaluation of a player
/// who knows the rule fades (`eval::endgame`, rule 9), so a capture, which
/// resets the counter, is worth more than the captured piece.
const DELTA_FIFTY_START: i32 = 16;
/// Static evaluations of at least this size (either way) mean that the game
/// is decided. The pruning rules that trust the static evaluation (reverse
/// futility, futility and late move pruning) are switched off there: in a
/// won position they cut exactly the quiet moves a short forced mate
/// consists of, and nothing is gained by searching a decided position
/// deeper instead.
const DECIDED_EVAL: i32 = 1000;
/// Razoring: up to this depth, with this margin per ply.
const RAZOR_MAX_DEPTH: i32 = 3;
const RAZOR_MARGIN: i32 = 250;
/// ProbCut: from this depth on, `beta + margin`, searched 4 plies shallower.
const PROBCUT_MIN_DEPTH: i32 = 5;
const PROBCUT_MARGIN: i32 = 180;
const PROBCUT_REDUCTION: i32 = 4;
/// Singular extensions: from this depth on; the table entry may be this
/// many plies shallower; the margin is `per_depth * depth`.
const SINGULAR_MIN_DEPTH: i32 = 6;
const SINGULAR_TT_SLACK: i32 = 3;
const SINGULAR_MARGIN_PER_DEPTH: i32 = 2;
/// Internal iterative reduction from this depth on.
const IIR_MIN_DEPTH: i32 = 4;
/// History-adjusted reductions: one ply per this much history.
const HISTORY_LMR_DIVISOR: i32 = 8000;

/// What the pack remembers per ply of the current line.
#[derive(Clone, Copy)]
pub(crate) struct Frame {
    /// Static evaluation of the node (`EVAL_NONE` in check).
    pub(crate) static_eval: i32,
    /// Move left out of the search of this node (singular extensions).
    pub(crate) excluded: Move,
    /// (piece, destination) index of the move made from this node
    /// (`NO_PIECE_TO` for a null move).
    pub(crate) cont: usize,
}

impl Frame {
    pub(crate) const EMPTY: Frame =
        Frame { static_eval: EVAL_NONE, excluded: Move::NULL, cont: NO_PIECE_TO };
}

impl<'a> Searcher<'a> {
    /// The quiescence search of the pack: the normal one plus delta pruning
    /// and the skipping of captures that lose material.
    pub(super) fn pack_quiescence(
        &mut self,
        ply: usize,
        qply: u32,
        last_to: Square,
        mut alpha: i32,
        beta: i32,
    ) -> i32 {
        if self.stopped() {
            return 0;
        }
        self.pv_len[ply] = 0;
        if self.pos.is_insufficient_material() {
            return self.draw_value();
        }
        if ply >= MAX_PLY - 1 {
            return self.static_eval();
        }

        let in_check = self.pos.in_check();
        let fifty = self.pos.is_fifty_move_draw();
        let mut list = MoveList::new();
        let mut best;
        let mut stand_pat = -INFINITY;
        if in_check {
            generate_legal(&self.pos, &mut list);
            if list.is_empty() {
                return -MATE_SCORE + ply as i32;
            }
            if fifty {
                return self.draw_value();
            }
            best = -INFINITY;
        } else if fifty {
            return self.draw_value();
        } else {
            best = self.static_eval();
            stand_pat = best;
            if best >= beta {
                return best;
            }
            if best > alpha {
                alpha = best;
            }
            generate_noisy(&self.pos, &mut list);
        }
        let mut scores = [0i32; MAX_MOVES];
        score_noisy(&self.pos, &list, &mut scores);

        let pack = self.pack;
        let recaptures_only = qply >= QS_FULL_PLIES;
        // Delta pruning assumes that a capture changes the evaluation by
        // about the value of the captured piece. Two cases break that
        // assumption by far more than the margin and are left alone:
        // * the capture takes the opponent's last piece (the bare-king
        //   mating bonuses, an unstoppable passed pawn or the exact
        //   king-and-pawn result may then replace the evaluation);
        // * the fifty-move counter is running: a capture resets it and
        //   with it the fading of a favourable evaluation.
        let mut delta_margin = DELTA_MARGIN;
        let mut last_piece_left = false;
        if pack.qs_delta && !in_check {
            let them = self.pos.side_to_move().flip();
            let pawns_and_king =
                self.pos.pieces(them, PieceType::Pawn) | self.pos.pieces(them, PieceType::King);
            let pieces = self.pos.color_bb(them) & !pawns_and_king;
            last_piece_left = pieces != 0 && pieces & (pieces - 1) == 0;
            let clock = (self.pos.halfmove_clock() as i32).min(99);
            if clock > DELTA_FIFTY_START && stand_pat > 0 {
                delta_margin += stand_pat * (clock - DELTA_FIFTY_START) / (100 - clock);
            }
        }
        for i in 0..list.len() {
            let m = pick_next(&mut list, &mut scores, i);
            if !in_check {
                if matches!(m.promotion(), Some(p) if p != PieceType::Queen) {
                    continue;
                }
                if recaptures_only && m.to_sq() != last_to {
                    continue;
                }
                if pack.qs_delta && !m.is_promotion() {
                    let victim = if m.is_en_passant() {
                        PieceType::Pawn
                    } else {
                        self.pos.piece_type_on(m.to_sq()).unwrap_or(PieceType::Pawn)
                    };
                    let takes_last_piece = last_piece_left && victim != PieceType::Pawn;
                    if !takes_last_piece
                        && stand_pat + SEE_VALUE[victim.index()] + delta_margin <= alpha
                    {
                        continue;
                    }
                }
                if pack.qs_see && see(&self.pos, m) < 0 {
                    continue;
                }
            }
            if !self.may_enter_node() {
                return 0;
            }
            self.pos.make_move(m);
            self.qnodes += 1;
            self.count_node();
            let score = -self.pack_quiescence(ply + 1, qply + 1, m.to_sq(), -beta, -alpha);
            self.pos.unmake_move();
            if self.stopped() {
                return 0;
            }
            if score > best {
                best = score;
                if score > alpha {
                    alpha = score;
                    if alpha >= beta {
                        break;
                    }
                }
            }
        }
        best
    }

    /// Ordering values of the pack: like the normal ordering, plus losing
    /// captures behind the quiet moves, the counter move behind the
    /// killers and continuation history for the quiet moves.
    #[allow(clippy::too_many_arguments)]
    fn pack_score_moves(
        &self,
        list: &MoveList,
        scores: &mut [i32; MAX_MOVES],
        tt_move: Move,
        killers: [Move; 2],
        counter: Move,
        prev1: usize,
        prev2: usize,
    ) {
        let pack = self.pack;
        let side = self.pos.side_to_move();
        let killer_slots = self.params.killer_slots;
        for (i, &m) in list.iter().enumerate() {
            scores[i] = if m == tt_move {
                SCORE_TT_MOVE
            } else if let Some(promo) = m.promotion() {
                if promo == PieceType::Queen {
                    let capture = if m.is_capture() { mvv_lva(&self.pos, m) } else { 0 };
                    SCORE_CAPTURE + 20_000 + capture
                } else {
                    SCORE_UNDER_PROMOTION
                }
            } else if m.is_capture() {
                let value = mvv_lva(&self.pos, m);
                if pack.see_ordering && see(&self.pos, m) < 0 {
                    SCORE_BAD_CAPTURE + value
                } else {
                    SCORE_CAPTURE + value
                }
            } else if m == killers[0] {
                SCORE_KILLER
            } else if killer_slots >= 2 && m == killers[1] {
                SCORE_KILLER - 1
            } else if pack.counter_moves && m == counter {
                SCORE_COUNTER_MOVE
            } else {
                let mut h = self.history.get(side, m);
                if pack.cont_history {
                    let piece = self.pos.piece_type_on(m.from_sq()).unwrap_or(PieceType::Pawn);
                    let cur = piece_to(side, piece, m.to_sq());
                    h += self.pack_tables.cont(prev1, cur) + self.pack_tables.cont(prev2, cur);
                }
                h
            };
        }
    }

    /// A quiet move refuted the node: killers and history as in the normal
    /// search, plus the counter move and the continuation history.
    #[allow(clippy::too_many_arguments)]
    fn pack_reward_quiet_cutoff(
        &mut self,
        side: Color,
        m: Move,
        cur: usize,
        ply: usize,
        depth: i32,
        prev1: usize,
        prev2: usize,
        failed: &[(Move, usize)],
    ) {
        let pack = self.pack;
        self.killers.add(ply, m, self.params.killer_slots);
        let bonus = (depth * depth * super::HISTORY_BONUS_PER_DEPTH2).min(super::HISTORY_BONUS_CAP);
        self.history.update(side, m, bonus);
        for &(f, _) in failed {
            self.history.update(side, f, -bonus);
        }
        if pack.counter_moves && prev1 != NO_PIECE_TO {
            self.pack_tables.set_counter(prev1, m);
        }
        if pack.cont_history {
            self.pack_tables.update_cont(prev1, cur, bonus);
            self.pack_tables.update_cont(prev2, cur, bonus);
            for &(_, idx) in failed {
                self.pack_tables.update_cont(prev1, idx, -bonus);
                self.pack_tables.update_cont(prev2, idx, -bonus);
            }
        }
    }

    /// Principal-variation search of the pack below the root. `cut_node`:
    /// the node is expected to fail high (it is searched with a null window
    /// after its parent's first move).
    #[allow(clippy::too_many_arguments)]
    pub(super) fn pack_negamax(
        &mut self,
        mut depth: i32,
        ply: usize,
        mut alpha: i32,
        mut beta: i32,
        is_pv: bool,
        can_null: bool,
        last_to: Square,
        cut_node: bool,
    ) -> i32 {
        if self.stopped() {
            return 0;
        }
        self.pv_len[ply] = 0;
        if self.pos.is_insufficient_material() || self.pos.is_search_repetition(ply) {
            return self.draw_value();
        }
        let in_check = self.pos.in_check();
        if in_check {
            depth += 1;
        }
        if depth <= 0 {
            return self.pack_quiescence(ply, 0, last_to, alpha, beta);
        }
        if ply >= MAX_PLY - 1 {
            return self.static_eval();
        }
        if self.pos.is_fifty_move_draw() {
            if in_check && self.pos.legal_moves().is_empty() {
                return -MATE_SCORE + ply as i32;
            }
            return self.draw_value();
        }

        alpha = alpha.max(-MATE_SCORE + ply as i32);
        beta = beta.min(MATE_SCORE - ply as i32 - 1);
        if alpha >= beta {
            return alpha;
        }

        let pack = self.pack;
        let excluded = self.stack[ply].excluded;
        let key = self.pos.key();
        let mut tt_move = Move::NULL;
        // (score, depth, bound) of the table entry.
        let mut tt_hit: Option<(i32, i32, Bound)> = None;
        if let Some(hit) = self.tt.probe(key) {
            tt_move = hit.mv;
            let score = score_from_tt(hit.score, ply);
            tt_hit = Some((score, hit.depth, hit.bound));
            if !is_pv && excluded.is_null() && hit.depth >= depth {
                let cut = match hit.bound {
                    Bound::Exact => true,
                    Bound::Lower => score >= beta,
                    Bound::Upper => score <= alpha,
                };
                if cut {
                    return score;
                }
            }
        }

        // Static evaluation, and the estimate the pruning rules work with:
        // the table score when its bound says more than the evaluation.
        let eval = if in_check { EVAL_NONE } else { self.static_eval() };
        self.stack[ply].static_eval = eval;
        let mut est = eval;
        let mut improving = false;
        if !in_check {
            if let Some((score, _, bound)) = tt_hit {
                let better = match bound {
                    Bound::Exact => true,
                    Bound::Lower => score > eval,
                    Bound::Upper => score < eval,
                };
                if better && score.abs() < MATE_BOUND {
                    est = score;
                }
            }
            if pack.improving && ply >= 2 {
                let before = self.stack[ply - 2].static_eval;
                improving = before != EVAL_NONE && eval > before;
            }
        }

        // A decided position: no pruning that trusts the static evaluation.
        let decided = !in_check && eval.abs() >= DECIDED_EVAL;

        if !is_pv && !in_check && excluded.is_null() {
            // Reverse futility pruning: far above beta near the horizon.
            if pack.rfp && !decided && depth <= RFP_MAX_DEPTH && beta.abs() < MATE_BOUND {
                let margin = RFP_MARGIN * (depth - improving as i32).max(0);
                if est - margin >= beta {
                    return est - margin;
                }
            }

            // Razoring: far below alpha near the horizon, and the captures
            // do not help either.
            if pack.razoring
                && depth <= RAZOR_MAX_DEPTH
                && alpha.abs() < MATE_BOUND
                && est + RAZOR_MARGIN * depth < alpha
            {
                let v = self.pack_quiescence(ply, 0, last_to, alpha - 1, alpha);
                if self.stopped() {
                    return 0;
                }
                if v < alpha {
                    return v;
                }
            }

            // Null move.
            if can_null
                && depth >= NULL_MIN_DEPTH
                && beta.abs() < MATE_BOUND
                && self.has_non_pawn_material()
                && est >= beta
            {
                if !self.may_enter_node() {
                    return 0;
                }
                let reduction = if pack.null_adaptive {
                    NULL_REDUCTION + depth / 4 + ((est - beta) / 200).clamp(0, 2)
                } else {
                    NULL_REDUCTION + (depth >= NULL_DEEP_DEPTH) as i32
                };
                self.stack[ply].cont = NO_PIECE_TO;
                self.pos.make_null_move();
                self.count_node();
                let score = -self.pack_negamax(
                    depth - 1 - reduction,
                    ply + 1,
                    -beta,
                    -beta + 1,
                    false,
                    false,
                    NO_SQUARE,
                    !cut_node,
                );
                self.pos.unmake_move();
                if self.stopped() {
                    return 0;
                }
                if score >= beta {
                    return if score > MATE_BOUND { beta } else { score };
                }
            }

            // ProbCut: a capture that holds well above beta in a shallower
            // search will hold beta in the full one.
            if pack.probcut && depth >= PROBCUT_MIN_DEPTH && beta.abs() < MATE_BOUND {
                let target = beta + PROBCUT_MARGIN - if improving { 40 } else { 0 };
                let hopeless = matches!(
                    tt_hit,
                    Some((score, d, bound))
                        if d > depth - PROBCUT_REDUCTION && score < target && bound != Bound::Lower
                );
                if !hopeless {
                    let side = self.pos.side_to_move();
                    let need = (target - eval).max(0);
                    let mut list = MoveList::new();
                    generate_noisy(&self.pos, &mut list);
                    let mut scores = [0i32; MAX_MOVES];
                    score_noisy(&self.pos, &list, &mut scores);
                    for i in 0..list.len() {
                        let m = pick_next(&mut list, &mut scores, i);
                        if matches!(m.promotion(), Some(p) if p != PieceType::Queen) {
                            continue;
                        }
                        if see(&self.pos, m) < need {
                            continue;
                        }
                        if !self.may_enter_node() {
                            return 0;
                        }
                        let piece = self.pos.piece_type_on(m.from_sq()).unwrap_or(PieceType::Pawn);
                        self.stack[ply].cont = piece_to(side, piece, m.to_sq());
                        let to = m.to_sq();
                        self.pos.make_move(m);
                        self.count_node();
                        let mut v = -self.pack_quiescence(ply + 1, 0, to, -target, -target + 1);
                        if v >= target && !self.stopped() {
                            v = -self.pack_negamax(
                                depth - PROBCUT_REDUCTION,
                                ply + 1,
                                -target,
                                -target + 1,
                                false,
                                true,
                                to,
                                !cut_node,
                            );
                        }
                        self.pos.unmake_move();
                        if self.stopped() {
                            return 0;
                        }
                        if v >= target {
                            self.tt.store(
                                key,
                                m,
                                score_to_tt(v, ply),
                                depth - PROBCUT_REDUCTION + 1,
                                Bound::Lower,
                            );
                            return v;
                        }
                    }
                }
            }
        }

        // Internal iterative reduction: without a table move the node is
        // searched one ply shallower first.
        if pack.iir
            && depth >= IIR_MIN_DEPTH
            && tt_move.is_null()
            && !in_check
            && excluded.is_null()
            && (is_pv || cut_node)
        {
            depth -= 1;
        }

        let mut list = MoveList::new();
        generate_legal(&self.pos, &mut list);
        if list.is_empty() {
            return if in_check { -MATE_SCORE + ply as i32 } else { self.draw_value() };
        }
        let side = self.pos.side_to_move();
        let killers = self.killers.get(ply);
        let prev1 = if ply >= 1 { self.stack[ply - 1].cont } else { NO_PIECE_TO };
        let prev2 = if ply >= 2 { self.stack[ply - 2].cont } else { NO_PIECE_TO };
        let counter = if pack.counter_moves { self.pack_tables.counter(prev1) } else { Move::NULL };
        let mut scores = [0i32; MAX_MOVES];
        self.pack_score_moves(&list, &mut scores, tt_move, killers, counter, prev1, prev2);

        // Vision: only so many quiet moves are looked at.
        let quiet_limit = if in_check { i32::MAX } else { self.params.quiet_limit.at(depth) };
        let lmp_limit = if pack.lmp && !in_check && !decided && depth <= LMP_MAX_DEPTH {
            (3 + depth * depth) / (2 - improving as i32)
        } else {
            i32::MAX
        };
        let orig_alpha = alpha;
        let mut best = -INFINITY;
        let mut best_move = Move::NULL;
        let mut move_count = 0usize;
        let mut quiet_count = 0i32;
        let mut tried_quiets = [(Move::NULL, NO_PIECE_TO); MAX_QUIETS_TRACKED];
        let mut tried_len = 0usize;

        for i in 0..list.len() {
            let m = pick_next(&mut list, &mut scores, i);
            let order = scores[i];
            if m == excluded {
                continue;
            }
            let quiet = !m.is_capture() && !m.is_promotion();
            if quiet {
                quiet_count += 1;
                if quiet_count > quiet_limit && best > -MATE_BOUND {
                    continue;
                }
            }
            // Killers and the counter move.
            let special = (SCORE_COUNTER_MOVE..=SCORE_KILLER).contains(&order);

            // Pruning near the horizon, once one move has a real score.
            if best > -MATE_BOUND && !in_check && order != SCORE_TT_MOVE {
                if quiet {
                    if quiet_count > lmp_limit {
                        continue;
                    }
                    let reduced = (depth - 1 - lmr_reduction(depth, move_count + 1)).max(0);
                    if pack.futility
                        && !decided
                        && reduced <= FUTILITY_MAX_DEPTH
                        && est + FUTILITY_BASE + FUTILITY_PER_DEPTH * reduced <= alpha
                    {
                        continue;
                    }
                    if pack.see_prune
                        && reduced <= SEE_PRUNE_MAX_DEPTH
                        && see(&self.pos, m) < -SEE_QUIET_MARGIN * reduced
                    {
                        continue;
                    }
                } else if pack.see_prune
                    && depth <= SEE_PRUNE_MAX_DEPTH
                    && m.is_capture()
                    && !m.is_promotion()
                    && see(&self.pos, m) < -SEE_CAPTURE_MARGIN * depth
                {
                    continue;
                }
            }

            // Singular extension: when every other move is clearly worse
            // than the table move, the table move is searched one ply
            // deeper. The test is a shallower search without that move.
            let mut extension = 0;
            if pack.singular
                && order == SCORE_TT_MOVE
                && excluded.is_null()
                && depth >= SINGULAR_MIN_DEPTH
                && ply < 2 * self.root_depth as usize
            {
                if let Some((tt_score, tt_depth, bound)) = tt_hit {
                    if tt_depth >= depth - SINGULAR_TT_SLACK
                        && bound != Bound::Upper
                        && tt_score.abs() < MATE_BOUND
                    {
                        let singular_beta = tt_score - SINGULAR_MARGIN_PER_DEPTH * depth;
                        self.stack[ply].excluded = m;
                        let v = self.pack_negamax(
                            (depth - 1) / 2,
                            ply,
                            singular_beta - 1,
                            singular_beta,
                            false,
                            false,
                            last_to,
                            cut_node,
                        );
                        self.stack[ply].excluded = Move::NULL;
                        if self.stopped() {
                            return 0;
                        }
                        if v < singular_beta {
                            extension = 1;
                        } else if singular_beta >= beta {
                            // Multi-cut: even without the table move the
                            // node fails high.
                            return singular_beta;
                        } else if tt_score >= beta || cut_node {
                            extension = -1;
                        }
                    }
                }
            }

            if !self.may_enter_node() {
                return 0;
            }
            let piece = self.pos.piece_type_on(m.from_sq()).unwrap_or(PieceType::Pawn);
            let cur = piece_to(side, piece, m.to_sq());
            self.stack[ply].cont = cur;
            self.pos.make_move(m);
            self.count_node();
            move_count += 1;
            let new_depth = depth - 1 + extension;
            let to = m.to_sq();

            let mut score;
            if move_count == 1 {
                score = -self.pack_negamax(
                    new_depth,
                    ply + 1,
                    -beta,
                    -alpha,
                    is_pv,
                    true,
                    to,
                    !is_pv && !cut_node,
                );
            } else {
                let mut reduction = 0;
                if depth >= LMR_MIN_DEPTH
                    && quiet
                    && !in_check
                    && move_count > LMR_MIN_MOVES + is_pv as usize
                    && !self.pos.in_check()
                {
                    let table = if pack.lmr_deep {
                        lmr_reduction_deep(depth, move_count)
                    } else {
                        lmr_reduction(depth, move_count)
                    };
                    reduction = table - is_pv as i32 - special as i32;
                    if pack.history_lmr {
                        if !special {
                            reduction -= (order / HISTORY_LMR_DIVISOR).clamp(-2, 2);
                        }
                        reduction += cut_node as i32;
                        if pack.improving && !improving {
                            reduction += 1;
                        }
                    }
                    reduction = reduction.clamp(0, (new_depth - 1).max(0));
                }
                score = -self.pack_negamax(
                    new_depth - reduction,
                    ply + 1,
                    -alpha - 1,
                    -alpha,
                    false,
                    true,
                    to,
                    true,
                );
                if reduction > 0 && score > alpha && !self.stopped() {
                    score = -self.pack_negamax(
                        new_depth,
                        ply + 1,
                        -alpha - 1,
                        -alpha,
                        false,
                        true,
                        to,
                        !cut_node,
                    );
                }
                if is_pv && score > alpha && score < beta && !self.stopped() {
                    score =
                        -self.pack_negamax(new_depth, ply + 1, -beta, -alpha, true, true, to, false);
                }
            }
            self.pos.unmake_move();
            if self.stopped() {
                return 0;
            }

            if score > best {
                best = score;
                if score > alpha {
                    best_move = m;
                    alpha = score;
                    if is_pv {
                        self.update_pv(ply, m);
                    }
                    if alpha >= beta {
                        if quiet {
                            self.pack_reward_quiet_cutoff(
                                side,
                                m,
                                cur,
                                ply,
                                depth,
                                prev1,
                                prev2,
                                &tried_quiets[..tried_len],
                            );
                        }
                        break;
                    }
                }
            }
            if quiet && tried_len < MAX_QUIETS_TRACKED {
                tried_quiets[tried_len] = (m, cur);
                tried_len += 1;
            }
        }

        if move_count == 0 {
            // Only possible when the excluded move is the only legal one.
            return alpha;
        }
        if excluded.is_null() {
            let bound = if best >= beta {
                Bound::Lower
            } else if best > orig_alpha {
                Bound::Exact
            } else {
                Bound::Upper
            };
            self.tt.store(key, best_move, score_to_tt(best, ply), depth, bound);
        }
        best
    }
}
