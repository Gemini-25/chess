//! The "mcts" family (MCTS, 직관파): Monte Carlo tree search with integers
//! only (docs/m3-families.md, section 7).
//!
//! PUCT selection with progressive widening (`select`), leaves valued by
//! the alpha-beta quiescence search and the player's evaluation (`leaf`),
//! values on the win-probability-like Q scale (`common::scale`), and a
//! backup that mixes the average of a position's samples with the best
//! value of its visited children at a fixed family ratio
//! (`MCTS_MIX_AVG_PERMILLE`, average share at least 30 %). Moves are
//! proven won or lost when the tree reaches a mate (`search`). The tree is
//! built anew for every move (`MCTS_TREE_REUSE` keeps the subtree of the
//! reply, off by default) and lives within a memory limit counted in
//! entries (`tree`).
//!
//! | ability    | lever                                                         |
//! |------------|---------------------------------------------------------------|
//! | vision     | width of the progressive widening (`select::Widening`); the   |
//! |            | quiet-move limit of the pack's verification search            |
//! | focus      | evaluation noise in the leaves' quiescence search, root noise |
//! |            | of the final choice (`common::setup`)                         |
//! | mental     | the extra noise under pressure (`common::game`)               |
//! | opening    | book moves (`common::book`)                                   |
//! | endgame    | `EvalParams`: endgame rules and grasp                         |
//! | positional | `EvalParams`: the knowledge step                              |
//! | memory     | node limit of the tree (`8 x table_entries`), size of the     |
//! |            | leaf cache, size of the verification tables (pack)            |
//!
//! Personality: the evaluation weights act in the leaves (fixed to the
//! player's colour); the personality chooses among the near-equal root
//! moves by visits (`search::Run::style_outcome`, no extra search).
//!
//! Family pack (`pack`): a shallow alpha-beta verification of new children
//! near the root, and a verification of every root move before the first
//! playout (at most a quarter of the move's nodes).
//!
//! Info lines (after `style`, never for book moves and the referee):
//! `playouts=<n> treenodes=<n> walknodes=<n> treebytes=<n> treefull=<0|1>`,
//! and with the pack `verifynodes=<n> rootverify=<depth>`.
//!
//! State kept between moves (cleared by `new_game`): the leaf cache, the
//! verification tables, the book tables, the game state, the game track
//! and (with `MCTS_TREE_REUSE`) the kept tree.

pub mod leaf;
pub mod pack;
pub mod prior;
pub mod search;
pub mod select;
pub mod tree;

use crate::eval::EvalParams;
use crate::family::alphabeta::params::{PackFeatures, QuietLimit, SearchParams};
use crate::family::alphabeta::search::{SearchInput, Searcher, Tables};
use crate::family::common::budget::move_allowance;
use crate::family::common::driver::{self, CoreOutcome, FamilyCore, MoveContext};
use crate::family::common::game::GameState;
use crate::family::common::noise::Noise;
use crate::family::common::setup::{history_slots, PlayerSetup, TT_MIN_ENTRIES};
use crate::family::common::track::GameTrack;
use crate::family::{Family, SearchMonitor, SearchRequest, SearchResult};
use crate::limits::Deadline;
use crate::position::Position;
use crate::profile::{Effective, Profile};
use crate::types::Move;

use leaf::LeafCache;
use search::{playout_cap, Run, RunStats};
use select::Widening;
use tree::{State, Tree, MCTS_TREE_HASH_MULT, MCTS_TREE_NODES_PER_ENTRY};

pub const NAME: &str = "mcts";

/// How the nodes of moving the board through the tree are counted
/// (docs 7.10; the user decides before the exchange-rate measurement).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CountRule {
    /// (A) Every move made from the common ancestor down to the end
    /// position counts.
    Rewalk,
    /// (B) Only the move into the end position counts.
    LeafOnly,
}

