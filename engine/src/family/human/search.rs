//! The tree of the human family (`HumanTree`, docs/m3-families.md 5.3-5.4
//! and 5.8): the alpha-beta root with its candidate pass, and below it
//! `human_negamax`, which looks only at the candidates of `select`.
//!
//! `human_negamax` is `negamax` with another move list: draw recognition,
//! check extension, quiescence at the horizon (the alpha-beta one), mate
//! distance pruning, table cutoffs and null moves are the same. The moves
//! come in the order of `select` (table move, good forced moves, quiet
//! candidates, bad forced moves). Late quiet candidates and bad forced
//! moves are reduced by one ply and searched again at full depth when they
//! beat alpha.
//!
//! Guards against moves the selection did not look at:
//! * inside the tree, when every candidate gets mated, the dropped moves
//!   are searched in `cheap` order until one escapes;
//! * at the root, when the best score of an iteration is a mate against
//!   the player and root moves were dropped, they are all added (in `cheap`
//!   order) and the same depth is searched again, once per search.
//!
//! Pack level 2 and up re-looks at dropped moves: after an iteration that
//! ends within the first quarter of the allowance, the best dropped root
//! moves by `cheap` get a depth-2 search just below the best score and
//! join the root when they reach it; and in a position of depth 5 or more
//! whose candidates all failed low, the first dropped quiet moves get a
//! reduced null-window search and a full one when they beat alpha.

use crate::family::alphabeta::search::{
    IterNext, RootMove, Searcher, TreePolicy, INFINITY, MAX_QUIETS_TRACKED, NULL_DEEP_DEPTH, NULL_MIN_DEPTH,
    NULL_REDUCTION,
};
use crate::family::common::tt::{score_from_tt, score_to_tt, Bound};
use crate::family::{MATE_BOUND, MATE_SCORE, MAX_PLY};
use crate::movegen::{generate_legal, MoveList};
use crate::types::{Move, Square, NO_SQUARE};

use super::select::{
    bare_king_rules, phase, root_awareness, select, CheapCtx, Tag, Width, HUM_MAX_CHECKS, HUM_ROOT_EXTRA,
};

/// Late quiet candidates are reduced from this depth on ...
pub const HUM_LMR_MIN_DEPTH: i32 = 3;
/// ... after this many quiet moves of the node.
pub const HUM_LMR_AFTER: usize = 3;
/// Bad forced moves (`see < 0`) are reduced by this from depth 3 on.
pub const HUM_BAD_FORCED_REDUCTION: i32 = 1;
pub const HUM_BAD_FORCED_MIN_DEPTH: i32 = 3;
/// Pack 3: positions of at least this depth look at K + 2 quiet moves.
pub const HUM_DEEP_K_DEPTH: i32 = 4;
pub const HUM_DEEP_K_EXTRA: usize = 2;
/// Pack 2: the inner re-look runs from this depth on ...
pub const HUM_RELOOK_MIN_DEPTH: i32 = 5;
/// ... with a null-window search to `depth - 3` (two plies less than a
/// normal child).
pub const HUM_RELOOK_REDUCTION: i32 = 2;
/// Pack 2: depth and margin of the root re-look.
pub const HUM_RELOOK_ROOT_DEPTH: i32 = 2;
pub const HUM_RELOOK_ROOT_MARGIN_CP: i32 = 30;

/// The fixed settings of one human search.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HumanConfig {
    /// Quiet candidates of an inner position (K).
    pub k: usize,
    /// Quiet candidates from `HUM_DEEP_K_DEPTH` on (K, or K + 2 at pack 3).
    pub k_deep: usize,
    /// Quiet candidates of the root (K + 2).
    pub root_k: usize,
    /// Quiet checks that are always candidates (`HUM_MAX_CHECKS`).
    pub max_checks: usize,
    /// Pack 2: dropped root moves re-looked at per iteration (0: off).
    pub relook_root: usize,
    /// Pack 2: dropped quiet moves re-looked at in a failing position.
    pub relook_inner: usize,
    /// The candidate pass and the root re-look run while the search has
    /// used at most this many nodes (a quarter of the whole allowance).
    pub style_cap: u64,
    /// Positions at this ply look at every move (the pack's check: 1;
    /// otherwise never).
    pub wide_ply: usize,
    /// False: the root keeps every root move (the check, `searchmoves`).
    pub filter_root: bool,
    /// The two mate guards (always on; tests switch them off to show what
    /// they prevent).
    pub mate_guard: bool,
}

