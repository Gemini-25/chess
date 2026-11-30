//! One MCTS search (docs/m3-families.md 7.4 to 7.11).
//!
//! A playout:
//!
//! 1. select: from the root, on the tree statistics alone (the board does
//!    not move), down to the end position E: a child not entered yet, or a
//!    position the playout does not go below (a draw by the rules, a
//!    static or proven position, a closed position);
//! 2. move the board: back to depth `min(c - 1, k - 1)` (c: positions in
//!    common with the board's path, k: plies to E) and forward to E, so E
//!    is always entered again; every move made is one node under the
//!    counting rule `Rewalk` (only the move into E under `LeafOnly`);
//! 3. the leaf: a new E is judged by the rules, valued (quiescence or, with
//!    the pack, verification) and expanded; a stored E gives its value
//!    again;
//! 4. backup along the path: visits, sum, mixed value, proofs.
//!
//! A playout that hits the node limit (or `stop`) while moving the board or
//! valuing the leaf is dropped and leaves the tree as it was; its nodes
//! count. The board is not taken back to the root between playouts.
//!
//! Backup at a position A, with the sample r seen by the side that moved
//! into A:
//!
//! ```text
//! visits(A) += 1, sum(A) += clamp(r, -Q_MAX, Q_MAX), avg = sum / visits
//! V(A) = avg                                         (no visited child)
//! V(A) = (MIX * avg + (1000 - MIX) * mm) / 1000      mm = -max V(visited child)
//! A child is a proven win                 -> A is a proven loss (shortest mate)
//! every stub has a node, all proven losses -> A is a proven win  (longest mate)
//! ```
//!
//! The root decision, the reported score and line, the style candidates and
//! the fallback move are at the end of this file.

use crate::eval::{see, EVAL_LIMIT};
use crate::family::alphabeta::search::{Searcher, INFINITY};
use crate::family::common::budget::Budget;
use crate::family::common::driver::{CoreOutcome, StopReason};
use crate::family::common::scale::{cp_to_q, q_to_cp, Q_MAX, Q_PROVEN};
use crate::family::common::style::{StyleCandidate, StyleOff, StyleOutcome, STYLE_MAX_ABS_SCORE_CP};
use crate::family::human::select::known_bare_king_rules;
use crate::family::{Score, SearchInfo, MATE_BOUND, MATE_SCORE, MAX_PLY};
use crate::movegen::MoveList;
use crate::position::Position;
use crate::types::{Color, Move};
use crate::tuning::{self, Knob};

use super::leaf::{by_rules, Ended, LeafCache};
use super::prior::PriorOpts;
use super::report::report_cp;
use super::pack::{
    verify_depth, verify_room, MCTS_ROOT_VERIFY_SHARE, MCTS_VERIFY_MAX_LOWER, MCTS_VERIFY_MIN_ROOM,
    MCTS_VERIFY_PRUNE_Q, ROOT_VERIFY_DEPTH,
};
use super::select::{choose, Pick, Puct, Widening};
use super::tree::{Node, State, Store, Tree, FULL, NONE, NO_INIT};
use super::{CountRule, MctsConfig};

/// Deepest tree ply that is expanded: a leaf there stays `Static`.
pub const MCTS_MAX_TREE_PLY: usize = MAX_PLY - 24;
/// A root child needs this share (permille) of the most visited child's
/// visits to be played.
pub const MCTS_ROOT_FLOOR_PERMILLE: u64 = 250;
/// Style candidates need at least this many visits...
pub const MCTS_STYLE_MIN_VISITS: u32 = 8;
/// ... and the search at least this many playouts.
pub const MCTS_STYLE_MIN_PLAYOUTS: u64 = 64;
/// Progress reports at 64, 128, 256, ... playouts.
pub const MCTS_INFO_FIRST_PLAYOUTS: u64 = 64;
/// `go depth d` allows `1 << min(d + 3, MCTS_PLAYOUT_CAP_LOG2)` playouts.
pub const MCTS_PLAYOUT_CAP_LOG2: u32 = 24;
/// Polls of the wall clock (soft deadline), in nodes.
const CHECK_INTERVAL_SHIFT: u32 = 10;

/// Playouts allowed by a nominal depth limit (`go depth d`).
pub fn playout_cap(max_depth: u32) -> u64 {
    1u64 << (max_depth.saturating_add(3)).min(MCTS_PLAYOUT_CAP_LOG2)
}

/// Counts of one search (the `playouts` and `verifynodes` info lines).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RunStats {
    /// Completed playouts.
    pub playouts: u64,
    /// Playouts dropped at the node limit or a stop after they had used
    /// at least one node.
    pub dropped: u64,
    /// Nodes of moving the board (and of `MCTS_EXPAND_EVAL`).
    pub walk: u64,
    /// Quiescence nodes of the leaves (not of the verification).
    pub leaf_q: u64,
    /// Every node of the verification (tree and root).
    pub verify: u64,
    /// Nodes of the verification in the tree.
    pub tree_verify: u64,
    /// Nodes of the root verification.
    pub root_verify: u64,
    /// Depth of the last completed round of the root verification.
    pub rootverify: u32,
    /// Plies the tree verification was made shallower by (a verification
    /// cut by the share cap lowers every depth by one).
    pub verify_lowered: u32,
    /// Tree verifications cut by the share cap (their nodes count, their
    /// value is not used).
    pub verify_cut: u32,
    /// Nodes of a kept tree at the start (`MCTS_TREE_REUSE`; 0: a new tree).
    pub kept: usize,
    /// Stored nodes, accounting bytes, full flag at the end.
    pub tree_nodes: usize,
    pub tree_bytes: u64,
    pub tree_full: bool,
}

