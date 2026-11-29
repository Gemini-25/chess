//! The "knowledge" family (지식형): a heavy evaluation and a shallow
//! search (docs/m3-families.md, section 6).
//!
//! The evaluation has the twelve regular groups at a knowledge step four
//! above the player's positional sense plus up to twelve heavy terms
//! (`eval::heavy`). The search is alpha-beta whose move ordering enters the
//! positions the moves lead to and evaluates them (`search`): those
//! positions are nodes like every other, so a large part of the budget
//! goes into evaluating, and the depth the iterative deepening reaches
//! within the budget is shallower than an alpha-beta player's. The
//! evaluation decides; deep tactics are missed. The depth is not fixed: it
//! is whatever the budget reaches.
//!
//! | ability    | lever                                                         |
//! |------------|---------------------------------------------------------------|
//! | vision     | quiet-move limit of alpha-beta on the evaluation-ordered list |
//! |            | and the killer slots (1 below vision 10, else 2)              |
//! | focus      | evaluation and root-score noise (`common::setup`)             |
//! | mental     | the extra noise under pressure (`common::game`)               |
//! | opening    | book moves (`common::book`)                                   |
//! | endgame    | `EvalParams`: endgame rules and grasp                         |
//! | positional | knowledge step `ladder_step + 4` (at most 20) and the number  |
//! |            | of heavy terms (2 at 1, 7 at 10, 12 at 20)                    |
//! | memory     | transposition and history tables (`common::setup`); the       |
//! |            | evaluation cache depends on `Hash` only                       |
//!
//! Personality: the evaluation weights act on the heavy terms through
//! their groups (fixed to the player's colour), and the personality choice
//! among the near-equal root moves is that of alpha-beta
//! (`common::style`).
//!
//! The family pack (`pack`): level 1 reads quiet checks in the quiescence
//! search, level 2 trades ordering cost for depth (stage 3 from depth 3,
//! reverse futility pruning, single-reply extension), level 3 goes further
//! (stage 3 from depth 4, recapture extension, more quiescence checks,
//! steeper reductions). Talent and book moves follow the shared rules.
//!
//! Info line (after `style`): `evalnodes=<n>` on every ordinary move, the
//! nodes entered for ordering (part of the move's nodes).
//!
//! State kept between moves (cleared by `new_game`): the transposition and
//! history tables, the evaluation cache, the book tables and the shared
//! game state.

pub mod pack;
pub mod search;

use crate::eval::{evaluate, evaluate_with, heavy, trace_with, EvalParams, HeavyKnowledge};
use crate::family::alphabeta::params::{PackFeatures, QuietLimit, SearchParams};
use crate::family::alphabeta::search::{search_with, SearchInput, Tables};
use crate::family::common::budget::move_allowance;
use crate::family::common::driver::{self, CoreOutcome, FamilyCore, MoveContext};
use crate::family::common::game::GameState;
use crate::family::common::noise::Noise;
use crate::family::common::setup::PlayerSetup;
use crate::family::{full_eval_trace, Family, SearchMonitor, SearchRequest, SearchResult};
use crate::limits::Deadline;
use crate::position::Position;
use crate::profile::{Effective, Profile};
use crate::types::Move;

use search::{EvalCache, KnowledgeConfig, KnowledgeTree, RunStats};

pub const NAME: &str = "knowledge";

/// Search parameters of a knowledge player: the shared values plus the
/// vision limit and the killer slots of alpha-beta. The alpha-beta pack is
/// never used.
pub fn knowledge_params(setup: &PlayerSetup, vision: u8) -> SearchParams {
    let mut params =
        SearchParams::from_setup(setup, QuietLimit::for_vision(vision), if vision >= 10 { 2 } else { 1 });
    params.pack = PackFeatures::NONE;
    params
}

/// The evaluation of a knowledge player: the regular part and the heavy
/// terms (the personality is the side to move's until `for_player`).
pub fn knowledge_eval(e: &Effective) -> (EvalParams, HeavyKnowledge) {
    (
        EvalParams::knowledge_player(e.positional, e.endgame, &e.personality, &e.eval_weights),
        HeavyKnowledge::for_level(e.positional),
    )
}

