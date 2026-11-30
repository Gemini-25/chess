//! The search of the alpha-beta family.
//!
//! The NORMAL feature set, available to every player:
//! * iterative deepening with aspiration windows;
//! * principal-variation search with a transposition table;
//! * quiescence search (captures, queen promotions, check evasions);
//! * move ordering: table move, MVV-LVA, killers, history;
//! * null-move pruning, late-move reductions, check extension;
//! * mate-distance pruning; repetition, 50-move and insufficient-material
//!   draws scored with the player's draw score.
//!
//! Everything else (futility and exchange pruning, singular extensions,
//! finer ordering, ...) is reserved for the family pack and is deliberately
//! absent here: it lives in the submodule `pack`, whose two tree functions
//! replace `negamax` and `quiescence` when `talent.pack_level` is 1 or more
//! (`AlphaBetaTree::node` is the switch). Without the pack none of that
//! code runs, so a search at pack level 0 is exactly the normal search.
//!
//! Other families: the searcher is generic over a `TreePolicy`, which
//! decides what happens below the root and may hook into the root (see
//! the trait). The alpha-beta family is `AlphaBetaTree`, whose hooks are
//! the defaults; `Searcher::embedded` opens the tree functions to a family
//! with its own search (MCTS leaves).
//!
//! Ability levers inside the search (see `params`): "vision" limits the
//! number of quiet moves a node looks at and coarsens the ordering; "focus"
//! and "mental" add deterministic noise to static evaluations and to the
//! scores of the root moves; "memory" sizes the tables.
//!
//! Node accounting: one node per `make_move` and per `make_null_move`. The
//! cap is checked before every one of them, so the count never exceeds the
//! budget. When the cap is hit the search unwinds and the best root move
//! that was fully searched is returned. With a node budget nothing reads
//! the wall clock.
//!
//! Root: the root moves are kept in `Searcher::root_moves` with their last
//! score and their root noise. `search_root` runs one aspiration attempt
//! over all of them.
//!
//! Style candidates (the personality choice, see `style`): after a completed
//! iteration `style_pass` re-searches the root moves that are not already
//! known to be more than the style window below the best move, to the same
//! depth, in the window `(best - window - 1, best + 1)`. The moves that
//! reach `best - window` are the candidates among which the player's
//! personality chooses; their scores are the player's own search scores
//! (noise included). Proving that a move is nearly as good as the best one
//! costs about as much as searching the best move itself, so the pass only
//! runs while at most a quarter of the node budget is used; the deeper
//! iterations that follow can only strike candidates out (when they show a
//! candidate to be below the window of the final best score). The nodes of
//! the pass count like all others. A player without a personality runs
//! exactly the same pass, so the cost is the same for everyone; the referee
//! does not run it.

use crate::eval::{evaluate, EvalParams};
use crate::family::baseline::QS_FULL_PLIES;
use crate::family::{SearchInfo, SearchMonitor, Score, MATE_BOUND, MATE_SCORE, MAX_PLY};
use crate::limits::Deadline;
use crate::movegen::{generate_legal, generate_noisy, MoveList, MAX_MOVES};
use crate::position::Position;
use crate::types::{Color, Move, PieceType, Square, NO_SQUARE};

use crate::family::common::budget::Budget;
use crate::family::common::driver::CoreOutcome;
use crate::family::common::noise::Noise;
use crate::family::common::style::strike_out;
use crate::family::common::tt::{score_from_tt, score_to_tt, Bound, TransTable};

use super::ordering::{
    pick_next, piece_to, score_moves, score_noisy, History, Killers, PackTables, SCORE_KILLER,
};
use super::params::{PackFeatures, SearchParams};

// Shared with the other families (`common`); re-exported under the
// Milestone 2 paths.
pub use crate::family::common::driver::StopReason;
pub use crate::family::common::style::{
    StyleCandidate, StyleOff, StyleOutcome, StylePass, STYLE_MAX_ABS_SCORE_CP,
    STYLE_PASS_BUDGET_DIVISOR,
};

pub(crate) mod pack;

pub const INFINITY: i32 = 32_000;
/// Scores of at least this magnitude are never touched by root noise (all
/// mate scores are; static evaluations stay far below).
const NOISE_FREE_BOUND: i32 = MATE_BOUND - 1000;
/// The stop flag and the wall clock are polled every this many nodes.
const POLL_INTERVAL_MASK: u64 = 1023;

/// Null-move pruning: minimum depth and depth reduction.
pub(crate) const NULL_MIN_DEPTH: i32 = 3;
pub(crate) const NULL_REDUCTION: i32 = 2;
/// One more ply of reduction from this depth on.
pub(crate) const NULL_DEEP_DEPTH: i32 = 6;

/// Late-move reductions start at this depth ...
pub(crate) const LMR_MIN_DEPTH: i32 = 3;
/// ... and after this many moves (one more in PV nodes and at the root).
pub(crate) const LMR_MIN_MOVES: usize = 3;

/// Aspiration windows start at this depth with this half-width.
const ASPIRATION_MIN_DEPTH: i32 = 4;
const ASPIRATION_CP: i32 = 30;
/// Beyond this half-width the window is opened completely.
const ASPIRATION_MAX_CP: i32 = 480;

/// History bonus of a quiet cutoff move: `depth * depth * this`, capped.
const HISTORY_BONUS_PER_DEPTH2: i32 = 16;
const HISTORY_BONUS_CAP: i32 = 1600;
/// At most this many failed quiet moves get a history malus per node.
pub(crate) const MAX_QUIETS_TRACKED: usize = 48;

/// `round(ln(n) * 64)` for `n = 0..=64` (hard-coded: no floating point may
/// take part in move choice).
const LN_X64: [i32; 65] = [
    0, 0, 44, 70, 89, 103, 115, 125, 133, 141, 147, 153, 159, 164, 169, 173, 177, 181, 185, 188,
    192, 195, 198, 201, 203, 206, 209, 211, 213, 216, 218, 220, 222, 224, 226, 228, 229, 231, 233,
    234, 236, 238, 239, 241, 242, 244, 245, 246, 248, 249, 250, 252, 253, 254, 255, 256, 258, 259,
    260, 261, 262, 263, 264, 265, 266,
];

/// Late-move reduction in plies: `floor(0.5 + ln(depth) * ln(move) / 2.5)`.
#[inline]
pub fn lmr_reduction(depth: i32, move_number: usize) -> i32 {
    let d = LN_X64[depth.clamp(1, 64) as usize];
    let m = LN_X64[move_number.clamp(1, 64)];
    // d * m is in units of 1/4096; 2048 is the 0.5.
    (2048 + d * m * 2 / 5) / 4096
}

/// The steeper reduction table of the family pack:
/// `floor(0.75 + ln(depth) * ln(move) / 2)`.
#[inline]
pub fn lmr_reduction_deep(depth: i32, move_number: usize) -> i32 {
    let d = LN_X64[depth.clamp(1, 64) as usize];
    let m = LN_X64[move_number.clamp(1, 64)];
    (3072 + d * m / 2) / 4096
}

/// The tables a player keeps between the moves of one game.
pub struct Tables {
    pub tt: TransTable,
    pub history: History,
    /// Ordering tables of the family pack (empty without it).
    pub pack: PackTables,
}

impl Tables {
    pub fn new() -> Tables {
        Tables { tt: TransTable::new(), history: History::new(), pack: PackTables::new() }
    }

    /// Gives the tables the sizes `params` asks for (a size change empties
    /// the table concerned).
    pub fn fit(&mut self, params: &SearchParams) {
        self.tt.resize(params.tt_entries);
        self.history.resize(params.history_slots);
        self.pack.resize(params.pack.needs_tables());
    }

    pub fn clear(&mut self) {
        self.tt.clear();
        self.history.clear();
        self.pack.clear();
    }

    /// Lets the move-ordering statistics fade (between the searches of one
    /// game).
    pub fn age(&mut self) {
        self.history.age();
        self.pack.age();
    }
}

