//! The tree of the planner family (`PlannerTree`, docs/m3-families.md 8.5).
//!
//! The root is the alpha-beta root. Below it `planner_negamax` is
//! `negamax` with one change in the move ordering: in a position where the
//! planner is to move, a quiet move that fits the plan (`eval::plan::fits`)
//! and is neither the table move nor a killer gets `SCORE_PLAN`, right
//! behind the killers and ahead of the history, so that the quiet-move
//! limit of the player's vision keeps the plan moves. Every static
//! evaluation (stand pat, null move, horizon) adds the plan terms
//! (`PlanEval`) and the player's evaluation noise. Root moves that fit the
//! plan get `PLAN_ROOT_BONUS_CP` where the root noise goes
//! (`TreePolicy::root_bonus`, never on mate scores), so the candidate pass,
//! the personality choice and the reported score all use the planner's
//! own, bonus-including scale.
//!
//! Vision, killers, the transposition table, null moves and late move
//! reductions are those of alpha-beta; the alpha-beta pack is never on.

use crate::eval::plan::{fits, PlanEval, PlanId, Target, PLAN_DECIDED_CP};
use crate::eval::evaluate_with;
use crate::family::alphabeta::ordering::{pick_next, score_moves, SCORE_KILLER};
use crate::family::alphabeta::search::{
    lmr_reduction, Searcher, TreePolicy, INFINITY, LMR_MIN_DEPTH, LMR_MIN_MOVES, MAX_QUIETS_TRACKED,
    NULL_DEEP_DEPTH, NULL_MIN_DEPTH, NULL_REDUCTION,
};
use crate::family::common::tt::{score_from_tt, score_to_tt, Bound};
use crate::family::{MATE_BOUND, MATE_SCORE, MAX_PLY};
use crate::movegen::{generate_legal, MoveList, MAX_MOVES};
use crate::tuning::{self, Knob};
use crate::position::Position;
use crate::types::{Move, Square, NO_SQUARE};

/// Ordering value of a quiet move that fits the plan (behind the killers,
/// ahead of every history value).
pub const SCORE_PLAN: i32 = SCORE_KILLER - 4;
/// Quiet moves that fit the plan are ordered at `SCORE_PLAN` (the
/// screening build's knob `planner.plan_order` can switch it off).
pub const PLAN_ORDER: bool = true;
/// Bonus of a root move that fits the plan (centipawns). 50 since
/// reports/m3-decisions.md, decision 7 (with `PLAN_EVAL_PERMILLE` 3000).
pub const PLAN_ROOT_BONUS_CP: i32 = 50;
/// A position whose plan-search score reaches this magnitude (or a mate)
/// is decided: the pack's check does not run there (`plan_decided`).
pub const PLAN_CHECK_DECIDED_CP: i32 = PLAN_DECIDED_CP;

/// Does root move `m` of `pos` get the root bonus of `plan`: it fits the
/// plan and does not end the game in a draw by the rules at once
/// (threefold repetition, the fifty-move rule, insufficient material,
/// stalemate)? Such a move carries no plan on, and its score stays the
/// player's draw value.
pub fn gets_root_bonus(pos: &Position, plan: Option<(PlanId, Target)>, m: Move) -> bool {
    let Some((plan, target)) = plan else {
        return false;
    };
    if !fits(plan, target, pos, m) {
        return false;
    }
    let mut p = pos.clone();
    p.make_move(m);
    let no_moves = p.legal_moves().is_empty();
    let draw = (no_moves && !p.in_check())
        || (!no_moves && (p.is_insufficient_material() || p.is_fifty_move_draw() || p.is_search_repetition(1)));
    !draw
}

/// Did the plan enter the plan search's decision: its best move `best`
/// (score `score`) got the root bonus, in a position that is not decided?
/// Only then does the pack's check run (reports/m3-decisions.md, decision
/// 11 (b)).
pub fn plan_decided(root_fits: &[Move], best: Move, score: i32) -> bool {
    root_fits.contains(&best) && !decided(score)
}

/// A plan-search score of a decided position (`PLAN_CHECK_DECIDED_CP` or
/// more either way, mates included).
pub fn decided(score: i32) -> bool {
    score.abs() >= PLAN_CHECK_DECIDED_CP
}

/// The tree policy of the planner family.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PlannerTree {
    /// The plan whose moves are preferred (`None`: no plan).
    pub plan: Option<(PlanId, Target)>,
    /// The plan terms of the evaluation.
    pub eval: PlanEval,
    /// The candidate pass runs while at most this many nodes are used (a
    /// quarter of the whole allowance, also when the pack's check takes a
    /// share of it).
    pub style_cap: u64,
    /// Root moves that fit the plan (set by `init_root`).
    root_fits: Vec<Move>,
    /// Root bonus of a fitting root move (`PLAN_ROOT_BONUS_CP`; tests set
    /// 0).
    pub root_bonus_cp: i32,
    /// Quiet moves that fit the plan get `SCORE_PLAN` (a screening knob,
    /// always on in league builds).
    pub plan_order: bool,
    /// The family pack: the whole allowance of the move when the search
    /// runs under the check's lower cap. Reaching the cap, the search
    /// keeps going up to this limit unless the plan entered its decision
    /// (`plan_decided`), in which case it stops and the check follows.
    pub extend_to: Option<u64>,
}

impl PlannerTree {
    pub fn new(plan: Option<(PlanId, Target)>, eval: PlanEval, style_cap: u64) -> PlannerTree {
        PlannerTree {
            plan,
            eval,
            style_cap,
            root_fits: Vec::new(),
            root_bonus_cp: tuning::value(Knob::PlRootBonus, PLAN_ROOT_BONUS_CP as i64) as i32,
            plan_order: tuning::value(Knob::PlOrder, PLAN_ORDER as i64) != 0,
            extend_to: None,
        }
    }

