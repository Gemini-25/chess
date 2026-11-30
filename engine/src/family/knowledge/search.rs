//! The tree of the knowledge family (`KnowledgeTree`, docs/m3-families.md
//! 6.3): the alpha-beta root, an evaluation ordering of the root moves
//! before the first iteration, and below the root `knowledge_negamax`, which
//! orders the moves by the heavy evaluation of the positions they lead to.
//!
//! `knowledge_negamax` is `negamax` with another move ordering: draw
//! recognition, check extension, quiescence at the horizon, mate distance
//! pruning, table cutoffs, null moves, the vision limit and late move
//! reductions are those of alpha-beta. The ordering comes in stages, so
//! that a position cut by its first move does not pay for evaluating all
//! the others:
//!
//! 1. the table move;
//! 2. captures that do not lose material (`see >= 0`) by MVV-LVA;
//! 3. only when neither cut the position: every other move is made (one
//!    node, counted in `evalnodes`), its position evaluated with the heavy
//!    evaluation (noise included) and taken back; the moves are then
//!    searched by `key = -eval(child) + min(0, see) (captures) + killer
//!    bonus (20, 10) + history / 128`, ties in generation order.
//!
//! That is the ordering of positions of depth 1 (`KN_ORDER_STAGES` = 3).
//! In positions of depth 2 or more (`KN_ORDER_STAGES_DEEP` = 1) every move
//! is evaluated first and the table move is still searched first; stage 2
//! is gone there (reports/m3-decisions.md, decision 6 (b)). Pack levels 2
//! and 3 keep the three stages at every depth.
//!
//! Stage 3 runs in positions of depth `KN_ORDER_MIN_DEPTH` (1) or more that
//! are not in check (the pack moves the depth up, see `pack`); other
//! positions use the cheap alpha-beta ordering. The quiet-move limit of the
//! player's vision is applied to the ordered list, so a knowledge player
//! cuts other quiet moves than an alpha-beta player with the same limit.
//!
//! Every static evaluation (stand pat, null move, ordering) is the heavy
//! evaluation through `EvalCache`, a cache that only saves time: its key is
//! (Zobrist key, fifty-move counter, the player's colour), its value the
//! evaluation before noise, and the evaluation is a pure function of that
//! key and the profile, so the cache never changes a result.

use crate::eval::{evaluate_with, see, HeavyKnowledge};
use crate::family::alphabeta::ordering::{move_score, pick_next, score_moves, SCORE_TT_MOVE};
use crate::family::alphabeta::search::{
    lmr_reduction, lmr_reduction_deep, Searcher, TreePolicy, INFINITY, LMR_MIN_DEPTH, LMR_MIN_MOVES,
    MAX_QUIETS_TRACKED, NULL_DEEP_DEPTH, NULL_MIN_DEPTH, NULL_REDUCTION,
};
use crate::family::common::tt::{score_from_tt, score_to_tt, Bound};
use crate::family::{MATE_BOUND, MATE_SCORE, MAX_PLY};
use crate::movegen::{generate_legal, MoveList, MAX_MOVES};
use crate::tuning::{self, Knob};
use crate::types::{Color, Move, PieceType, Square, NO_SQUARE};

use super::pack::{
    KN_DECIDED_EVAL, KN_MAX_RECAPTURE_EXT, KN_MAX_SINGLE_EXT, KN_ORDER_DEPTHS, KN_QS_CHECK_PLIES,
    KN_RFP_MARGIN, KN_RFP_MAX_DEPTH,
};