impl Default for Tables {
    fn default() -> Tables {
        Tables::new()
    }
}

/// One move of the root position.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RootMove {
    pub mv: Move,
    /// Result of the latest search of this move: its exact score when it
    /// was the best move or was searched with an open window, otherwise an
    /// upper bound (the move failed low against the best score).
    /// `-INFINITY` before the first search.
    pub score: i32,
    /// Root noise of this move (0 until its first search and for players
    /// without noise).
    pub noise: i32,
    /// Depth of the iteration that produced `score` (0 before the first).
    pub depth: u32,
    noise_known: bool,
}

impl RootMove {
    /// A root move that has not been searched yet (for a policy that adds
    /// root moves during the search).
    pub(crate) fn new(mv: Move) -> RootMove {
        RootMove { mv, score: -INFINITY, noise: 0, depth: 0, noise_known: false }
    }
}

/// Everything one search needs besides the tables and the monitor.
pub struct SearchInput<'a> {
    pub position: &'a Position,
    pub eval: &'a EvalParams,
    pub params: SearchParams,
    pub noise: Noise,
    pub budget: Budget,
    /// Nominal depth limit (clamped to `1..=MAX_PLY - 2`).
    pub max_depth: u32,
    /// Wall-clock deadline; `None` whenever a node budget applies.
    pub deadline: Option<Deadline>,
    /// False: no progress reports are sent to the monitor.
    pub report: bool,
    /// True: run the style candidate pass after every iteration (every
    /// player, with or without a personality). False for the referee.
    pub style: bool,
    /// `go searchmoves`: only these root moves are searched (`None`: all).
    /// Moves that are not legal here are ignored; when none is left, every
    /// legal move is searched.
    pub searchmoves: Option<Vec<Move>>,
}

/// The result of one search.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Outcome {
    /// `Move::NULL` only when the position has no legal move.
    pub best_move: Move,
    /// Internal score (`MATE_SCORE - ply` for mates), side to move's view.
    pub score: i32,
    pub pv: Vec<Move>,
    pub nodes: u64,
    pub qnodes: u64,
    /// Nodes spent in the style candidate passes (part of `nodes`).
    pub style_nodes: u64,
    /// Last completed iteration.
    pub depth: u32,
    pub stop: StopReason,
    /// All root moves, best first, as the search left them.
    pub root_moves: Vec<RootMove>,
    /// The near-equal alternatives to `best_move` for the personality
    /// choice.
    pub style: StyleOutcome,
}

impl Outcome {
    /// The family-independent part, for `common::driver`.
    pub fn into_core(self) -> CoreOutcome {
        CoreOutcome {
            best_move: self.best_move,
            score: self.score,
            pv: self.pv,
            nodes: self.nodes,
            qnodes: self.qnodes,
            style_nodes: self.style_nodes,
            depth: self.depth,
            stop: self.stop,
            style: self.style,
        }
    }
}

/// What `Searcher::run` does after an iteration (`TreePolicy::after_iteration`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum IterNext {
    /// Go on with the next depth.
    Deeper,
    /// Search the same depth again (the policy added root moves).
    RepeatDepth,
}

/// How the tree below the root is searched.
///
/// The searcher (iterative deepening, aspiration windows, the root, the
/// candidate pass, node accounting, quiescence and the normal tree
/// function) is shared; a policy decides what happens below the root and
/// may hook into the root. Alpha-beta is `AlphaBetaTree`. Every hook has a
/// default that does what Milestone 2 did, and the policy is a type
/// parameter, resolved at compile time: the alpha-beta search pays nothing
/// for the hooks (no run-time branch per node).
pub trait TreePolicy: Sized {
    /// Searches a position below the root (`Searcher::node`).
    #[allow(clippy::too_many_arguments)]
    fn node(
        s: &mut Searcher<'_, Self>,
        depth: i32,
        ply: usize,
        alpha: i32,
        beta: i32,
        is_pv: bool,
        can_null: bool,
        last_to: Square,
    ) -> i32;

    /// The static evaluation as the player sees it (`&mut` so that a policy
    /// may keep a cache).
    fn static_eval(s: &mut Searcher<'_, Self>) -> i32;

    /// In `Searcher::with_tree`, right after the root moves are set up.
    /// Uses no nodes.
    fn init_root(_s: &mut Searcher<'_, Self>) {}

    /// In `Searcher::run`, after the first poll and before the first
    /// iteration. May use nodes (through `may_enter_node`/`count_node`).
    fn prepare_root(_s: &mut Searcher<'_, Self>) {}

    /// After a completed iteration (and its candidate pass).
    fn after_iteration(_s: &mut Searcher<'_, Self>, _depth: u32, _score: i32) -> IterNext {
        IterNext::Deeper
    }

    /// Bonus added to the score of root move `index` (like its root noise).
    fn root_bonus(_s: &Searcher<'_, Self>, _index: usize) -> i32 {
        0
    }

    /// The candidate pass runs only while the search has used at most this
    /// many nodes (a quarter of the move's allowance).
    fn style_node_cap(s: &Searcher<'_, Self>) -> u64 {
        s.node_limit / STYLE_PASS_BUDGET_DIVISOR
    }

    /// Called once the node count reaches the node limit, before the
    /// search stops: a policy may raise the limit (`Searcher::node_limit`)
    /// and return true, and the search goes on as if the higher limit had
    /// been set from the start (the planner's pack: the plan search keeps
    /// the check's share when no check will follow). The default keeps
    /// the limit; it is a constant, so the other policies pay nothing.
    #[inline(always)]
    fn extend_node_limit(_s: &mut Searcher<'_, Self>) -> bool {
        false
    }
}

/// The alpha-beta family's tree: the normal search, or the pack search when
/// the family pack is on.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct AlphaBetaTree;

impl TreePolicy for AlphaBetaTree {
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
        if s.pack_on {
            s.pack_negamax(depth, ply, alpha, beta, is_pv, can_null, last_to, !is_pv)
        } else {
            s.negamax(depth, ply, alpha, beta, is_pv, can_null, last_to)
        }
    }

    #[inline]
    fn static_eval(s: &mut Searcher<'_, Self>) -> i32 {
        s.noisy_eval()
    }
}

pub struct Searcher<'a, T: TreePolicy = AlphaBetaTree> {
    pub(crate) pos: Position,
    pub(crate) eval: &'a EvalParams,
    pub(crate) tt: &'a mut TransTable,
    pub(crate) history: &'a mut History,
    pub(crate) pack_tables: &'a mut PackTables,
    /// Features of the family pack (all off at pack level 0).
    pub(crate) pack: PackFeatures,
    /// True when any pack feature is on: the pack search then replaces the
    /// normal tree functions.
    pub(crate) pack_on: bool,
    /// Per-ply data of the pack search.
    pub(crate) stack: Vec<pack::Frame>,
    /// Depth of the running iteration.
    pub(crate) root_depth: i32,
    pub(crate) killers: Killers,
    monitor: &'a mut dyn SearchMonitor,
    deadline: Option<Deadline>,
    pub(crate) node_limit: u64,
    nodes: u64,
    pub(crate) qnodes: u64,
    style_nodes: u64,
    stop: Option<StopReason>,
    pub(crate) root_side: Color,
    pub(crate) params: SearchParams,
    pub(crate) noise: Noise,
    /// Triangular PV table: `pv[ply]` holds the line found from `ply`.
    pub(crate) pv: Vec<[Move; MAX_PLY + 1]>,
    pub(crate) pv_len: [usize; MAX_PLY + 2],
    pub(crate) root_moves: Vec<RootMove>,
    pub(crate) root_in_check: bool,
    /// Best root move adopted so far: (move, score, line).
    pub(crate) best: Option<(Move, i32, Vec<Move>)>,
    style_on: bool,
    /// Candidate pass of the last completed iteration (`None` when that
    /// iteration's score switched the choice off).
    style: Option<StylePass>,
    /// The tree policy and its state.
    pub(crate) tree: T,
}

impl<'a> Searcher<'a, AlphaBetaTree> {
    /// The alpha-beta family's searcher.
    pub fn new(
        input: &SearchInput<'a>,
        tables: &'a mut Tables,
        monitor: &'a mut dyn SearchMonitor,
    ) -> Searcher<'a> {
        Searcher::with_tree(input, tables, monitor, AlphaBetaTree)
    }