    /// The root moves that fit the plan.
    pub fn root_fits(&self) -> &[Move] {
        &self.root_fits
    }
}

impl TreePolicy for PlannerTree {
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
        s.planner_negamax(depth, ply, alpha, beta, is_pv, can_null, last_to)
    }

    #[inline]
    fn static_eval(s: &mut Searcher<'_, Self>) -> i32 {
        s.plan_eval()
    }

    /// Finds the root moves that get the root bonus (`gets_root_bonus`).
    fn init_root(s: &mut Searcher<'_, Self>) {
        let plan = s.tree.plan;
        let fitting: Vec<Move> =
            s.root_moves.iter().map(|r| r.mv).filter(|&m| gets_root_bonus(&s.pos, plan, m)).collect();
        s.tree.root_fits = fitting;
    }

    #[inline]
    fn root_bonus(s: &Searcher<'_, Self>, index: usize) -> i32 {
        let m = s.root_moves[index].mv;
        if s.tree.root_fits.contains(&m) {
            s.tree.root_bonus_cp
        } else {
            0
        }
    }

    #[inline]
    fn style_node_cap(s: &Searcher<'_, Self>) -> u64 {
        s.tree.style_cap
    }

    /// The pack's cap is reached: the search keeps every node of the move
    /// unless the plan entered its decision so far (the best root move
    /// adopted so far got the root bonus and the position is not decided).
    fn extend_node_limit(s: &mut Searcher<'_, Self>) -> bool {
        let Some(full) = s.tree.extend_to else {
            return false;
        };
        if s.node_limit >= full {
            return false;
        }
        if let Some((best, score, _)) = &s.best {
            if plan_decided(&s.tree.root_fits, *best, *score) {
                return false;
            }
        }
        s.tree.extend_to = None;
        s.node_limit = full;
        true
    }
}

impl Searcher<'_, PlannerTree> {
    /// The evaluation as the planner sees it: the player's evaluation with
    /// the plan terms, plus the evaluation noise.
    #[inline]
    pub(crate) fn plan_eval(&self) -> i32 {
        let v = evaluate_with(&self.pos, self.eval, &self.tree.eval);
        if self.noise.eval_amp() == 0 {
            v
        } else {
            (v + self.noise.eval(self.pos.key())).clamp(-MATE_BOUND + 1, MATE_BOUND - 1)
        }
    }

    /// `negamax` with the plan moves ordered behind the killers (see the
    /// module documentation).
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn planner_negamax(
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
                -self.planner_negamax(depth - 1 - reduction, ply + 1, -beta, -beta + 1, false, false, NO_SQUARE);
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
        let killers = self.killers.get(ply);
        let mut scores = [0i32; MAX_MOVES];
        score_moves(
            &self.pos,
            &list,
            &mut scores,
            tt_move,
            killers,
            self.params.killer_slots,
            Some(&*self.history),
        );
        let side = self.pos.side_to_move();
        // The plan moves of the planner, right behind the killers.
        if side == self.root_side && self.tree.plan_order {
            if let Some((plan, target)) = self.tree.plan {
                for (i, &m) in list.iter().enumerate() {
                    if !m.is_capture() && !m.is_promotion() && scores[i] < SCORE_PLAN && fits(plan, target, &self.pos, m)
                    {
                        scores[i] = SCORE_PLAN;
                    }
                }
            }
        }

        let quiet_limit = if in_check { i32::MAX } else { self.params.quiet_limit.at(depth) };
        let orig_alpha = alpha;
        let mut best = -INFINITY;
        let mut best_move = Move::NULL;
        let mut move_count = 0usize;
        let mut quiet_count = 0i32;
        let mut tried_quiets = [Move::NULL; MAX_QUIETS_TRACKED];
        let mut tried_len = 0usize;

        for i in 0..list.len() {
            let m = pick_next(&mut list, &mut scores, i);
            let is_killer = scores[i] == SCORE_KILLER || scores[i] == SCORE_KILLER - 1;
            let quiet = !m.is_capture() && !m.is_promotion();
            if quiet {
                quiet_count += 1;
                if quiet_count > quiet_limit && best > -MATE_BOUND {
                    continue;
                }
            }
            if !self.may_enter_node() {
                return 0;
            }
            self.pos.make_move(m);
            self.count_node();
            move_count += 1;
            let new_depth = depth - 1;
            let to = m.to_sq();

            let mut score;
            if move_count == 1 {
                score = -self.planner_negamax(new_depth, ply + 1, -beta, -alpha, is_pv, true, to);
            } else {
                let mut reduction = 0;
                if depth >= LMR_MIN_DEPTH
                    && quiet
                    && !in_check
                    && move_count > LMR_MIN_MOVES + is_pv as usize
                    && !self.pos.in_check()
                {
                    reduction = lmr_reduction(depth, move_count) - is_pv as i32 - is_killer as i32;
                    reduction = reduction.clamp(0, new_depth - 1);
                }
                score = -self.planner_negamax(new_depth - reduction, ply + 1, -alpha - 1, -alpha, false, true, to);
                if reduction > 0 && score > alpha && !self.stopped() {
                    score = -self.planner_negamax(new_depth, ply + 1, -alpha - 1, -alpha, false, true, to);
                }
                if is_pv && score > alpha && score < beta && !self.stopped() {
                    score = -self.planner_negamax(new_depth, ply + 1, -beta, -alpha, true, true, to);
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
}