/// The evaluation ordering (stage 3) runs from this depth on (pack level
/// 0 and 1; the pack moves it, `KN_ORDER_DEPTHS`). Depth 1 since
/// reports/m3-decisions.md, decision 6 (b): the positions next to the
/// horizon are ordered by the evaluation too.
pub const KN_ORDER_MIN_DEPTH: i32 = 1;
/// Where stage 3 runs (a knob for the decision match, docs/m3-families.md
/// 13).
pub const KN_ORDER_NODES: OrderNodes = OrderNodes::All;
/// Ordering stages before the evaluation in positions of depth 1
/// (`KnowledgeConfig::stages`) and of depth 2 or more (`stages_deep`),
/// pack levels 0 and 1 (decision 6 (b), chosen by screening matches):
/// next to the horizon the table move and the good captures come first,
/// deeper every move is evaluated before the first is searched.
pub const KN_ORDER_STAGES: u8 = 3;
pub const KN_ORDER_STAGES_DEEP: u8 = 1;
/// Pack levels 2 and 3 keep the staged ordering at every depth (the pack
/// trades ordering cost for depth).
pub const KN_PACK_ORDER_STAGES: u8 = 3;
/// Ordering bonus of the first and second killer move in stage 3.
pub const KN_KILLER1_BONUS: i32 = 20;
pub const KN_KILLER2_BONUS: i32 = 10;
/// History counts `history / this` in stage 3.
pub const KN_HISTORY_DIVISOR: i32 = 128;

/// Largest number of entries of the evaluation cache ...
pub const KN_CACHE_MAX_ENTRIES: usize = 1 << 16;
/// ... and the `Hash` bytes that pay for one entry (an entry is 16 bytes).
pub const KN_CACHE_HASH_BYTES_PER_ENTRY: u64 = 64;

/// The positions where stage 3 runs.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum OrderNodes {
    /// Every position of sufficient depth.
    All,
    /// PV positions and expected all-positions only; expected
    /// cut-positions use the cheap ordering.
    PvAndAll,
}

/// The fixed settings of one knowledge search.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct KnowledgeConfig {
    pub pack_level: u8,
    /// Stage 3 from this depth on, in non-PV and in PV positions.
    pub order_min_depth: i32,
    pub order_pv_min_depth: i32,
    pub order_nodes: OrderNodes,
    /// Ordering stages before the evaluation in positions of depth 1
    /// (`KN_ORDER_STAGES`): 3 the table move and the good captures come
    /// first and stage 3 runs only when they did not cut; 2 only the table
    /// move comes first; 1 every move is evaluated before the first is
    /// searched (the table move is still searched first).
    pub stages: u8,
    /// The same for positions of depth 2 or more (`KN_ORDER_STAGES_DEEP`).
    pub stages_deep: u8,
    /// Pack: the quiescence search of the pack (`knowledge_quiescence`)
    /// with quiet checks in its first this many plies (0: the alpha-beta
    /// quiescence search).
    pub qs_check_plies: u32,
    /// Pack 2: reverse futility pruning near the horizon.
    pub rfp: bool,
    /// Pack 2: a position with a single legal move is searched one ply
    /// deeper (at most `KN_MAX_SINGLE_EXT` times per line).
    pub single_reply_ext: bool,
    /// Pack 3: a recapture on the same square that does not lose material
    /// is searched one ply deeper (at most `KN_MAX_RECAPTURE_EXT` per line).
    pub recapture_ext: bool,
    /// Pack 3: the steeper reduction table.
    pub lmr_deep: bool,
    /// The evaluation cache (always on; tests switch it off to show that
    /// nothing depends on it).
    pub use_cache: bool,
}

impl KnowledgeConfig {
    /// The settings of a player with family pack level `pack_level`.
    pub fn for_level(pack_level: u8) -> KnowledgeConfig {
        let level = pack_level.min(3);
        let (mut order_min_depth, mut order_pv_min_depth) = KN_ORDER_DEPTHS[level as usize];
        if level <= 1 {
            // Levels 0 and 1 use KN_ORDER_MIN_DEPTH (a screening knob).
            let d = tuning::value(Knob::KnOrderDepth, KN_ORDER_MIN_DEPTH as i64) as i32;
            (order_min_depth, order_pv_min_depth) = (d, d);
        }
        let order_nodes = match tuning::value(Knob::KnOrderNodes, KN_ORDER_NODES as i64) {
            0 => OrderNodes::All,
            _ => OrderNodes::PvAndAll,
        };
        let (stages, stages_deep) = if level <= 1 {
            // Screening knobs, like the depth.
            (
                tuning::value(Knob::KnStages, KN_ORDER_STAGES as i64) as u8,
                tuning::value(Knob::KnStagesDeep, KN_ORDER_STAGES_DEEP as i64) as u8,
            )
        } else {
            (KN_PACK_ORDER_STAGES, KN_PACK_ORDER_STAGES)
        };
        KnowledgeConfig {
            pack_level: level,
            order_min_depth,
            order_pv_min_depth,
            order_nodes,
            stages,
            stages_deep,
            qs_check_plies: KN_QS_CHECK_PLIES[level as usize],
            rfp: level >= 2,
            single_reply_ext: level >= 2,
            recapture_ext: level >= 3,
            lmr_deep: level >= 3,
            use_cache: true,
        }
    }
}