    /// A searcher without root moves, for a family that calls the
    /// alpha-beta tree functions from its own search (the MCTS leaves): it
    /// moves through the tree with `enter`/`leave` and searches with
    /// `qsearch_here`/`negamax_here`. Node accounting, polling and the
    /// node limit are those of every search.
    pub fn embedded(
        input: &SearchInput<'a>,
        tables: &'a mut Tables,
        monitor: &'a mut dyn SearchMonitor,
    ) -> Searcher<'a> {
        Searcher::build(input, tables, monitor, AlphaBetaTree)
    }

    /// Quiescence search of the current position (`embedded`).
    pub fn qsearch_here(&mut self, ply: usize, alpha: i32, beta: i32) -> i32 {
        if self.pack_on {
            self.pack_quiescence(ply, 0, NO_SQUARE, alpha, beta)
        } else {
            self.quiescence(ply, 0, NO_SQUARE, alpha, beta)
        }
    }

    /// Quiescence search of the current position that skips captures
    /// losing material by SEE outside check (`embedded`: the MCTS leaves'
    /// lever C). It is the pack's quiescence search with that feature
    /// alone; the searcher's own features are restored afterwards.
    pub fn qsearch_see_here(&mut self, ply: usize, alpha: i32, beta: i32) -> i32 {
        let saved = self.pack;
        self.pack = PackFeatures { qs_see: true, ..PackFeatures::NONE };
        let v = self.pack_quiescence(ply, 0, NO_SQUARE, alpha, beta);
        self.pack = saved;
        v
    }

    /// Alpha-beta search of the current position to `depth` (`embedded`).
    pub fn negamax_here(&mut self, depth: i32, ply: usize, alpha: i32, beta: i32) -> i32 {
        AlphaBetaTree::node(self, depth, ply, alpha, beta, true, true, NO_SQUARE)
    }

    /// Makes `m` (a legal move here) without counting a node (`embedded`:
    /// for a node rule that counts only some of the moves a family makes to
    /// reach a position). `leave` takes it back.
    pub(crate) fn walk(&mut self, m: Move) {
        self.pos.make_move(m);
    }

    /// Sends a progress report to the monitor (`embedded`: the family
    /// reports its own progress).
    pub(crate) fn report_info(&mut self, info: &SearchInfo) {
        self.monitor.on_info(info);
    }

    /// Lifts a stop caused by the node limit, so that a family that ran one
    /// stage of a move under a lower limit (`set_node_limit`) can go on
    /// under the full one. Any other stop stays.
    pub(crate) fn resume_after_node_limit(&mut self) {
        if self.stop == Some(StopReason::Nodes) {
            self.stop = None;
        }
    }
}