impl HumanConfig {
    /// Settings of a player with `k` quiet candidates (`quiet_candidates`
    /// of its vision) and `pack_level`, whose move has the node allowance
    /// `allowance` (`u64::MAX`: none).
    pub fn new(k: usize, pack_level: u8, allowance: u64, filter_root: bool) -> HumanConfig {
        let level = pack_level.min(3) as usize;
        HumanConfig {
            k,
            k_deep: if level >= 3 { k + HUM_DEEP_K_EXTRA } else { k },
            root_k: k + HUM_ROOT_EXTRA,
            max_checks: HUM_MAX_CHECKS,
            relook_root: [0, 0, 6, usize::MAX][level],
            relook_inner: [0, 0, 2, 4][level],
            style_cap: allowance / crate::family::common::style::STYLE_PASS_BUDGET_DIVISOR,
            wide_ply: usize::MAX,
            filter_root,
            mate_guard: true,
        }
    }
}

/// What one human search learns besides its outcome.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct RunState {
    /// Root moves that are not root candidates, in `cheap` order.
    pub root_dropped: Vec<Move>,
    /// Number of legal moves of the root.
    pub legal: usize,
    pub mate_guard_done: bool,
    /// Root moves with their scores after the last completed iteration, in
    /// root order (best first).
    pub snapshot: Vec<(Move, i32)>,
    /// Positions where candidates were chosen, and the sum of their
    /// candidate counts.
    pub selected: u64,
    pub candidate_sum: u64,
}

/// The tree policy of the human family.
pub struct HumanTree<'r> {
    pub cfg: HumanConfig,
    pub run: &'r mut RunState,
}

impl TreePolicy for HumanTree<'_> {
    #[inline]
    fn node(
        s: &mut Searcher<'_, Self>,
        depth: i32,
        ply: usize,
        alpha: i32,
        beta: i32,
        is_pv: bool,
        can_null: bool,
        last_to: Square,
    ) -> i32 {
        s.human_negamax(depth, ply, alpha, beta, is_pv, can_null, last_to)
    }

    #[inline]
    fn static_eval(s: &mut Searcher<'_, Self>) -> i32 {
        s.noisy_eval()
    }

    /// Cuts the root moves (in their static order) down to the root
    /// candidates.
    fn init_root(s: &mut Searcher<'_, Self>) {
        let mut list = MoveList::new();
        generate_legal(&s.pos, &mut list);
        s.tree.run.legal = list.len();
        if !s.tree.cfg.filter_root || s.root_in_check || s.root_moves.len() < 2 {
            return;
        }
        let tt_move = s.tt.probe(s.pos.key()).map(|h| h.mv).unwrap_or(Move::NULL);
        let ctx = CheapCtx {
            pst: &s.eval.pst,
            phase: phase(&s.pos),
            history: &*s.history,
            killers: [Move::NULL; 2],
            bare_king: bare_king_rules(s.eval),
        };
        // The root takes every quiet check (the spec: captures and checks
        // are always candidates); inner positions the first
        // `HUM_MAX_CHECKS`.
        let width = Width { k: s.tree.cfg.root_k, max_checks: usize::MAX, all: false };
        let sel = select(&s.pos, &list, &ctx, width, tt_move);
        let mut keep = sel.candidates().to_vec();
        for m in root_awareness(&s.pos, &list) {
            if !keep.contains(&m) {
                keep.push(m);
            }
        }
        s.root_moves.retain(|r| keep.contains(&r.mv));
        s.tree.run.root_dropped = sel.dropped().iter().copied().filter(|m| !keep.contains(m)).collect();
    }

    fn after_iteration(s: &mut Searcher<'_, Self>, _depth: u32, score: i32) -> IterNext {
        s.tree.run.snapshot = s.root_moves.iter().map(|r| (r.mv, r.score)).collect();
        // Root mate guard: the dropped moves may hold the only defence.
        if score <= -MATE_BOUND
            && s.tree.cfg.mate_guard
            && !s.tree.run.mate_guard_done
            && !s.tree.run.root_dropped.is_empty()
        {
            s.tree.run.mate_guard_done = true;
            let dropped = std::mem::take(&mut s.tree.run.root_dropped);
            s.root_moves.extend(dropped.into_iter().map(RootMove::new));
            return IterNext::RepeatDepth;
        }
        if s.tree.cfg.relook_root > 0 && score.abs() < MATE_BOUND && s.nodes() <= s.tree.cfg.style_cap {
            s.relook_root(score);
        }
        IterNext::Deeper
    }

    fn style_node_cap(s: &Searcher<'_, Self>) -> u64 {
        s.tree.cfg.style_cap
    }
}

/// How a move of `human_negamax` is searched after the first.
#[derive(Clone, Copy)]
struct Reduction {
    plies: i32,
    /// Keep the reduction when the move gives check.
    on_check: bool,
}