/// What one knowledge search counts besides its outcome.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RunStats {
    /// Nodes entered to order moves (root ordering and stage 3), part of
    /// the search's nodes.
    pub evalnodes: u64,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct CacheEntry {
    key: u64,
    value: i32,
    /// `halfmove << 2 | colour << 1 | 1` (0: empty).
    tag: u32,
}

/// The evaluation cache of a knowledge player (kept between the moves of a
/// game, cleared by `ucinewgame`). It saves time only: see the module
/// documentation.
pub struct EvalCache {
    entries: Vec<CacheEntry>,
}

impl EvalCache {
    pub fn new() -> EvalCache {
        EvalCache { entries: Vec::new() }
    }

    /// Entries for `Hash` = `hash_mb` MiB: `min(2^16, Hash bytes / 64)`.
    pub fn entries_for(hash_mb: u32) -> usize {
        let wanted = hash_mb.max(1) as u64 * (1 << 20) / KN_CACHE_HASH_BYTES_PER_ENTRY;
        wanted.min(KN_CACHE_MAX_ENTRIES as u64) as usize
    }

    /// Gives the cache the size of `hash_mb` (a new size empties it).
    pub fn fit(&mut self, hash_mb: u32) {
        let n = EvalCache::entries_for(hash_mb);
        if n != self.entries.len() {
            self.entries = vec![CacheEntry::default(); n];
        }
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Bytes the cache holds.
    pub fn bytes(&self) -> usize {
        self.entries.len() * std::mem::size_of::<CacheEntry>()
    }

    pub fn clear(&mut self) {
        self.entries.fill(CacheEntry::default());
    }

    /// Number of filled entries.
    pub fn used(&self) -> usize {
        self.entries.iter().filter(|e| e.tag != 0).count()
    }

    /// A hash of the whole content (for tests that a search left the cache
    /// alone).
    pub fn digest(&self) -> u64 {
        let mut h = 0xCBF2_9CE4_8422_2325u64;
        for e in &self.entries {
            for v in [e.key, e.value as u32 as u64, e.tag as u64] {
                h = (h ^ v).wrapping_mul(0x0000_0100_0000_01B3);
            }
        }
        h
    }

    fn tag(halfmove: u32, colour: Color) -> Option<u32> {
        (halfmove < (1 << 29)).then(|| (halfmove << 2) | ((colour.index() as u32) << 1) | 1)
    }

    #[inline]
    fn slot(&self, key: u64) -> usize {
        (key % self.entries.len() as u64) as usize
    }

    #[inline]
    pub fn probe(&self, key: u64, halfmove: u32, colour: Color) -> Option<i32> {
        if self.entries.is_empty() {
            return None;
        }
        let tag = EvalCache::tag(halfmove, colour)?;
        let e = &self.entries[self.slot(key)];
        (e.key == key && e.tag == tag).then_some(e.value)
    }

    #[inline]
    pub fn store(&mut self, key: u64, halfmove: u32, colour: Color, value: i32) {
        if self.entries.is_empty() {
            return;
        }
        if let Some(tag) = EvalCache::tag(halfmove, colour) {
            let i = self.slot(key);
            self.entries[i] = CacheEntry { key, value, tag };
        }
    }
}

impl Default for EvalCache {
    fn default() -> EvalCache {
        EvalCache::new()
    }
}

/// The tree policy of the knowledge family.
pub struct KnowledgeTree<'r> {
    pub cfg: KnowledgeConfig,
    pub heavy: HeavyKnowledge,
    pub cache: &'r mut EvalCache,
    pub stats: &'r mut RunStats,
    /// Extensions of the pack used on the line to each ply: single replies
    /// in the low four bits, recaptures in the high four.
    ext: [u8; MAX_PLY + 2],
}