/// Where a playout ends.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum End {
    /// A child not entered yet: stub `stub` of node `parent`.
    New { parent: u32, stub: usize },
    /// A stored position that gives `sample` again.
    Old { node: u32, sample: i32 },
}

/// The value of a newly entered position.
#[derive(Clone, Copy, Debug)]
struct Leaf {
    state: State,
    /// Seen by the side that moved into the position.
    q: i32,
    mate_plies: u8,
    refuted: bool,
    store: Store,
}

/// The root decision.
#[derive(Clone, Debug)]
pub(crate) struct Decision {
    pub mv: Move,
    /// Internal score (`MATE_SCORE - plies` for proven mates).
    pub score: i32,
    pub pv: Vec<Move>,
    /// Absolute stub index of the move (`None`: fallback).
    pub stub: Option<usize>,
    pub proven: bool,
}

/// One search on an embedded alpha-beta searcher.
pub(crate) struct Run<'r, 'a> {
    pub s: &'r mut Searcher<'a>,
    pub tree: &'r mut Tree,
    pub cache: &'r mut LeafCache,
    pub cfg: MctsConfig,
    pub widening: Widening,
    pub puct: Puct,
    pub pack_level: u8,
    pub budget: Budget,
    pub playout_cap: u64,
    /// The player's draw value (centipawns, the player's view).
    pub draw_score: i32,
    pub style_window: i32,
    pub stats: RunStats,
    root_pos: Position,
    root_side: Color,
    /// Root noise of every root stub (in stub order).
    root_noise: Vec<i32>,
    /// Noisy static evaluation of the root (fallback, first FPU).
    root_eval: i32,
    /// Moves from the root to where the board is.
    board: Vec<Move>,
    /// The path of the playout being selected.
    path: Vec<u32>,
    moves: Vec<Move>,
    opens: Vec<(u32, u16)>,
    scratch: Vec<(Move, u16)>,
    scratch_init: Vec<i32>,
    legal: MoveList,
    stop: Option<StopReason>,
    /// Plies all verification depths are lower by (share cap reached).
    lowered: i32,
    prior_opts: PriorOpts,
}