/// The knowledge part of a move (`common::driver` does the rest).
pub struct KnowledgeCore {
    tables: Tables,
    book: Tables,
    cache: EvalCache,
    /// `evalnodes` of the last ordinary move (taken by `family_lines`).
    evalnodes: Option<u64>,
    /// The evaluation cache is on (tests switch it off).
    use_cache: bool,
}

impl KnowledgeCore {
    fn new() -> KnowledgeCore {
        KnowledgeCore {
            tables: Tables::new(),
            book: Tables::new(),
            cache: EvalCache::new(),
            evalnodes: None,
            use_cache: true,
        }
    }
}

impl FamilyCore for KnowledgeCore {
    const NAME: &'static str = NAME;

    fn clear(&mut self) {
        self.tables.clear();
        self.book.clear();
        self.cache.clear();
        self.evalnodes = None;
    }

    fn book_tables(&mut self) -> &mut Tables {
        &mut self.book
    }

    fn play(&mut self, ctx: &MoveContext<'_>, monitor: &mut dyn SearchMonitor) -> CoreOutcome {
        let e = ctx.e;
        let pos = ctx.pos;
        let params = knowledge_params(&ctx.setup, e.vision);
        let (eval, heavy) = knowledge_eval(e);
        // The whole tree is judged by this player (its aggression weighs
        // its own king terms and the opponent's differently).
        let eval = eval.for_player(pos.side_to_move());
        let noise = Noise::new(ctx.options.seed, pos.side_to_move(), params.eval_noise_cp, params.root_noise_cp);
        self.tables.fit(&params);
        self.tables.age();
        self.cache.fit(ctx.options.hash_mb);
        let mut cfg = KnowledgeConfig::for_level(ctx.setup.pack_level);
        cfg.use_cache = self.use_cache;
        let mut stats = RunStats::default();
        let input = SearchInput {
            position: pos,
            eval: &eval,
            params,
            noise,
            budget: ctx.budget,
            max_depth: ctx.limits.max_depth,
            deadline: Deadline::from_limits(ctx.limits),
            report: true,
            style: true,
            searchmoves: ctx.limits.searchmoves.clone(),
        };
        let tree = KnowledgeTree::new(cfg, heavy, &mut self.cache, &mut stats);
        let out = search_with(&input, &mut self.tables, monitor, tree);
        self.evalnodes = Some(stats.evalnodes);
        out.into_core()
    }

    fn family_lines(&mut self, _pos: &Position, _played: Move, book: bool) -> Vec<(String, String)> {
        match self.evalnodes.take() {
            Some(n) if !book => vec![("evalnodes".to_string(), n.to_string())],
            _ => Vec::new(),
        }
    }
}

/// The knowledge family.
pub struct Knowledge {
    core: KnowledgeCore,
    game: GameState,
}

impl Knowledge {
    pub fn new() -> Knowledge {
        Knowledge { core: KnowledgeCore::new(), game: GameState::new() }
    }
}

impl Default for Knowledge {
    fn default() -> Knowledge {
        Knowledge::new()
    }
}

impl Family for Knowledge {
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

    /// The heavy evaluation (the referee: the full alpha-beta evaluation).
    fn static_eval(&self, pos: &Position, profile: &Profile) -> i32 {
        let e = profile.effective();
        if e.referee {
            return evaluate(pos, &EvalParams::from_profile(profile));
        }
        let (params, heavy) = knowledge_eval(&e);
        evaluate_with(pos, &params, &heavy)
    }

    /// The groups with the heavy terms in them, then one `heavy` line per
    /// term that is on (the referee: the alpha-beta trace).
    fn eval_trace(&self, pos: &Position, profile: &Profile) -> (Vec<String>, i32) {
        let e = profile.effective();
        if e.referee {
            return full_eval_trace(pos, profile);
        }
        let (params, heavy) = knowledge_eval(&e);
        let t = trace_with(pos, &params, &heavy);
        let mut lines = vec![format!("positional {} endgame {}", params.positional(), params.endgame())];
        lines.extend(t.lines());
        lines.extend(heavy::trace_lines(pos, &params, heavy));
        (lines, t.side_to_move)
    }
}

#[cfg(test)]
mod tests;