impl<'r> Searcher<'_, HumanTree<'r>> {
    /// Pack 2: the best dropped root moves by `cheap` get a depth-2 search
    /// in the window `(best - 31, best - 30)`; those that reach it become
    /// root moves (at the end of the list).
    fn relook_root(&mut self, best: i32) {
        let n = self.tree.cfg.relook_root.min(self.tree.run.root_dropped.len());
        if n == 0 {
            return;
        }
        let start = self.root_moves.len();
        let picks: Vec<Move> = self.tree.run.root_dropped[..n].to_vec();
        self.root_moves.extend(picks.iter().copied().map(RootMove::new));
        let floor = best - HUM_RELOOK_ROOT_MARGIN_CP;
        let mut keep = vec![false; n];
        for (j, &m) in picks.iter().enumerate() {
            if !self.may_enter_node() {
                break;
            }
            self.pos.make_move(m);
            self.count_node();
            let v = self.root_child(start + j, HUM_RELOOK_ROOT_DEPTH - 1, floor - 1, floor, false);
            self.pos.unmake_move();
            if self.stopped() {
                break;
            }
            keep[j] = v >= floor;
        }
        // Moves that did not reach the floor leave the root again; the
        // others leave the dropped list.
        let mut j = 0;
        let mut index = start;
        while index < self.root_moves.len() {
            if keep[j] {
                index += 1;
            } else {
                self.root_moves.remove(index);
            }
            j += 1;
        }
        let mut j = 0;
        self.tree.run.root_dropped.retain(|_| {
            let stay = j >= n || !keep[j];
            j += 1;
            stay
        });
    }

    /// Searches move `m` of a node (not made yet): the first move with the
    /// full window, later moves with a null window (reduced by
    /// `reduction`, searched again at full depth when they beat alpha) and
    /// a full re-search in PV nodes. `None` when the node limit is hit.
    #[allow(clippy::too_many_arguments)]
    fn human_child(
        &mut self,
        m: Move,
        new_depth: i32,
        ply: usize,
        alpha: i32,
        beta: i32,
        is_pv: bool,
        first: bool,
        reduction: Reduction,
    ) -> Option<i32> {
        if !self.may_enter_node() {
            return None;
        }
        self.pos.make_move(m);
        self.count_node();
        let to = m.to_sq();
        let score = if first {
            -self.human_negamax(new_depth, ply + 1, -beta, -alpha, is_pv, true, to)
        } else {
            let mut r = reduction.plies;
            if !reduction.on_check && self.pos.in_check() {
                r = 0;
            }
            r = r.clamp(0, (new_depth - 1).max(0));
            let mut score = -self.human_negamax(new_depth - r, ply + 1, -alpha - 1, -alpha, false, true, to);
            if r > 0 && score > alpha && !self.stopped() {
                score = -self.human_negamax(new_depth, ply + 1, -alpha - 1, -alpha, false, true, to);
            }
            if is_pv && score > alpha && score < beta && !self.stopped() {
                score = -self.human_negamax(new_depth, ply + 1, -beta, -alpha, true, true, to);
            }
            score
        };
        self.pos.unmake_move();
        Some(score)
    }

    /// The search below the root (see the module documentation).
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn human_negamax(
        &mut self,
        mut depth: i32,
        ply: usize,
        mut alpha: i32,
        mut beta: i32,
        is_pv: bool,
        can_null: bool,
        last_to: Square,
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
            return self.quiescence(ply, 0, last_to, alpha, beta);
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

        let key = self.pos.key();
        let mut tt_move = Move::NULL;
        if let Some(hit) = self.tt.probe(key) {
            tt_move = hit.mv;
            if !is_pv && hit.depth >= depth {
                let score = score_from_tt(hit.score, ply);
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

        if !is_pv
            && can_null
            && !in_check
            && depth >= NULL_MIN_DEPTH
            && beta.abs() < MATE_BOUND
            && self.has_non_pawn_material()
            && self.static_eval() >= beta
        {
            if !self.may_enter_node() {
                return 0;
            }
            let reduction = NULL_REDUCTION + (depth >= NULL_DEEP_DEPTH) as i32;
            self.pos.make_null_move();
            self.count_node();
            let score =
                -self.human_negamax(depth - 1 - reduction, ply + 1, -beta, -beta + 1, false, false, NO_SQUARE);
            self.pos.unmake_move();
            if self.stopped() {
                return 0;
            }
            if score >= beta {
                return if score > MATE_BOUND { beta } else { score };
            }
        }

        let mut list = MoveList::new();
        generate_legal(&self.pos, &mut list);
        if list.is_empty() {
            return if in_check { -MATE_SCORE + ply as i32 } else { self.draw_value() };
        }
        let all = in_check || ply == self.tree.cfg.wide_ply;
        let k = if depth >= HUM_DEEP_K_DEPTH { self.tree.cfg.k_deep } else { self.tree.cfg.k };
        let sel = {
            let ctx = CheapCtx {
                pst: &self.eval.pst,
                phase: phase(&self.pos),
                history: &*self.history,
                killers: self.killers.get(ply),
                bare_king: bare_king_rules(self.eval),
            };
            select(&self.pos, &list, &ctx, Width { k, max_checks: self.tree.cfg.max_checks, all }, tt_move)
        };
        if !all {
            self.tree.run.selected += 1;
            self.tree.run.candidate_sum += sel.main as u64;
        }

        let side = self.pos.side_to_move();
        let orig_alpha = alpha;
        let mut best = -INFINITY;
        let mut best_move = Move::NULL;
        let mut move_count = 0usize;
        let mut quiet_count = 0usize;
        let mut tried_quiets = [Move::NULL; MAX_QUIETS_TRACKED];
        let mut tried_len = 0usize;
        let new_depth = depth - 1;

        // Candidates, then (only when they all failed) dropped moves for
        // the mate guard or the pack's re-look.
        let mut end = sel.main;
        let mut i = 0usize;
        let mut phase_extra = 0u8; // 0 candidates, 1 mate guard, 2 re-look
        loop {
            if i >= end {
                if phase_extra != 0 || all || sel.len == sel.main {
                    break;
                }
                if best <= -MATE_BOUND && self.tree.cfg.mate_guard {
                    phase_extra = 1;
                    end = sel.len;
                } else if self.tree.cfg.relook_inner > 0 && depth >= HUM_RELOOK_MIN_DEPTH && best <= orig_alpha {
                    phase_extra = 2;
                    end = sel.len.min(sel.main + self.tree.cfg.relook_inner);
                } else {
                    break;
                }
                continue;
            }
            if phase_extra == 1 && best > -MATE_BOUND {
                break;
            }
            let m = sel.moves[i];
            let tag = sel.tags[i];
            i += 1;
            let quiet = !m.is_capture() && !m.is_promotion();
            if quiet {
                quiet_count += 1;
            }
            let reduction = match tag {
                Tag::Bad if depth >= HUM_BAD_FORCED_MIN_DEPTH => {
                    Reduction { plies: HUM_BAD_FORCED_REDUCTION, on_check: true }
                }
                Tag::Quiet | Tag::Table
                    if quiet && depth >= HUM_LMR_MIN_DEPTH && !in_check && quiet_count > HUM_LMR_AFTER =>
                {
                    Reduction { plies: 1, on_check: false }
                }
                Tag::Dropped if phase_extra == 2 => Reduction { plies: HUM_RELOOK_REDUCTION, on_check: true },
                _ => Reduction { plies: 0, on_check: true },
            };
            move_count += 1;
            let Some(score) = self.human_child(m, new_depth, ply, alpha, beta, is_pv, move_count == 1, reduction)
            else {
                return 0;
            };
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
                            self.reward_quiet_cutoff(side, m, ply, depth, &tried_quiets[..tried_len]);
                        }
                        break;
                    }
                }
            }
            if quiet && tried_len < MAX_QUIETS_TRACKED {
                tried_quiets[tried_len] = m;
                tried_len += 1;
            }
        }

        let bound = if best >= beta {
            Bound::Lower
        } else if best > orig_alpha {
            Bound::Exact
        } else {
            Bound::Upper
        };
        self.tt.store(key, best_move, score_to_tt(best, ply), depth, bound);
        best
    }

    /// One step of the pack's check (`pack`): root move `index` searched
    /// to `depth` with the whole window, every reply of the opponent looked
    /// at (`HumanConfig::wide_ply` = 1). Returns its score (root noise
    /// included, like every root score) and line, or `None` when the node
    /// limit (or a stop) ended the step.
    pub(crate) fn check_step(&mut self, index: usize, depth: i32) -> Option<(i32, Vec<Move>)> {
        let m = self.root_moves[index].mv;
        if !self.may_enter_node() {
            return None;
        }
        self.root_depth = depth;
        self.pv_len[0] = 0;
        self.pos.make_move(m);
        self.count_node();
        let v = self.root_child(index, depth - 1, -INFINITY, INFINITY, true);
        self.pos.unmake_move();
        if self.stopped() {
            return None;
        }
        self.update_pv(0, m);
        Some((v, self.pv[0][..self.pv_len[0]].to_vec()))
    }
}