/// Strength knobs (docs 7.17). Their values are those of the design until
/// measurements change them.
pub const MCTS_COUNT_RULE: CountRule = CountRule::Rewalk;
pub const MCTS_TREE_REUSE: bool = false;
pub const MCTS_EXPAND_EVAL: bool = false;
/// Share (permille) of the average in the backup; at least
/// `MCTS_MIX_AVG_MIN_PERMILLE` (the spec: the average's share is 30 % or
/// more).
pub const MCTS_MIX_AVG_PERMILLE: i64 = 500;
pub const MCTS_MIX_AVG_MIN_PERMILLE: i64 = 300;
const _: () = assert!(MCTS_MIX_AVG_PERMILLE >= MCTS_MIX_AVG_MIN_PERMILLE && MCTS_MIX_AVG_PERMILLE <= 1000);
/// Strength of the exploration term (Q scale: 1.0).
pub const MCTS_C_PUCT: i64 = 1_000_000;
/// Unvisited children count this much below their parent (about 52 cp
/// near 0).
pub const MCTS_FPU_REDUCTION: i64 = 120_000;

/// The knobs of one family object.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MctsConfig {
    pub count_rule: CountRule,
    pub tree_reuse: bool,
    pub expand_eval: bool,
    pub mix_avg_permille: i64,
    pub c_puct: i64,
    pub fpu_reduction: i64,
    /// The leaf cache is used (tests switch it off).
    pub use_cache: bool,
    /// Tests: check after every board move that the board is where the
    /// path ends.
    pub check_board: bool,
}

impl MctsConfig {
    /// The values of league builds.
    pub const LEAGUE: MctsConfig = MctsConfig {
        count_rule: MCTS_COUNT_RULE,
        tree_reuse: MCTS_TREE_REUSE,
        expand_eval: MCTS_EXPAND_EVAL,
        mix_avg_permille: MCTS_MIX_AVG_PERMILLE,
        c_puct: MCTS_C_PUCT,
        fpu_reduction: MCTS_FPU_REDUCTION,
        use_cache: true,
        check_board: false,
    };

    /// The configuration a new family object starts with: `LEAGUE`, or in
    /// tuning builds what `tuning::set` made of it.
    pub fn current() -> MctsConfig {
        #[cfg(feature = "tuning")]
        {
            tuning::get()
        }
        #[cfg(not(feature = "tuning"))]
        {
            MctsConfig::LEAGUE
        }
    }
}

/// Development hook (cargo feature `tuning`, never part of a league
/// build): changes the knobs of every MCTS family object created later in
/// the process, so that `examples/abmatch` can measure them.
#[cfg(feature = "tuning")]
pub mod tuning {
    use super::{CountRule, MctsConfig, MCTS_MIX_AVG_MIN_PERMILLE};
    use std::sync::Mutex;

    static CONFIG: Mutex<MctsConfig> = Mutex::new(MctsConfig::LEAGUE);

    pub fn get() -> MctsConfig {
        *CONFIG.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// `key=value`: `count=rewalk|leafonly`, `reuse=0|1`, `expand=0|1`,
    /// `mix=<permille, 300..=1000>`, `cpuct=<n>`, `fpu=<n>`.
    pub fn set(spec: &str) -> Result<(), String> {
        let (key, value) = spec.split_once('=').ok_or("an MCTS knob is key=value")?;
        let mut c = get();
        let number = || value.parse::<i64>().map_err(|_| format!("bad value in {spec}"));
        match key {
            "count" => {
                c.count_rule = match value {
                    "rewalk" | "a" | "A" => CountRule::Rewalk,
                    "leafonly" | "b" | "B" => CountRule::LeafOnly,
                    _ => return Err(format!("bad count rule in {spec}")),
                }
            }
            "reuse" => c.tree_reuse = number()? != 0,
            "expand" => c.expand_eval = number()? != 0,
            "mix" => {
                let m = number()?;
                if !(MCTS_MIX_AVG_MIN_PERMILLE..=1000).contains(&m) {
                    return Err(format!("mix must be within {MCTS_MIX_AVG_MIN_PERMILLE}..=1000"));
                }
                c.mix_avg_permille = m;
            }
            "cpuct" => c.c_puct = number()?.max(0),
            "fpu" => c.fpu_reduction = number()?,
            _ => return Err(format!("unknown MCTS knob {key}")),
        }
        *CONFIG.lock().unwrap_or_else(|e| e.into_inner()) = c;
        Ok(())
    }
}

/// Parameters of the embedded alpha-beta searcher of an MCTS player: the
/// shared values, the vision limit and killer slots of alpha-beta for the
/// pack's verification, never the alpha-beta pack. Without the pack the
/// verification tables are not used and get the smallest size.
pub fn mcts_params(setup: &PlayerSetup, vision: u8) -> SearchParams {
    let mut params =
        SearchParams::from_setup(setup, QuietLimit::for_vision(vision), if vision >= 10 { 2 } else { 1 });
    params.pack = PackFeatures::NONE;
    if setup.pack_level == 0 {
        params.tt_entries = TT_MIN_ENTRIES;
        params.history_slots = history_slots(TT_MIN_ENTRIES);
    }
    params
}

/// The evaluation of an MCTS player (that of alpha-beta).
pub fn mcts_eval(e: &Effective) -> EvalParams {
    EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights)
}