impl<'r, 'a> Run<'r, 'a> {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        s: &'r mut Searcher<'a>,
        tree: &'r mut Tree,
        cache: &'r mut LeafCache,
        cfg: MctsConfig,
        widening: Widening,
        pack_level: u8,
        budget: Budget,
        playout_cap: u64,
        draw_score: i32,
        style_window: i32,
    ) -> Run<'r, 'a> {
        let root_pos = s.pos().clone();
        let root_side = root_pos.side_to_move();
        let prior_opts = PriorOpts {
            rule: cfg.prior_rule,
            bare_king: if cfg.prior_bare_king { known_bare_king_rules(s.eval) } else { 0 },
        };
        Run {
            s,
            tree,
            cache,
            cfg,
            widening,
            puct: Puct { c_puct: cfg.c_puct, fpu_reduction: cfg.fpu_reduction, root_fpu_base: 0 },
            pack_level,
            budget,
            playout_cap,
            draw_score,
            style_window,
            stats: RunStats::default(),
            root_pos,
            root_side,
            root_noise: Vec::new(),
            root_eval: 0,
            board: Vec::new(),
            path: Vec::new(),
            moves: Vec::new(),
            opens: Vec::new(),
            scratch: Vec::new(),
            scratch_init: Vec::new(),
            legal: MoveList::new(),
            stop: None,
            lowered: 0,
            prior_opts,
        }
    }

    /// The number of root moves.
    pub fn root_count(&self) -> usize {
        self.tree.nodes.first().map_or(0, |n| n.stub_len as usize)
    }

    /// Builds the root (unless a kept tree already has one) from
    /// `root_moves` (legal, generation order).
    pub fn set_root(&mut self, root_moves: &[Move]) {
        self.stats.kept = self.tree.nodes.len();
        if self.tree.nodes.is_empty() {
            super::prior::root_priors(&self.root_pos, root_moves, self.s.eval, self.prior_opts, &mut self.scratch);
            let scratch = std::mem::take(&mut self.scratch);
            self.tree.push(Node::ROOT, &scratch, &[]);
            self.scratch = scratch;
        }
        let mut pos = self.root_pos.clone();
        self.root_noise.clear();
        for i in self.tree.stub_range(0) {
            pos.make_move(self.tree.stubs[i].mv);
            self.root_noise.push(self.s.noise.root(pos.key()));
            pos.unmake_move();
        }
        self.root_eval = self.s.static_eval();
        self.puct.root_fpu_base = cp_to_q(self.root_eval) as i64;
    }

    /// The whole search.
    pub fn search(&mut self) -> CoreOutcome {
        self.s.poll();
        if self.pack_level > 0 && !self.s.stopped() {
            self.root_verify();
        }
        let mut block = 0u64;
        loop {
            if self.s.stopped() {
                break;
            }
            if self.tree.nodes[0].state.proven() {
                self.stop = Some(StopReason::Depth);
                break;
            }
            if self.stats.playouts >= self.playout_cap {
                self.stop = Some(StopReason::Depth);
                break;
            }
            let nodes = self.s.nodes();
            if self.stats.playouts > 0 && nodes >= self.budget.soft {
                self.stop = Some(StopReason::Budget);
                break;
            }
            if nodes >> CHECK_INTERVAL_SHIFT > block {
                block = nodes >> CHECK_INTERVAL_SHIFT;
                if self.s.soft_expired() {
                    self.stop = Some(StopReason::Time);
                    break;
                }
            }
            if !self.playout() {
                break;
            }
        }
        let stop = self.stop.or(self.s.stop_reason()).unwrap_or(StopReason::Depth);
        let d = self.decide();
        let style = self.style_outcome(&d);
        self.stats.tree_nodes = self.tree.nodes.len();
        self.stats.tree_bytes = self.tree.bytes();
        self.stats.tree_full = self.tree.full;
        CoreOutcome {
            best_move: d.mv,
            score: d.score,
            depth: d.pv.len() as u32,
            pv: d.pv,
            nodes: self.s.nodes(),
            qnodes: self.s.qnodes(),
            style_nodes: 0,
            stop,
            style,
        }
    }

    /// One playout; false when the search ends.
    fn playout(&mut self) -> bool {
        let Some(end) = self.select() else {
            // Nothing to choose at the root (closed or proven).
            self.stop = Some(StopReason::Depth);
            return false;
        };
        let before = self.s.nodes();
        let leaf = if !self.move_board() {
            None
        } else {
            match end {
                End::New { parent, .. } => self.new_leaf(parent).map(Some),
                End::Old { .. } => Some(None),
            }
        };
        let Some(leaf) = leaf else {
            // Dropped (a playout that got no node at all is not counted).
            if self.s.nodes() > before {
                self.stats.dropped += 1;
            }
            return false;
        };
        self.commit(end, leaf);
        self.stats.playouts += 1;
        let n = self.stats.playouts;
        if n >= MCTS_INFO_FIRST_PLAYOUTS && n.is_power_of_two() {
            let d = self.decide();
            let info = SearchInfo {
                depth: d.pv.len() as u32,
                score: Score::from_internal(d.score),
                nodes: self.s.nodes(),
                pv: d.pv,
            };
            self.s.report_info(&info);
        }
        true
    }

    /// Step 1: the path to the end position (`None`: the root itself ends).
    fn select(&mut self) -> Option<End> {
        self.path.clear();
        self.moves.clear();
        self.opens.clear();
        let mut n = 0u32;
        self.path.push(0);
        loop {
            let node = self.tree.nodes[n as usize];
            let mut opened = node.opened;
            if !self.tree.full && opened < self.widening.target(node.visits, node.stub_len) {
                opened += 1;
            }
            let pick = choose(self.tree, n, opened, &self.puct);
            let stub = match pick {
                Pick::Child(i) => i,
                Pick::Open(i) => {
                    opened += 1;
                    i
                }
                Pick::Proven | Pick::Closed => {
                    if opened != node.opened {
                        self.opens.push((n, opened));
                    }
                    if n == 0 {
                        return None;
                    }
                    let sample = if pick == Pick::Proven {
                        Q_PROVEN - self.longest_lost_child(n) as i32
                    } else {
                        node.leaf_q
                    };
                    return Some(End::Old { node: n, sample });
                }
            };
            if opened != node.opened {
                self.opens.push((n, opened));
            }
            let st = self.tree.stubs[stub];
            self.moves.push(st.mv);
            if st.node == NONE {
                return Some(End::New { parent: n, stub });
            }
            let c = st.node;
            self.path.push(c);
            let cn = self.tree.nodes[c as usize];
            let sample = match cn.state {
                State::Expanded => {
                    n = c;
                    continue;
                }
                State::ProvenWin => Q_PROVEN - cn.mate_plies as i32,
                State::ProvenLoss => -(Q_PROVEN - cn.mate_plies as i32),
                State::Terminal | State::Static => cn.leaf_q,
            };
            return Some(End::Old { node: c, sample });
        }
    }

    /// Largest mate distance among the children of `n` (all proven losses).
    fn longest_lost_child(&self, n: u32) -> u8 {
        self.tree
            .stub_range(n)
            .filter(|&i| self.tree.stubs[i].has_node())
            .map(|i| self.tree.nodes[self.tree.stubs[i].node as usize].mate_plies)
            .max()
            .unwrap_or(0)
    }

    /// Step 2: brings the board to the end of `moves` (false: the node
    /// limit or a stop came first).
    fn move_board(&mut self) -> bool {
        let k = self.moves.len();
        let common = self.board.iter().zip(&self.moves).take_while(|(a, b)| a == b).count();
        let j = common.min(k - 1);
        while self.board.len() > j {
            self.s.leave();
            self.board.pop();
        }
        for i in j..k {
            let m = self.moves[i];
            if self.cfg.count_rule == CountRule::Rewalk || i + 1 == k {
                if !self.s.enter(m) {
                    return false;
                }
                self.stats.walk += 1;
            } else {
                self.s.walk(m);
            }
            self.board.push(m);
        }
        if self.cfg.check_board {
            let mut p = self.root_pos.clone();
            for &m in &self.moves {
                p.make_move(m);
            }
            assert_eq!(p.key(), self.s.pos().key(), "board out of step with the path");
        }
        !self.s.stopped()
    }

    /// Q of a draw for the side that moved into a position at tree ply
    /// `ply`.
    fn draw_q(&self, ply: usize) -> i32 {
        let mover_is_player = ply % 2 == 1;
        cp_to_q(if mover_is_player { self.draw_score } else { -self.draw_score })
    }

    /// Q (seen by the mover into the position) of a search value `v` seen
    /// by the side to move; mate scores give `±Q_MAX` (not a proof).
    fn value_q(v: i32) -> i32 {
        if v >= MATE_BOUND {
            -Q_MAX
        } else if v <= -MATE_BOUND {
            Q_MAX
        } else {
            -cp_to_q(v)
        }
    }

    /// Best V among the visited children of `n`.
    fn best_visited_child(&self, n: u32) -> Option<i64> {
        let node = &self.tree.nodes[n as usize];
        let start = node.stub_start as usize;
        (start..start + node.opened as usize)
            .filter(|&i| self.tree.stubs[i].has_node())
            .map(|i| &self.tree.nodes[self.tree.stubs[i].node as usize])
            .filter(|c| c.visits > 0)
            .map(|c| c.value as i64)
            .max()
    }

    /// Step 3 for a new position (the board is there); `None` when the
    /// playout is dropped. Fills `scratch` (and `scratch_init`) with the
    /// stubs of an expanded position.
    fn new_leaf(&mut self, parent: u32) -> Option<Leaf> {
        let ply = self.moves.len();
        self.scratch.clear();
        self.scratch_init.clear();
        let ended = by_rules(self.s.pos(), ply, &mut self.legal);
        let simple = |state, q, mate_plies, store| Leaf { state, q, mate_plies, refuted: false, store };
        match ended {
            Some(Ended::Draw) => {
                return Some(simple(State::Terminal, self.draw_q(ply), 0, self.tree.store_rule(0)));
            }
            Some(Ended::Mated) => {
                let mate = ply.min(u8::MAX as usize) as u8;
                return Some(simple(State::ProvenWin, Q_MAX, mate, self.tree.store_rule(0)));
            }
            None => {}
        }
        let at_limit = ply >= MCTS_MAX_TREE_PLY;
        let store = self.tree.store_rule(if at_limit { 0 } else { self.legal.len() });
        let depth = if at_limit {
            0
        } else {
            (verify_depth(self.pack_level, ply - 1) - self.lowered).max(0)
        };
        let verified = if depth >= 1 { self.verify_leaf(depth, ply) } else { None };
        if self.s.stopped() {
            return None;
        }
        let v = if let Some(v) = verified { v } else { self.leaf_value(parent, ply, at_limit) };
        if self.s.stopped() {
            return None;
        }
        let q = Self::value_q(v);
        let refuted = verified.is_some()
            && self.best_visited_child(parent).is_some_and(|b| (q as i64) < b - MCTS_VERIFY_PRUNE_Q);
        let state = if at_limit || store == Store::NodeOnly { State::Static } else { State::Expanded };
        if state == State::Expanded && store == Store::Full {
            let moves: Vec<Move> = self.legal.as_slice().to_vec();
            super::prior::priors_opt(self.s.pos(), &moves, self.s.eval, self.prior_opts, &mut self.scratch);
            if self.cfg.qprior > 0 {
                if !self.qsearch_priors(v, ply) {
                    return None;
                }
            } else if self.cfg.expand_eval && !self.expand_eval() {
                return None;
            }
        }
        Some(Leaf { state, q, mate_plies: 0, refuted, store })
    }

    /// The window of a new leaf's search below `parent` (lever W): its
    /// parent's value (seen by the side to move at the leaf) plus or minus
    /// `leaf_window` centipawns; the full window when the lever is off.
    fn leaf_window(&self, parent: u32) -> (i32, i32) {
        let w = self.cfg.leaf_window;
        if w <= 0 {
            return (-INFINITY, INFINITY);
        }
        let p = &self.tree.nodes[parent as usize];
        let center = if p.visits > 0 { q_to_cp(p.value) } else { -self.root_eval }.clamp(-EVAL_LIMIT, EVAL_LIMIT);
        (center - w, center + w)
    }

    /// The value of a new leaf (the board is there) seen by its side to
    /// move: the quiescence search (lever C: without losing captures) or,
    /// with lever R1, an alpha-beta search of `leaf_depth`, in the window
    /// of `leaf_window`. The leaf cache holds exact quiescence values only
    /// (a value on the window's edge is a bound and is not stored).
    fn leaf_value(&mut self, parent: u32, ply: usize, at_limit: bool) -> i32 {
        let (lo, hi) = self.leaf_window(parent);
        let before = self.s.nodes();
        if self.cfg.leaf_ply && !at_limit {
            let v = self.one_ply(ply, lo, hi);
            self.stats.leaf_q += self.s.nodes() - before;
            return v;
        }
        if self.cfg.leaf_depth >= 1 && !at_limit {
            let v = self.s.negamax_here(self.cfg.leaf_depth, ply, lo, hi);
            self.stats.leaf_q += self.s.nodes() - before;
            return v;
        }
        let tag = LeafCache::tag(self.s.pos(), self.root_side);
        if let Some(v) = self.cfg.use_cache.then(|| self.cache.probe(tag, self.root_side)).flatten() {
            return v;
        }
        let v = if self.cfg.leaf_see {
            self.s.qsearch_see_here(ply, lo, hi)
        } else {
            self.s.qsearch_here(ply, lo, hi)
        };
        self.stats.leaf_q += self.s.nodes() - before;
        if !self.s.stopped() && self.cfg.use_cache && v > lo && v < hi {
            self.cache.store(tag, self.root_side, v);
        }
        v
    }

    /// `MCTS_LEAF_PLY` (lever R1): a fail-soft alpha-beta search of one ply
    /// at the new leaf (the board is there; `legal` holds its moves): every
    /// legal move, highest raw prior first (ties: generation order), each
    /// valued by the quiescence search below it (lever C applies), in the
    /// window `(lo, hi)`. Seen by the side to move at the leaf; 0 when the
    /// search stops.
    fn one_ply(&mut self, ply: usize, lo: i32, hi: i32) -> i32 {
        let pos = self.s.pos();
        let ph = crate::family::human::select::phase(pos);
        let mut order: Vec<(i32, usize, Move)> = self
            .legal
            .as_slice()
            .iter()
            .enumerate()
            .map(|(i, &m)| (super::prior::raw_prior(pos, m, &self.s.eval.pst, ph), i, m))
            .collect();
        order.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
        let mut alpha = lo;
        let mut best = -INFINITY;
        for (_, _, m) in order {
            if !self.s.enter(m) {
                return 0;
            }
            let v = if self.cfg.leaf_see {
                -self.s.qsearch_see_here(ply + 1, -hi, -alpha)
            } else {
                -self.s.qsearch_here(ply + 1, -hi, -alpha)
            };
            self.s.leave();
            if self.s.stopped() {
                return 0;
            }
            if v > best {
                best = v;
                if v > alpha {
                    alpha = v;
                    if alpha >= hi {
                        break;
                    }
                }
            }
        }
        best
    }

    /// The pack's verification of a new leaf at tree ply `ply` (the board
    /// is there) to `depth`. The tree verification never takes more than
    /// `MCTS_VERIFY_SHARE_CAP` of the move's nodes: the search runs under a
    /// node limit of the room that is left (`verify_room`). `None`: no
    /// verification (no room, or the search hit the room and was cut; its
    /// nodes count, its value is dropped and every verification depth is
    /// one ply lower from then on), or the search stopped.
    fn verify_leaf(&mut self, depth: i32, ply: usize) -> Option<i32> {
        let start = self.s.nodes();
        let room = verify_room(start, self.stats.tree_verify);
        if room < MCTS_VERIFY_MIN_ROOM {
            return None;
        }
        let limit = self.budget.hard;
        let cap = start.saturating_add(room).min(limit);
        self.s.set_node_limit(cap);
        let v = self.s.negamax_here(depth, ply, -INFINITY, INFINITY);
        self.s.set_node_limit(limit);
        let used = self.s.nodes() - start;
        self.stats.verify += used;
        self.stats.tree_verify += used;
        if !self.s.stopped() {
            return Some(v);
        }
        if cap < limit && self.s.stop_reason() == Some(StopReason::Nodes) {
            // Cut by the share, not by the move's own limit.
            self.s.resume_after_node_limit();
            self.stats.verify_cut += 1;
            if self.lowered < MCTS_VERIFY_MAX_LOWER {
                self.lowered += 1;
                self.stats.verify_lowered = self.lowered as u32;
            }
        }
        None
    }

    /// `MCTS_EXPAND_EVAL`: enters the first children of the new position
    /// (one node each) and keeps their static evaluation as their initial
    /// value. False when the playout is dropped.
    fn expand_eval(&mut self) -> bool {
        let n0 = self.widening.target(1, self.scratch.len() as u16) as usize;
        self.scratch_init.clear();
        self.scratch_init.resize(self.scratch.len(), NO_INIT);
        for i in 0..n0 {
            let m = self.scratch[i].0;
            let exchange = if m.is_capture() { see(self.s.pos(), m).min(0) } else { 0 };
            if !self.s.enter(m) {
                return false;
            }
            self.stats.walk += 1;
            let v = -self.s.static_eval() + exchange;
            self.s.leave();
            if self.s.stopped() {
                return false;
            }
            self.scratch_init[i] = cp_to_q(v);
        }
        true
    }

    /// `MCTS_QPRIOR_CHILDREN` (lever P): enters the first children of the
    /// new position (by raw prior; one node each) and values them by a
    /// quiescence search in a window of 200 centipawns around the leaf's
    /// value `v` (seen by the side to move here); they move ahead of the
    /// others in the order of that value (ties: raw order) and the priors
    /// are given again by rank. With `MCTS_EXPAND_EVAL` the values are the
    /// children's initial values. False when the playout is dropped.
    fn qsearch_priors(&mut self, v: i32, ply: usize) -> bool {
        const WINDOW: i32 = 200;
        let k = (self.cfg.qprior as usize).min(self.scratch.len());
        let lo = (v.clamp(-EVAL_LIMIT, EVAL_LIMIT) - WINDOW).max(-INFINITY + 1);
        let hi = (v.clamp(-EVAL_LIMIT, EVAL_LIMIT) + WINDOW).min(INFINITY - 1);
        let mut values = Vec::with_capacity(k);
        for i in 0..k {
            let m = self.scratch[i].0;
            if !self.s.enter(m) {
                return false;
            }
            self.stats.walk += 1;
            let before = self.s.nodes();
            let c = if self.cfg.leaf_see {
                -self.s.qsearch_see_here(ply + 1, -hi, -lo)
            } else {
                -self.s.qsearch_here(ply + 1, -hi, -lo)
            };
            self.stats.leaf_q += self.s.nodes() - before;
            self.s.leave();
            if self.s.stopped() {
                return false;
            }
            values.push(c);
        }
        let mut order: Vec<usize> = (0..k).collect();
        order.sort_by(|&a, &b| values[b].cmp(&values[a]).then(a.cmp(&b)));
        let moves: Vec<Move> =
            order.iter().map(|&i| self.scratch[i].0).chain(self.scratch[k..].iter().map(|st| st.0)).collect();
        let priors = super::prior::rank_priors(moves.len());
        self.scratch.clear();
        self.scratch.extend(moves.into_iter().zip(priors));
        self.scratch_init.clear();
        if self.cfg.expand_eval {
            self.scratch_init.extend(order.iter().map(|&i| cp_to_q(values[i])));
            self.scratch_init.resize(self.scratch.len(), NO_INIT);
        }
        true
    }

    /// Step 4: stores a new position and backs the sample up.
    fn commit(&mut self, end: End, leaf: Option<Leaf>) {
        for &(n, opened) in &self.opens {
            self.tree.nodes[n as usize].opened = opened;
        }
        match end {
            End::Old { node, sample } => self.backup(node, sample),
            End::New { parent, stub } => {
                let leaf = leaf.expect("a new position has a leaf value");
                let sample = match leaf.state {
                    State::ProvenWin => Q_PROVEN - leaf.mate_plies as i32,
                    _ => leaf.q,
                };
                if leaf.store == Store::Nothing {
                    self.tree.stubs[stub].node = FULL;
                    self.tree.full = true;
                    self.backup(parent, -sample);
                    return;
                }
                let node = Node {
                    mv: self.tree.stubs[stub].mv,
                    parent,
                    leaf_q: leaf.q,
                    ply: self.moves.len().min(u8::MAX as usize) as u8,
                    state: leaf.state,
                    mate_plies: leaf.mate_plies,
                    refuted: leaf.refuted,
                    ..Node::ROOT
                };
                let index = if leaf.state == State::Expanded {
                    self.tree.push(node, &self.scratch, &self.scratch_init)
                } else {
                    self.tree.push(node, &[], &[])
                };
                self.tree.stubs[stub].node = index;
                self.backup(index, sample);
            }
        }
    }

    /// Backs `sample` (seen by the mover into `from`) up to the root.
    pub(super) fn backup(&mut self, from: u32, sample: i32) {
        let mut n = from;
        let mut r = sample as i64;
        loop {
            self.update(n, r);
            let parent = self.tree.nodes[n as usize].parent;
            if parent == NONE {
                break;
            }
            n = parent;
            r = -r;
        }
    }

    /// The backup rule at one position (see the module documentation).
    fn update(&mut self, n: u32, r: i64) {
        let mix = self.cfg.mix_avg_permille;
        let node = self.tree.nodes[n as usize];
        let visits = node.visits + 1;
        let sum_q = node.sum_q + r.clamp(-(Q_MAX as i64), Q_MAX as i64);
        let avg = sum_q / visits as i64;
        let (mut state, mut value, mut mate) = (node.state, node.value as i64, node.mate_plies);
        match node.state {
            State::ProvenWin | State::ProvenLoss => {}
            State::Terminal | State::Static => value = avg,
            State::Expanded => {
                let start = node.stub_start as usize;
                let mut best: Option<i64> = None;
                let mut win: Option<u8> = None;
                let mut all_lost = node.stub_len > 0 && node.opened == node.stub_len;
                let mut longest = 0u8;
                for i in start..start + node.opened as usize {
                    let st = self.tree.stubs[i];
                    if !st.has_node() {
                        all_lost = false;
                        continue;
                    }
                    let c = &self.tree.nodes[st.node as usize];
                    if c.visits > 0 {
                        best = Some(best.map_or(c.value as i64, |b| b.max(c.value as i64)));
                    }
                    match c.state {
                        State::ProvenWin => {
                            win = Some(win.map_or(c.mate_plies, |w| w.min(c.mate_plies)));
                            all_lost = false;
                        }
                        State::ProvenLoss => longest = longest.max(c.mate_plies),
                        _ => all_lost = false,
                    }
                }
                if let Some(w) = win {
                    state = State::ProvenLoss;
                    mate = w;
                    value = -((Q_PROVEN - w as i32) as i64);
                } else if all_lost {
                    state = State::ProvenWin;
                    mate = longest;
                    value = (Q_PROVEN - longest as i32) as i64;
                } else if let Some(b) = best {
                    value = (mix * avg + (1000 - mix) * -b) / 1000;
                } else {
                    value = avg;
                }
            }
        }
        let node = &mut self.tree.nodes[n as usize];
        node.visits = visits;
        node.sum_q = sum_q;
        node.state = state;
        node.value = value as i32;
        node.mate_plies = mate;
    }

    // ----- family pack: the root verification ---------------------------------

    /// The root verification (see `pack`).
    fn root_verify(&mut self) {
        let level = self.pack_level.min(3) as usize;
        let max_depth = tuning::value_at(Knob::McRootDepth, level, ROOT_VERIFY_DEPTH[level] as i64) as u32;
        let targets: Vec<usize> = self.tree.stub_range(0).filter(|&i| !self.tree.stubs[i].has_node()).collect();
        if max_depth == 0 || targets.is_empty() {
            return;
        }
        let hard = self.budget.hard;
        let limited = hard != u64::MAX;
        let start = self.s.nodes();
        if limited {
            let root_share = tuning::value(Knob::McRootShare, MCTS_ROOT_VERIFY_SHARE as i64) as u64;
            let share = hard / 1000 * root_share + hard % 1000 * root_share / 1000;
            if share <= start {
                return;
            }
            self.s.set_node_limit(share);
        }
        let mut last: Option<(u32, Vec<i32>)> = None;
        // The finished part of an unfinished first round (quiescence values:
        // what a playout would give these children without the pack).
        let mut first_part: Vec<i32> = Vec::new();
        'rounds: for k in 1..=max_depth {
            let mut values = Vec::with_capacity(targets.len());
            for &i in &targets {
                let m = self.tree.stubs[i].mv;
                if !self.s.enter(m) {
                    if k == 1 {
                        first_part = values;
                    }
                    break 'rounds;
                }
                let v = if k == 1 {
                    self.s.qsearch_here(1, -INFINITY, INFINITY)
                } else {
                    self.s.negamax_here(k as i32 - 1, 1, -INFINITY, INFINITY)
                };
                self.s.leave();
                if self.s.stopped() {
                    if k == 1 {
                        first_part = values;
                    }
                    break 'rounds;
                }
                values.push(v);
            }
            last = Some((k, values));
        }
        let used = self.s.nodes() - start;
        self.stats.verify += used;
        self.stats.root_verify += used;
        if limited {
            self.s.set_node_limit(hard);
            self.s.resume_after_node_limit();
        }
        if let Some((k, values)) = last {
            self.stats.rootverify = k;
            for (&i, &v) in targets.iter().zip(&values) {
                self.insert_root_child(i, v);
            }
            let root = &mut self.tree.nodes[0];
            root.opened = root.stub_len;
        } else if !first_part.is_empty() {
            // No round finished (`rootverify=0`): the root children the first
            // round reached keep their quiescence value as their first visit,
            // so the share is not lost.
            for (&i, &v) in targets.iter().zip(&first_part) {
                self.insert_root_child(i, v);
            }
            let reached = targets[first_part.len() - 1] - self.tree.stub_range(0).start + 1;
            let root = &mut self.tree.nodes[0];
            root.opened = root.opened.max(reached as u16);
        }
    }

    /// Gives root stub `i` its first visit with the verification value `v`
    /// (seen by the side to move after the move).
    fn insert_root_child(&mut self, i: usize, v: i32) {
        let m = self.tree.stubs[i].mv;
        let mut pos = self.root_pos.clone();
        pos.make_move(m);
        let mut legal = MoveList::new();
        let (state, q, mate_plies, k) = match by_rules(&pos, 1, &mut legal) {
            Some(Ended::Draw) => (State::Terminal, self.draw_q(1), 0, 0),
            Some(Ended::Mated) => (State::ProvenWin, Q_MAX, 1, 0),
            None => (State::Expanded, Self::value_q(v), 0, legal.len()),
        };
        let store = self.tree.store_rule(k);
        let mut node = Node { mv: m, parent: 0, leaf_q: q, ply: 1, state, mate_plies, ..Node::ROOT };
        let sample = if state == State::ProvenWin { Q_PROVEN - 1 } else { q };
        let index = match store {
            Store::Nothing => {
                self.tree.stubs[i].node = FULL;
                self.tree.full = true;
                self.backup(0, -sample);
                return;
            }
            Store::NodeOnly => {
                node.state = State::Static;
                self.tree.push(node, &[], &[])
            }
            Store::Full => {
                if state == State::Expanded {
                    let moves: Vec<Move> = legal.as_slice().to_vec();
                    let mut stubs = Vec::new();
                    super::prior::priors_opt(&pos, &moves, self.s.eval, self.prior_opts, &mut stubs);
                    self.tree.push(node, &stubs, &[])
                } else {
                    self.tree.push(node, &[], &[])
                }
            }
        };
        self.tree.stubs[i].node = index;
        self.backup(index, sample);
    }

    // ----- the root decision ----------------------------------------------------

    /// The reported form of a root score: on the referee's scale through
    /// the fixed table (decision 5 (a)) when it is on. The move is chosen
    /// on the scores before this map, which keeps their order.
    fn reported(&self, cp: i32) -> i32 {
        if self.cfg.report_table {
            report_cp(cp)
        } else {
            cp
        }
    }

    /// Centipawn score of root stub `i` (it has a node, not proven): its
    /// V on the centipawn scale plus its root noise, within the evaluation
    /// range.
    fn root_cp(&self, i: usize) -> i32 {
        let c = &self.tree.nodes[self.tree.stubs[i].node as usize];
        (q_to_cp(c.value) + self.root_noise[i]).clamp(-EVAL_LIMIT, EVAL_LIMIT)
    }

    /// Reported score of root stub `i` (it has a node, not proven). A move
    /// that ends the game in a draw by the rules (`State::Terminal`) has an
    /// exact value, the draw value (`DrawScore`, contempt included), which
    /// every family reports as it is; the table only corrects the averaged
    /// scores of the other moves (`reported`).
    fn root_reported(&self, i: usize) -> i32 {
        let cp = self.root_cp(i);
        if self.tree.nodes[self.tree.stubs[i].node as usize].state == State::Terminal {
            cp
        } else {
            self.reported(cp)
        }
    }

    /// The line from root stub `i`: then the most visited child with at
    /// least two visits (ties: V, then stub order); at a proven position the
    /// child that proves it.
    fn pv_from(&self, i: usize) -> Vec<Move> {
        let mut pv = vec![self.tree.stubs[i].mv];
        let mut n = self.tree.stubs[i].node;
        while n != NONE && n != FULL && pv.len() < MAX_PLY {
            let node = &self.tree.nodes[n as usize];
            let start = node.stub_start as usize;
            let kids = start..start + node.opened as usize;
            let child = |j: &usize| {
                let st = self.tree.stubs[*j];
                st.has_node().then(|| (*j, &self.tree.nodes[st.node as usize]))
            };
            let next = match node.state {
                // The side to move here mates: the shortest mate.
                State::ProvenLoss => kids
                    .filter_map(|j| child(&j))
                    .filter(|(_, c)| c.state == State::ProvenWin)
                    .min_by(|a, b| a.1.mate_plies.cmp(&b.1.mate_plies).then(a.0.cmp(&b.0)))
                    .map(|(j, _)| j),
                // The side to move here is mated: the longest defence.
                State::ProvenWin => kids
                    .filter_map(|j| child(&j))
                    .max_by(|a, b| a.1.mate_plies.cmp(&b.1.mate_plies).then(b.0.cmp(&a.0)))
                    .map(|(j, _)| j),
                State::Expanded => kids
                    .filter_map(|j| child(&j))
                    .filter(|(_, c)| c.visits >= 2)
                    .max_by(|a, b| {
                        a.1.visits.cmp(&b.1.visits).then(a.1.value.cmp(&b.1.value)).then(b.0.cmp(&a.0))
                    })
                    .map(|(j, _)| j),
                _ => None,
            };
            let Some(j) = next else { break };
            pv.push(self.tree.stubs[j].mv);
            n = self.tree.stubs[j].node;
        }
        pv
    }

    /// The most visits of a root child that is not a proven loss (a move
    /// proven lost late can hold the most visits; the floor of the other
    /// moves must not depend on it).
    fn max_root_visits(&self) -> u32 {
        self.tree
            .stub_range(0)
            .filter(|&i| self.tree.stubs[i].has_node())
            .map(|i| &self.tree.nodes[self.tree.stubs[i].node as usize])
            .filter(|c| c.state != State::ProvenLoss)
            .map(|c| c.visits)
            .max()
            .unwrap_or(0)
    }

    /// The move to play, its score and line (docs 7.8).
    pub(crate) fn decide(&self) -> Decision {
        let range = self.tree.stub_range(0);
        let node_of = |i: usize| {
            let st = self.tree.stubs[i];
            st.has_node().then(|| &self.tree.nodes[st.node as usize])
        };
        // A proven win: the shortest mate.
        let win = range
            .clone()
            .filter_map(|i| node_of(i).map(|c| (i, c)))
            .filter(|(_, c)| c.state == State::ProvenWin)
            .min_by(|a, b| a.1.mate_plies.cmp(&b.1.mate_plies).then(a.0.cmp(&b.0)));
        if let Some((i, c)) = win {
            return Decision {
                mv: self.tree.stubs[i].mv,
                score: MATE_SCORE - c.mate_plies as i32,
                pv: self.pv_from(i),
                stub: Some(i),
                proven: true,
            };
        }
        let floor = (self.max_root_visits() as u64 * MCTS_ROOT_FLOOR_PERMILLE / 1000).max(1);
        let mut best: Option<(i32, u32, usize)> = None;
        for i in range.clone() {
            let Some(c) = node_of(i) else { continue };
            if c.state == State::ProvenLoss || (c.visits as u64) < floor {
                continue;
            }
            let cp = self.root_cp(i);
            if best.is_none_or(|(bcp, bv, _)| cp > bcp || (cp == bcp && c.visits > bv)) {
                best = Some((cp, c.visits, i));
            }
        }
        if let Some((_, _, i)) = best {
            let score = self.root_reported(i);
            return Decision { mv: self.tree.stubs[i].mv, score, pv: self.pv_from(i), stub: Some(i), proven: false };
        }
        // Every root move loses by force: the longest defence.
        let all_lost = !range.is_empty()
            && range.clone().all(|i| node_of(i).is_some_and(|c| c.state == State::ProvenLoss));
        if all_lost {
            let (i, c) = range
                .clone()
                .filter_map(|i| node_of(i).map(|c| (i, c)))
                .max_by(|a, b| a.1.mate_plies.cmp(&b.1.mate_plies).then(b.0.cmp(&a.0)))
                .expect("a root move");
            return Decision {
                mv: self.tree.stubs[i].mv,
                score: -MATE_SCORE + c.mate_plies as i32,
                pv: self.pv_from(i),
                stub: Some(i),
                proven: true,
            };
        }
        // Fallback: no root child was visited (or only lost ones were, and
        // some moves were never entered): the first move without a node,
        // with the root's static evaluation. A visited child that is not
        // lost always passes the floor above, so this is never a lost move
        // while another move is open.
        let i = range.clone().find(|&i| !self.tree.stubs[i].has_node()).unwrap_or(range.start);
        let mv = self.tree.stubs[i].mv;
        Decision { mv, score: self.root_eval, pv: vec![mv], stub: None, proven: false }
    }

    /// The candidates of the personality choice (docs 7.9).
    pub(crate) fn style_outcome(&self, d: &Decision) -> StyleOutcome {
        if self.root_count() < 2 {
            return StyleOutcome::Off(StyleOff::Forced);
        }
        let Some(best) = d.stub else {
            return StyleOutcome::Off(StyleOff::Depth);
        };
        if d.proven || d.score.abs() >= MATE_BOUND {
            return StyleOutcome::Off(StyleOff::Mate);
        }
        if d.score.abs() > STYLE_MAX_ABS_SCORE_CP {
            return StyleOutcome::Off(StyleOff::Score);
        }
        if self.stats.playouts < MCTS_STYLE_MIN_PLAYOUTS {
            return StyleOutcome::Off(StyleOff::Depth);
        }
        let window = self.style_window.max(0);
        let floor = (self.max_root_visits() as u64 * MCTS_ROOT_FLOOR_PERMILLE / 1000).max(MCTS_STYLE_MIN_VISITS as u64);
        let mut candidates = Vec::new();
        for i in self.tree.stub_range(0) {
            let st = self.tree.stubs[i];
            if i == best || !st.has_node() {
                continue;
            }
            let c = &self.tree.nodes[st.node as usize];
            if c.state.proven() || (c.visits as u64) < floor {
                continue;
            }
            let cp = self.root_reported(i);
            if cp >= d.score - window && cp <= d.score {
                candidates.push(StyleCandidate { mv: st.mv, score: cp, pv: self.pv_from(i) });
            }
        }
        StyleOutcome::On { depth: d.pv.len() as u32, best_score: d.score, window, candidates }
    }
}
