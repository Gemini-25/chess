//! The family pack of the knowledge family (docs/m3-families.md 6.7):
//! "more depth, and the forcing lines read to their end". Every level
//! contains the ones below:
//!
//! | level | adds |
//! |------:|------|
//! | 1 | the pack's quiescence search (`knowledge_quiescence`): in its first `KN_QS_CHECK_PLIES` (2) plies quiet checks that do not lose material are searched as well; outside check, captures that lose material (`see < 0`) are skipped |
//! | 2 | stage 3 of the ordering only from depth 3 (shallower positions use the cheap ordering); reverse futility pruning up to depth 3 (heavy static evaluation - 90 x depth >= beta, not when the evaluation is beyond 1000); a position with a single legal move one ply deeper (at most twice per line) |
//! | 3 | stage 3 only from depth 4, and in PV positions from depth 2; a recapture on the same square that does not lose material one ply deeper (at most twice per line); quiet checks in the first 3 quiescence plies; the steeper reduction table (`lmr_reduction_deep`) |
//!
//! The alpha-beta pack (`PackFeatures`) stays off: these features live in
//! the knowledge tree functions only. Pack level 0 runs none of this code.

use crate::eval::see;
use crate::family::alphabeta::ordering::{pick_next, score_noisy};
use crate::family::alphabeta::search::{Searcher, INFINITY};
use crate::family::baseline::QS_FULL_PLIES;
use crate::family::{MATE_SCORE, MAX_PLY};
use crate::movegen::{generate_legal, generate_noisy, MoveList, MAX_MOVES};
use crate::types::{PieceType, Square};

use super::search::KnowledgeTree;

/// Quiescence plies with quiet checks, by pack level (0: the alpha-beta
/// quiescence search).
pub const KN_QS_CHECK_PLIES: [u32; 4] = [0, 2, 2, 3];
/// Stage 3 of the ordering from these depths (non-PV, PV) by pack level.
pub const KN_ORDER_DEPTHS: [(i32, i32); 4] = [
    (super::search::KN_ORDER_MIN_DEPTH, super::search::KN_ORDER_MIN_DEPTH),
    (super::search::KN_ORDER_MIN_DEPTH, super::search::KN_ORDER_MIN_DEPTH),
    (3, 3),
    (4, 2),
];
/// Pack 2: reverse futility pruning up to this depth, with this margin per
/// ply ...
pub const KN_RFP_MAX_DEPTH: i32 = 3;
pub const KN_RFP_MARGIN: i32 = 90;
/// ... and never when the static evaluation is at least this large.
pub const KN_DECIDED_EVAL: i32 = 1000;
/// Pack 2 and 3: extensions per line.
pub const KN_MAX_SINGLE_EXT: u8 = 2;
pub const KN_MAX_RECAPTURE_EXT: u8 = 2;
/// Ordering value of a quiet check in the quiescence search: after every
/// capture and queen promotion, before the under-promotions.
const QS_CHECK_SCORE: i32 = 0;

impl<'r> Searcher<'_, KnowledgeTree<'r>> {
    /// The quiescence search of the pack: the alpha-beta one, plus quiet
    /// checks that do not lose material in the first plies, minus captures
    /// that lose material (outside check). The stand pat is the heavy
    /// evaluation.
    pub(crate) fn knowledge_quiescence(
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

        // Quiet checks that do not lose material, after the noisy moves.
        if !in_check && qply < self.tree.cfg.qs_check_plies {
            let mut all = MoveList::new();
            generate_legal(&self.pos, &mut all);
            for &m in all.iter() {
                if m.is_capture() || m.is_promotion() {
                    continue;
                }
                if self.pos.gives_check(m) && see(&self.pos, m) >= 0 {
                    scores[list.len()] = QS_CHECK_SCORE;
                    list.push(m);
                }
            }
        }

        let recaptures_only = qply >= QS_FULL_PLIES;
        for i in 0..list.len() {
            let m = pick_next(&mut list, &mut scores, i);
            if !in_check && (m.is_capture() || m.is_promotion()) {
                if matches!(m.promotion(), Some(p) if p != PieceType::Queen) {
                    continue;
                }
                if recaptures_only && m.to_sq() != last_to {
                    continue;
                }
                if see(&self.pos, m) < 0 {
                    continue;
                }
            }
            if !self.may_enter_node() {
                return 0;
            }
            self.pos.make_move(m);
            self.qnodes += 1;
            self.count_node();
            let score = -self.knowledge_quiescence(ply + 1, qply + 1, m.to_sq(), -beta, -alpha);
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
}