/// What `family_lines` prints for the last ordinary move.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct LastMove {
    stats: RunStats,
    pack_level: u8,
}

/// The MCTS part of a move (`common::driver` does the rest).
pub struct MctsCore {
    /// Verification tables (the pack's alpha-beta searches).
    tables: Tables,
    book: Tables,
    cache: LeafCache,
    tree: Tree,
    track: GameTrack,
    /// `MCTS_TREE_REUSE`: the kept tree's root is the position after this
    /// many moves of the game.
    kept_len: Option<usize>,
    /// The position of this move continues the last one (`track`).
    continued: bool,
    cfg: MctsConfig,
    last: Option<LastMove>,
}

impl MctsCore {
    fn new(cfg: MctsConfig) -> MctsCore {
        MctsCore {
            tables: Tables::new(),
            book: Tables::new(),
            cache: LeafCache::new(),
            tree: Tree::new(),
            track: GameTrack::new(),
            kept_len: None,
            continued: false,
            cfg,
            last: None,
        }
    }

    /// The node of the kept tree that is the root of `pos` (the grandchild
    /// reached by the two moves since the kept root), when it can be kept.
    fn kept_root(&self, pos: &Position) -> Option<u32> {
        let len = pos.history_len();
        if !self.continued || self.kept_len != Some(len.checked_sub(2)?) || self.tree.nodes.is_empty() {
            return None;
        }
        let history = pos.history_moves();
        let mut n = 0u32;
        for &m in &history[len - 2..] {
            let range = self.tree.stub_range(n);
            let st = self.tree.stubs[range].iter().find(|st| st.mv == m)?;
            if !st.has_node() {
                return None;
            }
            n = st.node;
        }
        let node = &self.tree.nodes[n as usize];
        (node.state == State::Expanded && node.stub_len > 0).then_some(n)
    }

    /// A hash of the state kept between moves (tests: book moves and the
    /// referee leave it alone). The game track is not part of it.
    pub fn state_digest(&self) -> u64 {
        let mut h = self.cache.digest();
        for v in [
            self.tables.tt.used() as u64,
            self.tables.tt.len() as u64,
            self.tree.nodes.len() as u64,
            self.tree.stubs.len() as u64,
            self.kept_len.map_or(u64::MAX, |l| l as u64),
        ] {
            h = (h ^ v).wrapping_mul(0x0000_0100_0000_01B3);
        }
        h
    }
}

impl FamilyCore for MctsCore {
    const NAME: &'static str = NAME;

    fn clear(&mut self) {
        self.tables.clear();
        self.book.clear();
        self.cache.clear();
        self.tree.clear();
        self.track.clear();
        self.kept_len = None;
        self.continued = false;
        self.last = None;
    }

    fn book_tables(&mut self) -> &mut Tables {
        &mut self.book
    }

    fn before_move(&mut self, pos: &Position, _e: &Effective, _setup: &PlayerSetup, book: bool) {
        self.continued = self.track.advance(pos);
        if book {
            // A kept tree is two moves older than the next ordinary move.
            self.kept_len = None;
        }
    }