impl<'a, T: TreePolicy> Searcher<'a, T> {
    /// A searcher with the tree policy `tree`.
    pub fn with_tree(
        input: &SearchInput<'a>,
        tables: &'a mut Tables,
        monitor: &'a mut dyn SearchMonitor,
        tree: T,
    ) -> Searcher<'a, T> {
        let mut s = Searcher::build(input, tables, monitor, tree);
        s.init_root_moves(input.searchmoves.as_deref());
        T::init_root(&mut s);
        s
    }

    fn build(
        input: &SearchInput<'a>,
        tables: &'a mut Tables,
        monitor: &'a mut dyn SearchMonitor,
        tree: T,
    ) -> Searcher<'a, T> {
        tables.fit(&input.params);
        let pos = input.position.clone();
        Searcher {
            root_side: pos.side_to_move(),
            root_in_check: pos.in_check(),
            pos,
            eval: input.eval,
            tt: &mut tables.tt,
            history: &mut tables.history,
            pack_tables: &mut tables.pack,
            pack: input.params.pack,
            pack_on: input.params.pack.any(),
            stack: vec![pack::Frame::EMPTY; MAX_PLY + 4],
            root_depth: 0,
            killers: Killers::new(),
            monitor,
            deadline: input.deadline,
            node_limit: input.budget.hard,
            nodes: 0,
            qnodes: 0,
            style_nodes: 0,
            stop: None,
            params: input.params,
            noise: input.noise,
            pv: vec![[Move::NULL; MAX_PLY + 1]; MAX_PLY + 2],
            pv_len: [0; MAX_PLY + 2],
            root_moves: Vec::new(),
            best: None,
            style_on: input.style,
            style: None,
            tree,
        }
    }

    /// Root moves in their static order: table move, captures, quiet moves.
    /// `only` (`go searchmoves`) keeps just those moves, unless none of them
    /// is legal here.
    fn init_root_moves(&mut self, only: Option<&[Move]>) {
        let mut list = MoveList::new();
        generate_legal(&self.pos, &mut list);
        let tt_move = self.tt.probe(self.pos.key()).map(|h| h.mv).unwrap_or(Move::NULL);
        let mut scores = [0i32; MAX_MOVES];
        score_moves(
            &self.pos,
            &list,
            &mut scores,
            tt_move,
            [Move::NULL; 2],
            0,
            self.history_for_ordering(),
        );
        self.root_moves.clear();
        for i in 0..list.len() {
            let mv = pick_next(&mut list, &mut scores, i);
            self.root_moves.push(RootMove {
                mv,
                score: -INFINITY,
                noise: 0,
                depth: 0,
                noise_known: false,
            });
        }
        if let Some(only) = only {
            if self.root_moves.iter().any(|r| only.contains(&r.mv)) {
                self.root_moves.retain(|r| only.contains(&r.mv));
            }
        }
    }

    pub fn nodes(&self) -> u64 {
        self.nodes
    }

    pub fn qnodes(&self) -> u64 {
        self.qnodes
    }

    pub fn root_moves(&self) -> &[RootMove] {
        &self.root_moves
    }

    pub fn stop_reason(&self) -> Option<StopReason> {
        self.stop
    }

    /// The tree policy and its state.
    pub fn tree(&self) -> &T {
        &self.tree
    }

    pub fn tree_mut(&mut self) -> &mut T {
        &mut self.tree
    }

    /// The current position of the search.
    pub fn pos(&self) -> &Position {
        &self.pos
    }

    /// Replaces the node limit (for a family that splits one move into
    /// stages; the count so far is kept).
    pub fn set_node_limit(&mut self, limit: u64) {
        self.node_limit = limit;
    }

    /// Continues the node count of an earlier stage of the same move (for a
    /// family that splits one move into stages): the count starts at
    /// `nodes`, so the node limit and the polls every 1024 nodes refer to
    /// the whole move.
    pub(crate) fn continue_count(&mut self, nodes: u64) {
        self.nodes = nodes;
    }

    /// True when a wall-clock search is past its soft deadline (never with
    /// a node budget).
    pub(crate) fn soft_expired(&self) -> bool {
        self.deadline.as_ref().is_some_and(|d| d.soft_expired())
    }

    /// Makes `m` (a legal move here) as a new node: false, and nothing
    /// made, when the node limit is reached (the search then stops).
    pub fn enter(&mut self, m: Move) -> bool {
        if !self.may_enter_node() {
            return false;
        }
        self.pos.make_move(m);
        self.count_node();
        true
    }

    /// Takes back the move of the last `enter`.
    pub fn leave(&mut self) {
        self.pos.unmake_move();
    }

    #[inline]
    pub(crate) fn stopped(&self) -> bool {
        self.stop.is_some()
    }

    #[inline]
    fn history_for_ordering(&self) -> Option<&History> {
        Some(&*self.history)
    }

    /// Checks the node cap before entering a new node. Returns false (and
    /// flags the stop) when no node is left.
    #[inline]
    pub(crate) fn may_enter_node(&mut self) -> bool {
        if self.nodes >= self.node_limit {
            if self.stop.is_none() && T::extend_node_limit(self) && self.nodes < self.node_limit {
                return true;
            }
            if self.stop.is_none() {
                self.stop = Some(StopReason::Nodes);
            }
            return false;
        }
        true
    }

    #[inline]
    pub(crate) fn count_node(&mut self) {
        self.nodes += 1;
        if self.nodes & POLL_INTERVAL_MASK == 0 {
            self.poll();
        }
    }

    /// Asks the monitor (and the wall clock, in wall-clock mode) whether to
    /// stop. Called before the first node and then every 1024 nodes, i.e.
    /// at node counts that depend on the search alone.
    pub fn poll(&mut self) {
        if self.stopped() {
            return;
        }
        if self.monitor.should_stop(self.nodes) {
            self.stop = Some(StopReason::Signal);
        } else if let Some(d) = &self.deadline {
            if d.hard_expired() {
                self.stop = Some(StopReason::Time);
            }
        }
    }

    /// Value of a draw for the side to move.
    #[inline]
    pub(crate) fn draw_value(&self) -> i32 {
        if self.pos.side_to_move() == self.root_side {
            self.params.draw_score
        } else {
            -self.params.draw_score
        }
    }

    /// Static evaluation as the player sees it: the policy's
    /// (`TreePolicy::static_eval`; alpha-beta: `noisy_eval`).
    #[inline]
    pub(crate) fn static_eval(&mut self) -> i32 {
        T::static_eval(self)
    }

    /// The full evaluation with the player's parameters plus its
    /// evaluation noise.
    #[inline]
    pub(crate) fn noisy_eval(&self) -> i32 {
        let v = evaluate(&self.pos, self.eval);
        if self.noise.eval_amp() == 0 {
            v
        } else {
            (v + self.noise.eval(self.pos.key())).clamp(-MATE_BOUND + 1, MATE_BOUND - 1)
        }
    }

    pub(crate) fn update_pv(&mut self, ply: usize, m: Move) {
        if ply >= MAX_PLY {
            return;
        }
        let child_len = self.pv_len[ply + 1].min(MAX_PLY - 1);
        let (head, tail) = self.pv.split_at_mut(ply + 1);
        let row = &mut head[ply];
        row[0] = m;
        row[1..=child_len].copy_from_slice(&tail[0][..child_len]);
        self.pv_len[ply] = child_len + 1;
    }

    /// Does the side to move own anything besides king and pawns?
    #[inline]
    pub(crate) fn has_non_pawn_material(&self) -> bool {
        let us = self.pos.side_to_move();
        let pawns_and_king =
            self.pos.pieces(us, PieceType::Pawn) | self.pos.pieces(us, PieceType::King);
        self.pos.color_bb(us) != pawns_and_king
    }

    /// Quiescence search. `qply` counts the plies below the horizon and
    /// `last_to` is the destination square of the move that led here.
    ///
    /// Not in check: stand pat, then captures and queen promotions; from
    /// `QS_FULL_PLIES` on only recaptures on `last_to` (which keeps the
    /// tree finite when both sides have many pawns about to promote).
    /// In check: every evasion, at any depth.
    pub(crate) fn quiescence(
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
            // Either a legal move exists (50-move draw) or none does
            // (stalemate): a draw both ways.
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

        let recaptures_only = qply >= QS_FULL_PLIES;
        for i in 0..list.len() {
            let m = pick_next(&mut list, &mut scores, i);
            if !in_check {
                if matches!(m.promotion(), Some(p) if p != PieceType::Queen) {
                    continue;
                }
                if recaptures_only && m.to_sq() != last_to {
                    continue;
                }
            }
            if !self.may_enter_node() {
                return 0;
            }
            self.pos.make_move(m);
            self.qnodes += 1;
            self.count_node();
            let score = -self.quiescence(ply + 1, qply + 1, m.to_sq(), -beta, -alpha);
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

    /// Principal-variation search below the root. `last_to` is the
    /// destination square of the move that led here (`NO_SQUARE` after a
    /// null move).
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn negamax(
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
        // Draws are recognised at every node, horizon nodes included.
        if self.pos.is_insufficient_material() || self.pos.is_search_repetition(ply) {
            return self.draw_value();
        }
        let in_check = self.pos.in_check();
        // Check extension: a position in check is never left to the
        // quiescence search and costs no depth.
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
            // Checkmate takes precedence over the 50-move rule.
            if in_check && self.pos.legal_moves().is_empty() {
                return -MATE_SCORE + ply as i32;
            }
            return self.draw_value();
        }

        // Mate-distance pruning: no line from here can be better than
        // mating at the next ply, or worse than being mated right here.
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
            self.pos.make_null_move();
            self.count_node();
            let score =
                -self.negamax(depth - 1 - reduction, ply + 1, -beta, -beta + 1, false, false, NO_SQUARE);
            self.pos.unmake_move();
            if self.stopped() {
                return 0;
            }
            if score >= beta {
                // Never trust a mate found by passing.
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
            self.history_for_ordering(),
        );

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
                score = -self.negamax(new_depth, ply + 1, -beta, -alpha, is_pv, true, to);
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
                score = -self.negamax(new_depth - reduction, ply + 1, -alpha - 1, -alpha, false, true, to);
                if reduction > 0 && score > alpha && !self.stopped() {
                    score = -self.negamax(new_depth, ply + 1, -alpha - 1, -alpha, false, true, to);
                }
                if is_pv && score > alpha && score < beta && !self.stopped() {
                    score = -self.negamax(new_depth, ply + 1, -beta, -alpha, true, true, to);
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

    /// Searches the node below the root with the policy's tree function
    /// (alpha-beta: the normal search or, when the family pack is on, the
    /// pack search).
    #[inline]
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn node(
        &mut self,
        depth: i32,
        ply: usize,
        alpha: i32,
        beta: i32,
        is_pv: bool,
        can_null: bool,
        last_to: Square,
    ) -> i32 {
        T::node(self, depth, ply, alpha, beta, is_pv, can_null, last_to)
    }

    /// A quiet move refuted the node: remember it as a killer and move the
    /// history of it up and of the quiet moves tried before it down.
    pub(crate) fn reward_quiet_cutoff(
        &mut self,
        side: Color,
        m: Move,
        ply: usize,
        depth: i32,
        failed: &[Move],
    ) {
        self.killers.add(ply, m, self.params.killer_slots);
        let bonus = (depth * depth * HISTORY_BONUS_PER_DEPTH2).min(HISTORY_BONUS_CAP);
        self.history.update(side, m, bonus);
        for &f in failed {
            self.history.update(side, f, -bonus);
        }
    }

    /// Searches the position after root move `index` (already made) to
    /// `depth` and returns its value for the root side in the window
    /// `(alpha, beta)`, root noise (and the policy's root bonus) included.
    pub(crate) fn root_child(&mut self, index: usize, depth: i32, alpha: i32, beta: i32, is_pv: bool) -> i32 {
        if !self.root_moves[index].noise_known {
            self.root_moves[index].noise = self.noise.root(self.pos.key());
            self.root_moves[index].noise_known = true;
        }
        let noise = self.root_moves[index].noise + T::root_bonus(self, index);
        let to = self.root_moves[index].mv.to_sq();
        if self.pack_on {
            // The pack's continuation history wants to know the move that
            // led to the node (the piece now stands on its destination; a
            // promoted piece counts as the pawn it was).
            let m = self.root_moves[index].mv;
            let piece = if m.is_promotion() {
                PieceType::Pawn
            } else {
                self.pos.piece_type_on(to).unwrap_or(PieceType::Pawn)
            };
            self.stack[0].cont = piece_to(self.root_side, piece, to);
        }
        // value = -child + noise for ordinary scores and value = -child for
        // mate scores (mates are reported exactly). The child is therefore
        // searched in the window shifted by the noise, except that a bound
        // in the mate range stays where it is.
        let shift = |bound: i32| {
            if bound.abs() >= NOISE_FREE_BOUND {
                -bound
            } else {
                noise - bound
            }
        };
        let child_beta = shift(alpha).clamp(-INFINITY, INFINITY);
        let child_alpha = shift(beta).clamp(-INFINITY, INFINITY).min(child_beta - 1);
        let raw = -self.node(depth, 1, child_alpha, child_beta, is_pv, true, to);
        if raw.abs() >= NOISE_FREE_BOUND {
            raw
        } else {
            (raw + noise).clamp(-NOISE_FREE_BOUND + 1, NOISE_FREE_BOUND - 1)
        }
    }

    /// One pass over all root moves at `depth` with the window
    /// `(alpha, beta)`. Returns the best value found (fail-soft). A root
    /// move that beats `alpha` is adopted as the best move at once, so an
    /// interrupted pass still improves the answer; afterwards it is moved
    /// to the front of `root_moves`.
    pub fn search_root(&mut self, depth: i32, mut alpha: i32, beta: i32) -> i32 {
        let mut best = -INFINITY;
        let mut best_index = None;
        self.pv_len[0] = 0;
        for i in 0..self.root_moves.len() {
            let m = self.root_moves[i].mv;
            if !self.may_enter_node() {
                break;
            }
            self.pos.make_move(m);
            self.count_node();
            let new_depth = depth - 1;
            let mut score;
            if i == 0 {
                score = self.root_child(i, new_depth, alpha, beta, true);
            } else {
                let quiet = !m.is_capture() && !m.is_promotion();
                let mut reduction = 0;
                if depth >= LMR_MIN_DEPTH
                    && quiet
                    && !self.root_in_check
                    && i > LMR_MIN_MOVES
                    && !self.pos.in_check()
                {
                    reduction = (lmr_reduction(depth, i + 1) - 1).clamp(0, new_depth - 1);
                }
                score = self.root_child(i, new_depth - reduction, alpha, alpha + 1, false);
                if reduction > 0 && score > alpha && !self.stopped() {
                    score = self.root_child(i, new_depth, alpha, alpha + 1, false);
                }
                if score > alpha && !self.stopped() {
                    score = self.root_child(i, new_depth, alpha, beta, true);
                }
            }
            self.pos.unmake_move();
            if self.stopped() {
                break;
            }
            self.root_moves[i].score = score;
            self.root_moves[i].depth = depth.max(0) as u32;
            if score > best {
                best = score;
                if score > alpha {
                    alpha = score;
                    best_index = Some(i);
                    self.update_pv(0, m);
                    let line = self.pv[0][..self.pv_len[0]].to_vec();
                    self.best = Some((m, score, line));
                    if score >= beta {
                        break;
                    }
                }
            }
        }
        if let Some(i) = best_index {
            // Best move to the front; the others keep their order.
            self.root_moves[..=i].rotate_right(1);
        }
        best
    }

    /// The candidate pass of the iteration `depth` that just finished with
    /// `best_score` for `root_moves[0]`.
    ///
    /// Every other root move whose result in this iteration (an upper
    /// bound) does not already put it below `best_score - window` is
    /// searched again to the same depth in the window
    /// `(best_score - window - 1, best_score + 1)`; the moves that reach
    /// `best_score - window` become candidates. Afterwards the candidates
    /// are moved directly behind the best move, so that the following
    /// iterations look at them first.
    ///
    /// The pass does not run once more than a quarter of the node budget is
    /// used (the candidates of the latest pass then stay in force), and
    /// nothing is searched while the score switches the choice off. When
    /// the node cap ends a pass early, the candidates found so far stand.
    fn style_pass(&mut self, depth: u32, best_score: i32) {
        if self.root_moves.len() < 2 || self.nodes > T::style_node_cap(self) {
            return;
        }
        self.style = None;
        if best_score.abs() > STYLE_MAX_ABS_SCORE_CP {
            return;
        }
        let window = self.params.style_window_cp.max(0);
        let floor = best_score - window;
        let best = self.root_moves[0].mv;
        let best_pv = match &self.best {
            Some((m, _, line)) if *m == best => line.clone(),
            _ => vec![best],
        };
        let nodes_before = self.nodes;
        let mut candidates: Vec<StyleCandidate> = Vec::new();
        for i in 1..self.root_moves.len() {
            if self.root_moves[i].score < floor {
                continue;
            }
            let m = self.root_moves[i].mv;
            if !self.may_enter_node() {
                break;
            }
            self.pos.make_move(m);
            self.count_node();
            let score = self.root_child(i, depth as i32 - 1, floor - 1, best_score + 1, true);
            self.pos.unmake_move();
            if self.stopped() {
                break;
            }
            if score >= floor {
                let len = self.pv_len[1].min(MAX_PLY - 1);
                let mut pv = Vec::with_capacity(len + 1);
                pv.push(m);
                pv.extend_from_slice(&self.pv[1][..len]);
                candidates.push(StyleCandidate { mv: m, score: score.min(best_score), pv });
            }
        }
        self.style_nodes += self.nodes - nodes_before;
        // Candidates directly behind the best move, in their order.
        let mut next = 1;
        for c in &candidates {
            if let Some(offset) = self.root_moves[next..].iter().position(|r| r.mv == c.mv) {
                self.root_moves[next..=next + offset].rotate_right(1);
                next += 1;
            }
        }
        self.style = Some(StylePass {
            depth,
            best: StyleCandidate { mv: best, score: best_score, pv: best_pv },
            candidates,
        });
    }

    /// What the personality may choose from, given the final best move and
    /// its score: the candidates of the latest pass (and the best move of
    /// that pass, when a deeper iteration replaced it) that are still within
    /// the window of the final score. A move is struck out when its own
    /// score from the pass is below `score - window`, or when a deeper
    /// iteration searched it and found it below `score - window`.
    fn style_outcome(&mut self, best_move: Move, score: i32) -> StyleOutcome {
        let pass = self.style.take();
        let roots = &self.root_moves;
        strike_out(
            self.style_on,
            roots.len(),
            pass,
            self.params.style_window_cp,
            best_move,
            score,
            |mv| roots.iter().find(|r| r.mv == mv).map(|r| (r.depth, r.score)),
        )
    }

    /// Iterative deepening up to `max_depth` within `budget`.
    pub fn run(mut self, max_depth: u32, budget: Budget, report: bool) -> Outcome {
        if self.root_moves.is_empty() {
            let score = if self.root_in_check { -MATE_SCORE } else { self.params.draw_score };
            return Outcome {
                best_move: Move::NULL,
                score,
                pv: Vec::new(),
                nodes: 0,
                qnodes: 0,
                style_nodes: 0,
                depth: 0,
                stop: StopReason::Depth,
                root_moves: Vec::new(),
                style: if self.style_on {
                    StyleOutcome::Off(StyleOff::Forced)
                } else {
                    StyleOutcome::Disabled
                },
            };
        }

        // Fallback when not even one root move can be searched: the first
        // move in static order with the static evaluation as its score.
        let fallback_move = self.root_moves[0].mv;
        let fallback_score = self.static_eval();
        if self.pack_on {
            self.stack[0].static_eval =
                if self.root_in_check { pack::EVAL_NONE } else { fallback_score };
        }

        // A stop that is already pending must not cost 1024 nodes.
        self.poll();
        T::prepare_root(&mut self);

        let max_depth = max_depth.clamp(1, (MAX_PLY - 2) as u32);
        let mut completed_depth = 0u32;
        let mut prev_score: Option<i32> = None;
        let mut depth = 1u32;
        while depth <= max_depth && !self.stopped() {
            if depth > 1 {
                if self.nodes >= budget.soft {
                    self.stop = Some(StopReason::Budget);
                    break;
                }
                if let Some(d) = &self.deadline {
                    if d.soft_expired() {
                        self.stop = Some(StopReason::Time);
                        break;
                    }
                }
            }

            self.root_depth = depth as i32;
            let mut delta = ASPIRATION_CP;
            let (mut alpha, mut beta) = match prev_score {
                Some(prev) if depth as i32 >= ASPIRATION_MIN_DEPTH && prev.abs() < MATE_BOUND => {
                    (prev - delta, prev + delta)
                }
                _ => (-INFINITY, INFINITY),
            };
            let score = loop {
                let score = self.search_root(depth as i32, alpha, beta);
                if self.stopped() {
                    break score;
                }
                if score <= alpha && alpha > -INFINITY {
                    delta *= 2;
                    alpha = if delta > ASPIRATION_MAX_CP { -INFINITY } else { (score - delta).max(-INFINITY) };
                } else if score >= beta && beta < INFINITY {
                    delta *= 2;
                    beta = if delta > ASPIRATION_MAX_CP { INFINITY } else { (score + delta).min(INFINITY) };
                } else {
                    break score;
                }
            };
            if self.stopped() {
                break;
            }
            completed_depth = depth;
            prev_score = Some(score);
            if report {
                if let Some((_, best_score, line)) = &self.best {
                    let info = SearchInfo {
                        depth,
                        score: Score::from_internal(*best_score),
                        nodes: self.nodes,
                        pv: line.clone(),
                    };
                    self.monitor.on_info(&info);
                }
            }
            if self.style_on {
                self.style_pass(depth, score);
            }
            match T::after_iteration(&mut self, depth, score) {
                IterNext::Deeper => depth += 1,
                IterNext::RepeatDepth => {}
            }
        }

        let (best_move, score, pv) = match self.best.take() {
            Some(best) => best,
            None => (fallback_move, fallback_score, vec![fallback_move]),
        };
        let style = self.style_outcome(best_move, score);
        Outcome {
            best_move,
            score,
            pv,
            nodes: self.nodes,
            qnodes: self.qnodes,
            style_nodes: self.style_nodes,
            depth: completed_depth,
            stop: self.stop.unwrap_or(StopReason::Depth),
            root_moves: self.root_moves,
            style,
        }
    }
}

/// Runs one complete search of the alpha-beta family.
pub fn search(input: &SearchInput<'_>, tables: &mut Tables, monitor: &mut dyn SearchMonitor) -> Outcome {
    let searcher = Searcher::new(input, tables, monitor);
    searcher.run(input.max_depth, input.budget, input.report)
}

/// Runs one complete search with the tree policy `tree`.
pub fn search_with<T: TreePolicy>(
    input: &SearchInput<'_>,
    tables: &mut Tables,
    monitor: &mut dyn SearchMonitor,
    tree: T,
) -> Outcome {
    let searcher = Searcher::with_tree(input, tables, monitor, tree);
    searcher.run(input.max_depth, input.budget, input.report)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::family::{EngineOptions, SilentMonitor};
    use crate::profile::Profile;

    const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";

    fn referee_params() -> SearchParams {
        let e = Profile::from_json(r#"{"referee": true}"#).unwrap().effective();
        SearchParams::for_referee(&e, &EngineOptions::default(), None)
    }

    fn input<'a>(pos: &'a Position, eval: &'a EvalParams, nodes: u64, depth: u32) -> SearchInput<'a> {
        SearchInput {
            position: pos,
            eval,
            params: referee_params(),
            noise: Noise::SILENT,
            budget: Budget::fixed(nodes),
            max_depth: depth,
            deadline: None,
            report: false,
            style: false,
            searchmoves: None,
        }
    }

    /// The same with the candidate pass and a style window of `window`.
    fn styled_input<'a>(
        pos: &'a Position,
        eval: &'a EvalParams,
        nodes: u64,
        depth: u32,
        window: i32,
    ) -> SearchInput<'a> {
        let mut inp = input(pos, eval, nodes, depth);
        inp.style = true;
        inp.params.style_window_cp = window;
        inp
    }

    #[test]
    fn lmr_table() {
        assert_eq!(lmr_reduction(3, 4), 1);
        assert_eq!(lmr_reduction(6, 8), 1);
        assert_eq!(lmr_reduction(8, 8), 2);
        assert_eq!(lmr_reduction(12, 20), 3);
        assert_eq!(lmr_reduction(1, 1), 0);
        // Monotone in both arguments, bounded, and safe for any input.
        for d in 1..80 {
            for m in 1..300usize {
                let r = lmr_reduction(d, m);
                assert!((0..=7).contains(&r));
                assert!(lmr_reduction(d + 1, m) >= r);
                assert!(lmr_reduction(d, m + 1) >= r);
            }
        }
        assert_eq!(lmr_reduction(-5, 0), 0);
        assert_eq!(lmr_reduction(i32::MAX, usize::MAX), lmr_reduction(64, 64));
    }

    #[test]
    fn outcome_is_complete_and_within_budget() {
        let pos = Position::from_fen(MIDDLEGAME).unwrap();
        let eval = EvalParams::full();
        for nodes in [0u64, 1, 50, 5000] {
            let mut tables = Tables::new();
            let out = search(&input(&pos, &eval, nodes, 100), &mut tables, &mut SilentMonitor);
            assert_eq!(out.nodes, nodes);
            assert_eq!(out.stop, StopReason::Nodes);
            assert!(pos.legal_moves().contains(out.best_move));
            assert_eq!(out.pv.first(), Some(&out.best_move));
            assert_eq!(out.root_moves.len(), pos.legal_moves().len());
            // The principal variation is a legal line.
            let mut p = pos.clone();
            for &m in &out.pv {
                assert!(p.legal_moves().contains(m));
                p.make_move(m);
            }
        }
        // A depth limit ends the search by itself.
        let mut tables = Tables::new();
        let out = search(&input(&pos, &eval, u64::MAX, 3), &mut tables, &mut SilentMonitor);
        assert_eq!((out.depth, out.stop), (3, StopReason::Depth));
        assert_eq!(out.root_moves[0].mv, out.best_move);
        assert_eq!(out.root_moves[0].score, out.score);
    }

    #[test]
    fn style_pass_finds_the_near_equal_moves() {
        let pos = Position::from_fen(MIDDLEGAME).unwrap();
        let eval = EvalParams::full();
        let depth = 5;
        let run = |window: i32| {
            let mut tables = Tables::new();
            let inp = styled_input(&pos, &eval, u64::MAX, depth, window);
            search(&inp, &mut tables, &mut SilentMonitor)
        };
        // Without the pass nothing is known about the alternatives.
        let mut tables = Tables::new();
        let plain = search(&input(&pos, &eval, u64::MAX, depth), &mut tables, &mut SilentMonitor);
        assert_eq!(plain.style, StyleOutcome::Disabled);

        let near = run(30);
        assert_eq!((near.depth, near.stop), (depth, StopReason::Depth));
        assert!(near.nodes > plain.nodes, "the pass costs nodes");
        let StyleOutcome::On { depth: d, best_score, window, candidates } = &near.style else {
            panic!("style is {:?}", near.style);
        };
        assert_eq!((*d, *best_score, *window), (depth, near.score, 30));
        assert!(!candidates.is_empty(), "a quiet middlegame has near-equal moves");
        for c in candidates {
            assert_ne!(c.mv, near.best_move);
            assert!(c.score >= best_score - 30 && c.score <= *best_score, "{} scored {}", c.mv, c.score);
            // The candidate's line is a legal line that starts with it.
            assert_eq!(c.pv.first(), Some(&c.mv));
            let mut p = pos.clone();
            for &m in &c.pv {
                assert!(p.legal_moves().contains(m));
                p.make_move(m);
            }
        }
        // The candidates stand directly behind the best move, in order.
        assert_eq!(near.root_moves[0].mv, near.best_move);
        for (i, c) in candidates.iter().enumerate() {
            assert_eq!(near.root_moves[i + 1].mv, c.mv);
        }

        // A huge window gives (nearly) every move a score; the candidates
        // of the narrow window are not far below the best move there, and
        // moves far below are never candidates.
        let wide = run(190);
        let StyleOutcome::On { best_score: wide_best, candidates: all, .. } = &wide.style else {
            panic!("style is {:?}", wide.style);
        };
        assert!(all.len() > candidates.len());
        for c in all {
            if c.score < wide_best - 90 {
                assert!(candidates.iter().all(|n| n.mv != c.mv), "{} ({}) is not near", c.mv, c.score);
            }
        }
    }

    #[test]
    fn style_pass_respects_the_budget_and_the_score_limit() {
        let pos = Position::from_fen(MIDDLEGAME).unwrap();
        let eval = EvalParams::full();
        for nodes in [0u64, 1, 30, 200, 1500, 5000, 20_000] {
            let mut tables = Tables::new();
            let inp = styled_input(&pos, &eval, nodes, 100, 20);
            let out = search(&inp, &mut tables, &mut SilentMonitor);
            assert_eq!((out.nodes, out.stop), (nodes, StopReason::Nodes));
            match &out.style {
                StyleOutcome::On { depth, candidates, best_score, .. } => {
                    // The pass ran within the first quarter of the budget.
                    assert!(*depth >= 1 && *depth <= out.depth);
                    assert_eq!(*best_score, out.score);
                    assert!(out.style_nodes <= nodes / 4 + nodes / 2);
                    assert!(candidates.iter().all(|c| c.mv != out.best_move));
                    assert!(candidates.iter().all(|c| c.score >= best_score - 20 && c.score <= *best_score));
                }
                StyleOutcome::Off(why) => {
                    assert_eq!(*why, StyleOff::Depth, "at {nodes}");
                    assert_eq!(out.style_nodes, 0);
                }
                StyleOutcome::Disabled => panic!("the pass was asked for"),
            }
            if nodes == 0 {
                assert_eq!(out.style, StyleOutcome::Off(StyleOff::Depth));
            }
        }
        // A won position: no candidates are looked for at all, so the
        // search costs exactly what it costs without the pass.
        let won = Position::from_fen("6k1/5pp1/7p/8/8/8/5PPP/3R2K1 w - - 0 1").unwrap();
        let mut tables = Tables::new();
        let with = search(&styled_input(&won, &eval, u64::MAX, 4, 20), &mut tables, &mut SilentMonitor);
        let mut tables = Tables::new();
        let without = search(&input(&won, &eval, u64::MAX, 4), &mut tables, &mut SilentMonitor);
        assert_eq!(with.style, StyleOutcome::Off(StyleOff::Score));
        assert_eq!((with.nodes, with.best_move, with.score), (without.nodes, without.best_move, without.score));
        // A mate in sight and a forced move.
        let mate = Position::from_fen("6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1").unwrap();
        let mut tables = Tables::new();
        let out = search(&styled_input(&mate, &eval, u64::MAX, 3, 20), &mut tables, &mut SilentMonitor);
        assert_eq!(out.style, StyleOutcome::Off(StyleOff::Mate));
        let forced =
            Position::from_fen("r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4").unwrap();
        let mut tables = Tables::new();
        let out = search(&styled_input(&forced, &eval, 3000, 100, 20), &mut tables, &mut SilentMonitor);
        assert_eq!(out.style, StyleOutcome::Off(StyleOff::Forced));
    }

    #[test]
    fn deeper_iterations_strike_candidates_out() {
        let pos = Position::from_fen(MIDDLEGAME).unwrap();
        let eval = EvalParams::full();
        let mut tables = Tables::new();
        let mut monitor = SilentMonitor;
        let inp = styled_input(&pos, &eval, u64::MAX, 4, 30);
        let mut s = Searcher::new(&inp, &mut tables, &mut monitor);
        let (a, b, c, d) =
            (s.root_moves[0].mv, s.root_moves[1].mv, s.root_moves[2].mv, s.root_moves[3].mv);
        let cand = |mv: Move, score: i32| StyleCandidate { mv, score, pv: vec![mv] };
        // A pass at depth 3: a was best with 40; b, c and d were within the
        // window of 30. Iteration 5 then searched b (at most 31) and c (at
        // most -50) again, but not d.
        let pass = || StylePass {
            depth: 3,
            best: cand(a, 40),
            candidates: vec![cand(b, 35), cand(c, 25), cand(d, 12)],
        };
        for (i, (depth, score)) in [(5, 42), (5, 31), (5, -50), (3, 12)].into_iter().enumerate() {
            s.root_moves[i].depth = depth;
            s.root_moves[i].score = score;
        }
        let moves = |outcome: &StyleOutcome| match outcome {
            StyleOutcome::On { candidates, .. } => {
                candidates.iter().map(|c| (c.mv, c.score)).collect::<Vec<_>>()
            }
            other => panic!("style is {other:?}"),
        };

        // Final best a with 42: the floor is 12. c was refuted by the deeper
        // iteration; b keeps the lower of its two scores; d stays.
        s.style = Some(pass());
        let out = s.style_outcome(a, 42);
        assert_eq!(moves(&out), vec![(b, 31), (d, 12)]);
        assert!(matches!(out, StyleOutcome::On { depth: 3, best_score: 42, window: 30, .. }));
        // Final best a with 45: the floor is 15 and d's own score is below.
        s.style = Some(pass());
        assert_eq!(moves(&s.style_outcome(a, 45)), vec![(b, 31)]);
        // A candidate is never reported above the best score.
        s.style = Some(pass());
        assert_eq!(moves(&s.style_outcome(a, 30)), vec![(b, 30), (d, 12)]);
        // A deeper iteration made b the best move (with 44): the old best a
        // is a candidate like the others, with what the deeper look left of
        // its score (a's entry now says 42).
        s.style = Some(pass());
        assert_eq!(moves(&s.style_outcome(b, 44)), vec![(a, 40)]);
        s.root_moves[0].score = 10;
        s.style = Some(pass());
        assert_eq!(moves(&s.style_outcome(b, 44)), Vec::new());

        // Off: beyond two pawns, a mate, no pass at all.
        s.style = Some(pass());
        assert_eq!(s.style_outcome(a, 201), StyleOutcome::Off(StyleOff::Score));
        s.style = Some(pass());
        assert_eq!(s.style_outcome(a, -MATE_SCORE + 7), StyleOutcome::Off(StyleOff::Mate));
        s.style = None;
        assert_eq!(s.style_outcome(a, 42), StyleOutcome::Off(StyleOff::Depth));
        s.style = Some(pass());
        assert!(matches!(s.style_outcome(a, 200), StyleOutcome::On { .. }));
    }

    #[test]
    fn root_noise_never_invents_a_mate() {
        // White mates in two (1.Kb6 or 1.Kc7); with noise the other root
        // moves must not turn into shorter mates.
        let pos = Position::from_fen("k7/8/2K5/8/8/8/8/7R w - - 0 1").unwrap();
        let eval = EvalParams::standard();
        for seed in 0..40u64 {
            let mut tables = Tables::new();
            let mut inp = input(&pos, &eval, 6000, 100);
            inp.noise = Noise::new(seed, Color::White, 30, 90);
            let out = search(&inp, &mut tables, &mut SilentMonitor);
            assert_eq!(Score::from_internal(out.score), Score::Mate(2), "seed {seed}");
            assert!(["c6b6", "c6c7"].contains(&out.best_move.to_uci().as_str()), "seed {seed}");
        }
    }
}

/// The tree-policy hooks and the embedded searcher.
#[cfg(test)]
mod policy_tests {
    use super::*;
    use crate::family::{EngineOptions, SilentMonitor};
    use crate::profile::Profile;

    const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";

    /// The normal tree spelled out as a policy of its own.
    struct Plain;

    impl TreePolicy for Plain {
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
            s.negamax(depth, ply, alpha, beta, is_pv, can_null, last_to)
        }

        fn static_eval(s: &mut Searcher<'_, Self>) -> i32 {
            s.noisy_eval()
        }
    }

    /// What `Probe` saw (shared, because `run` consumes the searcher).
    #[derive(Default)]
    struct Log {
        initialised: usize,
        /// Nodes and completed iterations when `prepare_root` ran.
        prepared: Option<(u64, usize)>,
        iterations: Vec<u32>,
    }

    /// Records the hooks it sees; repeats depth 2 once and favours one root
    /// move by a bonus.
    #[derive(Default)]
    struct Probe {
        favour: Option<Move>,
        bonus: i32,
        repeated: bool,
        log: std::rc::Rc<std::cell::RefCell<Log>>,
    }

    impl TreePolicy for Probe {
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
            s.negamax(depth, ply, alpha, beta, is_pv, can_null, last_to)
        }

        fn static_eval(s: &mut Searcher<'_, Self>) -> i32 {
            s.noisy_eval()
        }

        fn init_root(s: &mut Searcher<'_, Self>) {
            s.tree.log.borrow_mut().initialised = s.root_moves.len();
        }

        fn prepare_root(s: &mut Searcher<'_, Self>) {
            let done = s.tree.log.borrow().iterations.len();
            s.tree.log.borrow_mut().prepared = Some((s.nodes(), done));
        }

        fn after_iteration(s: &mut Searcher<'_, Self>, depth: u32, _score: i32) -> IterNext {
            s.tree.log.borrow_mut().iterations.push(depth);
            if depth == 2 && !s.tree.repeated {
                s.tree.repeated = true;
                return IterNext::RepeatDepth;
            }
            IterNext::Deeper
        }

        fn root_bonus(s: &Searcher<'_, Self>, index: usize) -> i32 {
            if Some(s.root_moves[index].mv) == s.tree.favour {
                s.tree.bonus
            } else {
                0
            }
        }
    }

    fn player_input<'a>(pos: &'a Position, eval: &'a EvalParams, nodes: u64) -> SearchInput<'a> {
        let e = Profile::from_json(r#"{"abilities": {"focus": 3, "vision": 6}, "personality": {"aggression": 150}}"#)
            .unwrap()
            .effective();
        let params = SearchParams::for_player(&e, &EngineOptions::default(), false);
        SearchInput {
            position: pos,
            eval,
            params,
            noise: Noise::new(17, pos.side_to_move(), params.eval_noise_cp, params.root_noise_cp),
            budget: Budget::fixed(nodes),
            max_depth: 100,
            deadline: None,
            report: false,
            style: true,
            searchmoves: None,
        }
    }

    #[test]
    fn a_policy_with_the_default_hooks_searches_like_alpha_beta() {
        let pos = Position::from_fen(MIDDLEGAME).unwrap();
        let eval = EvalParams::full();
        for nodes in [0u64, 1, 300, 5000, 30_000] {
            let inp = player_input(&pos, &eval, nodes);
            let mut a = Tables::new();
            let mut b = Tables::new();
            let ab = search(&inp, &mut a, &mut SilentMonitor);
            let plain = search_with(&inp, &mut b, &mut SilentMonitor, Plain);
            assert_eq!(ab, plain, "{nodes} nodes");
            assert_eq!(a.tt.used(), b.tt.used());
        }
    }

    #[test]
    fn the_hooks_are_called_where_documented() {
        let pos = Position::from_fen(MIDDLEGAME).unwrap();
        let eval = EvalParams::full();
        let mut inp = player_input(&pos, &eval, u64::MAX);
        inp.max_depth = 4;
        inp.noise = Noise::SILENT;
        let mut tables = Tables::new();
        let mut monitor = SilentMonitor;
        let probe = Probe::default();
        let log = std::rc::Rc::clone(&probe.log);
        let s = Searcher::with_tree(&inp, &mut tables, &mut monitor, probe);
        assert_eq!(log.borrow().initialised, pos.legal_moves().len());
        assert_eq!(log.borrow().prepared, None);
        assert_eq!(s.tree().bonus, 0);
        let out = s.run(inp.max_depth, inp.budget, false);
        assert_eq!(out.depth, 4);
        // prepare_root ran before the first node and the first iteration;
        // after_iteration saw every iteration, depth 2 twice.
        assert_eq!(log.borrow().prepared, Some((0, 0)));
        assert_eq!(log.borrow().iterations, vec![1, 2, 2, 3, 4]);
        // A bonus of three pawns makes an ordinary move the best one, and
        // its score carries the bonus like root noise.
        let quiet = pos.parse_uci_move("a2a3").unwrap();
        assert_ne!(out.best_move, quiet);
        let mut tables = Tables::new();
        let probe = Probe { favour: Some(quiet), bonus: 300, ..Probe::default() };
        let mut monitor = SilentMonitor;
        let s = Searcher::with_tree(&inp, &mut tables, &mut monitor, probe);
        let favoured = s.run(inp.max_depth, inp.budget, false);
        assert_eq!(favoured.best_move, quiet);
        assert!(favoured.score > out.score + 150, "{} vs {}", favoured.score, out.score);
    }

    #[test]
    fn searchmoves_restricts_the_root() {
        let pos = Position::from_fen(MIDDLEGAME).unwrap();
        let eval = EvalParams::full();
        let only = vec![pos.parse_uci_move("a2a3").unwrap(), pos.parse_uci_move("h2h3").unwrap()];
        let mut inp = player_input(&pos, &eval, 4000);
        inp.searchmoves = Some(only.clone());
        let out = search(&inp, &mut Tables::new(), &mut SilentMonitor);
        assert!(only.contains(&out.best_move));
        assert_eq!(out.root_moves.len(), 2);
        assert_eq!(out.nodes, 4000);
        // No allowed move is legal here: nothing is restricted.
        inp.searchmoves = Some(vec![Move::NULL]);
        let out = search(&inp, &mut Tables::new(), &mut SilentMonitor);
        assert_eq!(out.root_moves.len(), pos.legal_moves().len());
        // One allowed move: the choice is "forced".
        inp.searchmoves = Some(vec![only[0]]);
        let out = search(&inp, &mut Tables::new(), &mut SilentMonitor);
        assert_eq!((out.best_move, out.style.clone()), (only[0], StyleOutcome::Off(StyleOff::Forced)));
    }

    #[test]
    fn the_embedded_searcher_counts_every_node() {
        let pos = Position::from_fen(MIDDLEGAME).unwrap();
        let eval = EvalParams::full();
        let mut inp = player_input(&pos, &eval, 600);
        inp.style = false;
        let mut tables = Tables::new();
        let mut monitor = SilentMonitor;
        let mut s = Searcher::embedded(&inp, &mut tables, &mut monitor);
        assert!(s.root_moves().is_empty());
        s.poll();
        let m = pos.parse_uci_move("d3h7").unwrap();
        assert!(s.enter(m));
        assert_eq!(s.nodes(), 1);
        assert_ne!(s.pos().key(), pos.key());
        let q = s.qsearch_here(1, -INFINITY, INFINITY);
        assert!(q.abs() < MATE_BOUND);
        assert_eq!(s.nodes(), 1 + s.qnodes());
        s.leave();
        assert_eq!(s.pos().key(), pos.key());
        let before = s.nodes();
        let v = s.negamax_here(2, 0, -INFINITY, INFINITY);
        assert!(!s.stopped() && s.nodes() > before && v.abs() < MATE_BOUND);
        // The node limit holds and stops the searcher.
        s.set_node_limit(s.nodes() + 3);
        let _ = s.negamax_here(6, 0, -INFINITY, INFINITY);
        assert!(s.stopped());
        assert_eq!(s.stop_reason(), Some(StopReason::Nodes));
        assert!(s.nodes() <= 600);
        assert!(!s.enter(m));
    }
}