impl<'r> KnowledgeTree<'r> {
    pub fn new(
        cfg: KnowledgeConfig,
        heavy: HeavyKnowledge,
        cache: &'r mut EvalCache,
        stats: &'r mut RunStats,
    ) -> KnowledgeTree<'r> {
        KnowledgeTree { cfg, heavy, cache, stats, ext: [0; MAX_PLY + 2] }
    }
}

impl TreePolicy for KnowledgeTree<'_> {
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
        // A root move searched with a null window is expected to fail high
        // (the convention of the alpha-beta pack).
        s.knowledge_negamax(depth, ply, alpha, beta, is_pv, can_null, last_to, !is_pv)
    }

    #[inline]
    fn static_eval(s: &mut Searcher<'_, Self>) -> i32 {
        s.heavy_eval()
    }

    /// Orders the root moves by the evaluation of the positions they lead
    /// to, once, before the first iteration.
    fn prepare_root(s: &mut Searcher<'_, Self>) {
        s.order_root();
    }
}

impl<'r> Searcher<'_, KnowledgeTree<'r>> {
    /// The heavy evaluation as the player sees it: from the cache or
    /// computed, plus the evaluation noise.
    #[inline]
    pub(crate) fn heavy_eval(&mut self) -> i32 {
        let key = self.pos.key();
        let halfmove = self.pos.halfmove_clock();
        let colour = self.root_side;
        let use_cache = self.tree.cfg.use_cache;
        let cached = if use_cache { self.tree.cache.probe(key, halfmove, colour) } else { None };
        let v = match cached {
            Some(v) => v,
            None => {
                let v = evaluate_with(&self.pos, self.eval, &self.tree.heavy);
                if use_cache {
                    self.tree.cache.store(key, halfmove, colour, v);
                }
                v
            }
        };
        if self.noise.eval_amp() == 0 {
            v
        } else {
            (v + self.noise.eval(key)).clamp(-MATE_BOUND + 1, MATE_BOUND - 1)
        }
    }

    /// Ordering key of move `m` of the current position whose child
    /// evaluates to `child_value` for the mover (stage 3 and the root).
    /// `see_loss` is `min(0, see)` of a capture, else 0.
    #[inline]
    fn order_key(&self, m: Move, child_value: i32, see_loss: i32, killers: [Move; 2]) -> i32 {
        let mut key = child_value + see_loss;
        if !m.is_capture() && !m.is_promotion() {
            if m == killers[0] {
                key += KN_KILLER1_BONUS;
            } else if self.params.killer_slots >= 2 && m == killers[1] {
                key += KN_KILLER2_BONUS;
            }
        }
        key + self.history.get(self.pos.side_to_move(), m) / KN_HISTORY_DIVISOR
    }

    /// Makes `m`, evaluates the child (one node, one `evalnode`) and takes
    /// the move back: the ordering key, or `None` when the node limit (or a
    /// stop) ends the search.
    #[inline]
    fn evaluate_child(&mut self, m: Move, killers: [Move; 2]) -> Option<i32> {
        let see_loss = if m.is_capture() { see(&self.pos, m).min(0) } else { 0 };
        if !self.may_enter_node() {
            return None;
        }
        self.pos.make_move(m);
        self.count_node();
        self.tree.stats.evalnodes += 1;
        let v = -self.static_eval();
        self.pos.unmake_move();
        if self.stopped() {
            return None;
        }
        Some(self.order_key(m, v, see_loss, killers))
    }

    /// The root ordering (`prepare_root`): the table move first, then every
    /// other root move by the key of stage 3. When the node limit ends it
    /// the root keeps its static order.
    fn order_root(&mut self) {
        let n = self.root_moves.len();
        if n < 2 || self.stopped() {
            return;
        }
        let tt_move = self.tt.probe(self.pos.key()).map(|h| h.mv).unwrap_or(Move::NULL);
        let mut keys = vec![0i32; n];
        for (i, key) in keys.iter_mut().enumerate() {
            let m = self.root_moves[i].mv;
            if m == tt_move {
                *key = i32::MAX;
                continue;
            }
            match self.evaluate_child(m, [Move::NULL; 2]) {
                Some(k) => *key = k,
                None => return,
            }
        }
        let mut order: Vec<usize> = (0..n).collect();
        order.sort_by(|&a, &b| keys[b].cmp(&keys[a]).then(a.cmp(&b)));
        let sorted = order.iter().map(|&i| self.root_moves[i]).collect();
        self.root_moves = sorted;
    }

    /// Stage 3: the ordering keys of the moves `list[from..]` (in
    /// generation order). False when the search has to stop.
    fn evaluate_rest(&mut self, list: &MoveList, scores: &mut [i32; MAX_MOVES], from: usize, killers: [Move; 2]) -> bool {
        for (j, &m) in list.iter().enumerate().skip(from) {
            match self.evaluate_child(m, killers) {
                Some(k) => scores[j] = k,
                None => return false,
            }
        }
        true
    }

    /// Below the horizon: the quiescence search of the pack, or the
    /// alpha-beta one (whose stand pat is the heavy evaluation).
    #[inline]
    fn horizon(&mut self, ply: usize, last_to: Square, alpha: i32, beta: i32) -> i32 {
        if self.tree.cfg.qs_check_plies > 0 {
            self.knowledge_quiescence(ply, 0, last_to, alpha, beta)
        } else {
            self.quiescence(ply, 0, last_to, alpha, beta)
        }
    }

    /// The search below the root (see the module documentation).
    /// `cut_node`: the position is expected to fail high.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn knowledge_negamax(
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
            return self.horizon(ply, last_to, alpha, beta);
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

        let cfg = self.tree.cfg;
        // Pack 2: reverse futility pruning, far above beta near the horizon
        // (not in a decided position, where it would cut the mating moves).
        if cfg.rfp && !is_pv && !in_check && depth <= KN_RFP_MAX_DEPTH && beta.abs() < MATE_BOUND {
            let eval = self.static_eval();
            let margin = KN_RFP_MARGIN * depth;
            if eval.abs() < KN_DECIDED_EVAL && eval - margin >= beta {
                return eval - margin;
            }
        }

        // Null move: if passing still holds beta, a real move will too.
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
            self.tree.ext[ply + 1] = self.tree.ext[ply];
            self.pos.make_null_move();
            self.count_node();
            let score = -self.knowledge_negamax(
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

        let mut list = MoveList::new();
        generate_legal(&self.pos, &mut list);
        if list.is_empty() {
            return if in_check { -MATE_SCORE + ply as i32 } else { self.draw_value() };
        }
        let n = list.len();

        // Pack 2: a single reply costs no depth.
        let mut ext_here = self.tree.ext[ply];
        if cfg.single_reply_ext && n == 1 && (ext_here & 0x0F) < KN_MAX_SINGLE_EXT {
            depth += 1;
            ext_here += 1;
        }

        let killers = self.killers.get(ply);
        let min_depth = if is_pv { cfg.order_pv_min_depth } else { cfg.order_min_depth };
        let staged = !in_check
            && depth >= min_depth
            && (cfg.order_nodes == OrderNodes::All || is_pv || !cut_node);
        let mut scores = [0i32; MAX_MOVES];
        // Moves before `front` are ordered already (stages 1 and 2); stage
        // 3 orders the rest when it is reached.
        let mut front = n;
        let stages = if depth >= 2 { cfg.stages_deep } else { cfg.stages };
        if staged && stages <= 1 {
            // Screening variant: every move is evaluated before the first
            // is searched; the table move still goes first.
            if !self.evaluate_rest(&list, &mut scores, 0, killers) {
                return 0;
            }
            if let Some(t) = list.iter().position(|&m| m == tt_move) {
                scores[t] = SCORE_TT_MOVE;
            }
        } else if staged {
            front = 0;
            for (i, &m) in list.iter().enumerate() {
                scores[i] = if m == tt_move {
                    SCORE_TT_MOVE
                } else if stages >= 3
                    && m.is_capture()
                    && !matches!(m.promotion(), Some(p) if p != PieceType::Queen)
                    && see(&self.pos, m) >= 0
                {
                    move_score(&self.pos, m, Move::NULL, [Move::NULL; 2], 0, None)
                } else {
                    i32::MIN
                };
                if scores[i] != i32::MIN {
                    front += 1;
                }
            }
        } else {
            score_moves(
                &self.pos,
                &list,
                &mut scores,
                tt_move,
                killers,
                self.params.killer_slots,
                Some(&*self.history),
            );
        }

        // Vision: only so many quiet moves are looked at.
        let quiet_limit = if in_check { i32::MAX } else { self.params.quiet_limit.at(depth) };
        let side = self.pos.side_to_move();
        let orig_alpha = alpha;
        let mut best = -INFINITY;
        let mut best_move = Move::NULL;
        let mut move_count = 0usize;
        let mut quiet_count = 0i32;
        let mut tried_quiets = [Move::NULL; MAX_QUIETS_TRACKED];
        let mut tried_len = 0usize;
        let recapture_allowed = cfg.recapture_ext
            && (ext_here >> 4) < KN_MAX_RECAPTURE_EXT
            && self.pos.last_move().is_some_and(|l| l.is_capture());

        for i in 0..n {
            if i == front && !self.evaluate_rest(&list, &mut scores, front, killers) {
                return 0;
            }
            let m = pick_next(&mut list, &mut scores, i);
            let quiet = !m.is_capture() && !m.is_promotion();
            if quiet {
                quiet_count += 1;
                if quiet_count > quiet_limit && best > -MATE_BOUND {
                    continue;
                }
            }
            let is_killer =
                quiet && (m == killers[0] || (self.params.killer_slots >= 2 && m == killers[1]));
            // Pack 3: a recapture on the same square that holds material.
            let mut extension = 0;
            let mut ext_child = ext_here;
            if recapture_allowed && m.is_capture() && m.to_sq() == last_to && see(&self.pos, m) >= 0 {
                extension = 1;
                ext_child += 0x10;
            }
            if !self.may_enter_node() {
                return 0;
            }
            self.tree.ext[ply + 1] = ext_child;
            self.pos.make_move(m);
            self.count_node();
            move_count += 1;
            let new_depth = depth - 1 + extension;
            let to = m.to_sq();

            let mut score;
            if move_count == 1 {
                score = -self.knowledge_negamax(new_depth, ply + 1, -beta, -alpha, is_pv, true, to, !is_pv && !cut_node);
            } else {
                let mut reduction = 0;
                if depth >= LMR_MIN_DEPTH
                    && quiet
                    && !in_check
                    && move_count > LMR_MIN_MOVES + is_pv as usize
                    && !self.pos.in_check()
                {
                    let table = if cfg.lmr_deep {
                        lmr_reduction_deep(depth, move_count)
                    } else {
                        lmr_reduction(depth, move_count)
                    };
                    reduction = (table - is_pv as i32 - is_killer as i32).clamp(0, (new_depth - 1).max(0));
                }
                score = -self.knowledge_negamax(new_depth - reduction, ply + 1, -alpha - 1, -alpha, false, true, to, true);
                if reduction > 0 && score > alpha && !self.stopped() {
                    score = -self.knowledge_negamax(new_depth, ply + 1, -alpha - 1, -alpha, false, true, to, !cut_node);
                }
                if is_pv && score > alpha && score < beta && !self.stopped() {
                    score = -self.knowledge_negamax(new_depth, ply + 1, -beta, -alpha, true, true, to, false);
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