    fn play(&mut self, ctx: &MoveContext<'_>, monitor: &mut dyn SearchMonitor) -> CoreOutcome {
        let e = ctx.e;
        let pos = ctx.pos;
        let side = pos.side_to_move();
        let params = mcts_params(&ctx.setup, e.vision);
        // The whole tree is judged by this player (its aggression weighs
        // its own king terms and the opponent's differently).
        let eval = mcts_eval(e).for_player(side);
        let noise = Noise::new(ctx.options.seed, side, params.eval_noise_cp, params.root_noise_cp);
        self.tables.fit(&params);
        self.tables.age();
        let entries = ctx.setup.tt_entries;
        self.cache.fit(entries, ctx.options.hash_mb);
        let node_cap = MCTS_TREE_NODES_PER_ENTRY.saturating_mul(entries);
        let byte_cap = MCTS_TREE_HASH_MULT * ctx.options.hash_mb.max(1) as u64 * (1 << 20);
        let keep = if self.cfg.tree_reuse && ctx.limits.searchmoves.is_none() { self.kept_root(pos) } else { None };
        self.tree.set_limits(node_cap, byte_cap, self.cfg.expand_eval);
        match keep {
            Some(n) => self.tree.keep_subtree(n),
            None => self.tree.clear(),
        }

        let mut root_moves: Vec<Move> = pos.legal_moves().as_slice().to_vec();
        if let Some(only) = &ctx.limits.searchmoves {
            if root_moves.iter().any(|m| only.contains(m)) {
                root_moves.retain(|m| only.contains(m));
            }
        }
        let input = SearchInput {
            position: pos,
            eval: &eval,
            params,
            noise,
            budget: ctx.budget,
            max_depth: ctx.limits.max_depth,
            deadline: Deadline::from_limits(ctx.limits),
            report: false,
            style: false,
            searchmoves: None,
        };
        let mut s = Searcher::embedded(&input, &mut self.tables, monitor);
        let mut run = Run::new(
            &mut s,
            &mut self.tree,
            &mut self.cache,
            self.cfg,
            Widening::for_vision(e.vision),
            ctx.setup.pack_level,
            ctx.budget,
            playout_cap(ctx.limits.max_depth),
            ctx.setup.draw_score,
            ctx.setup.style_window_cp,
        );
        run.set_root(&root_moves);
        let out = run.search();
        self.last = Some(LastMove { stats: run.stats, pack_level: ctx.setup.pack_level });
        self.kept_len = self.cfg.tree_reuse.then_some(pos.history_len());
        out
    }

    fn family_lines(&mut self, _pos: &Position, _played: Move, book: bool) -> Vec<(String, String)> {
        // `last` is always that of the move being printed: an ordinary
        // move sets it in `play`, a book move prints nothing and the
        // referee prints no family line.
        let Some(last) = self.last else {
            return Vec::new();
        };
        if book {
            return Vec::new();
        }
        let st = &last.stats;
        let mut lines = vec![(
            "playouts".to_string(),
            format!(
                "{} treenodes={} walknodes={} treebytes={} treefull={}",
                st.playouts, st.tree_nodes, st.walk, st.tree_bytes, st.tree_full as u8
            ),
        )];
        if last.pack_level >= 1 {
            lines.push(("verifynodes".to_string(), format!("{} rootverify={}", st.verify, st.rootverify)));
        }
        lines
    }
}

/// The MCTS family.
pub struct Mcts {
    core: MctsCore,
    game: GameState,
}

impl Mcts {
    pub fn new() -> Mcts {
        Mcts::with_config(MctsConfig::current())
    }

    /// A family object with other knobs (tests, tuning).
    pub fn with_config(cfg: MctsConfig) -> Mcts {
        Mcts { core: MctsCore::new(cfg), game: GameState::new() }
    }

    /// See `MctsCore::state_digest`.
    pub fn state_digest(&self) -> u64 {
        self.core.state_digest()
    }

    /// Counts of the last ordinary move (tests and diagnostics).
    pub fn last_stats(&self) -> Option<RunStats> {
        self.core.last.map(|l| l.stats)
    }
}

impl Default for Mcts {
    fn default() -> Mcts {
        Mcts::new()
    }
}

impl Family for Mcts {
    fn name(&self) -> &'static str {
        NAME
    }

    fn new_game(&mut self) {
        driver::new_game(&mut self.core, &mut self.game);
    }

    fn node_allowance(&self, profile: &Profile, remaining: i64, increment: i64) -> u64 {
        move_allowance(remaining, increment, profile.effective().personality.budget_habit)
    }

    fn search(&mut self, request: &SearchRequest<'_>, monitor: &mut dyn SearchMonitor) -> SearchResult {
        driver::play_move(&mut self.core, &mut self.game, request, monitor)
    }
}

#[cfg(test)]
mod tests;
