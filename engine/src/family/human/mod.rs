//! The "human" family (선택 탐색, 인간형): Shannon's type B search
//! (docs/m3-families.md, section 5).
//!
//! Every position below the root looks at a few moves only: captures,
//! queen promotions and the first three quiet checks always, plus the K
//! best quiet moves by a cheap score computed without making the move
//! (`select`). The other quiet moves are never searched, so the same
//! nodes reach deeper, and a quiet defence or a quiet winning move the
//! cheap score ranks low is missed: the human mistakes of the family. The
//! root looks at K + 2 quiet moves, every quiet check, and the moves the
//! cheap score cannot judge: moves that claim a draw by the rules and,
//! from halfmove 80 on, the moves that reset the fifty-move counter
//! (`select::root_awareness`). The root's iterative deepening, the
//! quiescence search and the evaluation are those of the alpha-beta
//! family (`search`).
//!
//! | ability    | lever                                                         |
//! |------------|---------------------------------------------------------------|
//! | vision     | quiet candidates K (2 at 1, 5 at 10, 8 at 20; root K + 2) and |
//! |            | the killer slots (1 below vision 10, else 2)                  |
//! | focus      | evaluation and root-score noise (`common::setup`)             |
//! | mental     | the extra noise under pressure (`common::game`)               |
//! | opening    | book moves (`common::book`)                                   |
//! | endgame    | `EvalParams`: endgame rules and grasp; a player who knows     |
//! |            | rule 4 also gets the bare-king term of the cheap score        |
//! | positional | `EvalParams`: knowledge step; also the piece-square tables of |
//! |            | the cheap score                                               |
//! | memory     | transposition and history tables (`common::setup`)            |
//!
//! Personality: the evaluation weights of `EvalParams` (fixed to the
//! player's colour) and the personality choice among the root candidates
//! (`common::style`). The cheap score has no personality.
//!
//! The family pack (`pack`): level 1 checks the chosen move against every
//! reply with the nodes the main search left (`FamilyCore::finish`), level
//! 2 re-looks at dropped moves, level 3 strengthens both. Talent and
//! book moves follow the shared rules.
//!
//! Info lines (after `style`): `hsel=<average candidates x 10>
//! hroot=<root moves>/<legal moves>` on every ordinary move, and from pack
//! level 1 on `hcheck=ok|demoted hchecknodes=<n> hfrom=<move or -> hcheckdepth=<d>`.
//!
//! State kept between moves (cleared by `new_game`): the transposition and
//! history tables, the book tables and the shared game state.

pub mod pack;
pub mod search;
pub mod select;

use crate::eval::EvalParams;
use crate::family::alphabeta::params::{PackFeatures, QuietLimit, SearchParams};
use crate::family::alphabeta::search::{search_with, SearchInput, Searcher, Tables, INFINITY};
use crate::family::common::budget::{move_allowance, Budget};
use crate::family::common::driver::{self, CoreOutcome, FamilyCore, Finish, MoveContext};
use crate::family::common::game::GameState;
use crate::family::common::noise::Noise;
use crate::family::common::setup::PlayerSetup;
use crate::family::common::style::Choice;
use crate::family::{Family, SearchMonitor, SearchRequest, SearchResult, MAX_PLY};
use crate::limits::Deadline;
use crate::position::Position;
use crate::profile::{Effective, Profile};
use crate::types::Move;

use pack::{CheckInput, HUM_CHECK_SHARE_PERMILLE};
use search::{HumanConfig, HumanTree, RunState};
use select::quiet_candidates;

pub const NAME: &str = "human";

/// Search parameters of a human player: the shared values plus the killer
/// slots. The vision limit and the alpha-beta pack are never used.
pub fn human_params(setup: &PlayerSetup, vision: u8) -> SearchParams {
    let mut params = SearchParams::from_setup(setup, QuietLimit::NONE, if vision >= 10 { 2 } else { 1 });
    params.pack = PackFeatures::NONE;
    params
}

/// Node cap of the main search when the check follows (`share` permille
/// of the allowance goes to the check).
pub fn main_search_cap(allowance: u64, pack_level: u8) -> u64 {
    let share = HUM_CHECK_SHARE_PERMILLE[pack_level.min(3) as usize] as u128;
    (allowance as u128 * (1000 - share) / 1000) as u64
}

/// The check of one move, as reported.
#[derive(Clone, Debug, PartialEq, Eq)]
struct CheckReport {
    demoted: bool,
    nodes: u64,
    from: Option<Move>,
    depth: u32,
}

/// What the info lines of an ordinary move report.
#[derive(Clone, Debug, PartialEq, Eq)]
struct MoveReport {
    selected: u64,
    candidate_sum: u64,
    roots: usize,
    legal: usize,
    check: Option<CheckReport>,
}

/// The human part of a move (`common::driver` does the rest).
pub struct HumanCore {
    tables: Tables,
    book: Tables,
    run: RunState,
    /// Root moves of the main search in its final order (the check order
    /// when no iteration completed).
    roots: Vec<Move>,
    report: Option<MoveReport>,
}

impl HumanCore {
    fn new() -> HumanCore {
        HumanCore { tables: Tables::new(), book: Tables::new(), run: RunState::default(), roots: Vec::new(), report: None }
    }

    /// The player's evaluation, noise and search parameters for `ctx`.
    fn prepare(ctx: &MoveContext<'_>) -> (SearchParams, EvalParams, Noise) {
        let e = ctx.e;
        let params = human_params(&ctx.setup, e.vision);
        let eval = EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights)
            .for_player(ctx.pos.side_to_move());
        let noise = Noise::new(ctx.options.seed, ctx.pos.side_to_move(), params.eval_noise_cp, params.root_noise_cp);
        (params, eval, noise)
    }

    /// True when the move gets the pack's check.
    fn checks(ctx: &MoveContext<'_>) -> bool {
        ctx.setup.pack_level >= 1 && ctx.pos.legal_moves().len() > 1
    }
}

impl FamilyCore for HumanCore {
    const NAME: &'static str = NAME;

    fn clear(&mut self) {
        self.tables.clear();
        self.book.clear();
        self.run = RunState::default();
        self.roots.clear();
        self.report = None;
    }

    fn book_tables(&mut self) -> &mut Tables {
        &mut self.book
    }

    fn play(&mut self, ctx: &MoveContext<'_>, monitor: &mut dyn SearchMonitor) -> CoreOutcome {
        let (params, eval, noise) = HumanCore::prepare(ctx);
        let e: &Effective = ctx.e;
        self.tables.fit(&params);
        self.tables.age();
        let mut budget = ctx.budget;
        if HumanCore::checks(ctx) && budget.hard != u64::MAX {
            budget.hard = main_search_cap(budget.hard, ctx.setup.pack_level);
        }
        let cfg = HumanConfig::new(
            quiet_candidates(e.vision),
            ctx.setup.pack_level,
            ctx.budget.hard,
            ctx.limits.searchmoves.is_none(),
        );
        self.run = RunState::default();
        let input = SearchInput {
            position: ctx.pos,
            eval: &eval,
            params,
            noise,
            budget,
            max_depth: ctx.limits.max_depth,
            deadline: Deadline::from_limits(ctx.limits),
            report: true,
            style: true,
            searchmoves: ctx.limits.searchmoves.clone(),
        };
        let out = search_with(&input, &mut self.tables, monitor, HumanTree { cfg, run: &mut self.run });
        self.roots = out.root_moves.iter().map(|r| r.mv).collect();
        self.report = Some(MoveReport {
            selected: self.run.selected,
            candidate_sum: self.run.candidate_sum,
            roots: out.root_moves.len(),
            legal: self.run.legal,
            check: None,
        });
        out.into_core()
    }

    fn finish(
        &mut self,
        ctx: &MoveContext<'_>,
        outcome: &CoreOutcome,
        choice: &Choice,
        monitor: &mut dyn SearchMonitor,
    ) -> Finish {
        if ctx.setup.pack_level == 0 {
            return Finish::NONE;
        }
        if !HumanCore::checks(ctx) {
            if let Some(r) = self.report.as_mut() {
                r.check = Some(CheckReport { demoted: false, nodes: 0, from: None, depth: 0 });
            }
            return Finish::NONE;
        }
        let (params, eval, noise) = HumanCore::prepare(ctx);
        let roots: Vec<(Move, i32)> = if self.run.snapshot.is_empty() {
            self.roots.iter().map(|&m| (m, -INFINITY)).collect()
        } else {
            self.run.snapshot.clone()
        };
        let cap = match ctx.limits.node_limit {
            Some(_) => ctx.limits.max_depth.clamp(1, (MAX_PLY - 2) as u32) as i32,
            None => outcome.depth.max(1) as i32,
        };
        let mut cfg = HumanConfig::new(quiet_candidates(ctx.e.vision), ctx.setup.pack_level, ctx.budget.hard, false);
        cfg.wide_ply = 1;
        let input = SearchInput {
            position: ctx.pos,
            eval: &eval,
            params,
            noise,
            budget: Budget::fixed(ctx.budget.hard),
            max_depth: ctx.limits.max_depth,
            deadline: Deadline::from_limits(ctx.limits),
            report: false,
            style: false,
            searchmoves: None,
        };
        let mut scratch = RunState::default();
        let mut s = Searcher::with_tree(&input, &mut self.tables, monitor, HumanTree { cfg, run: &mut scratch });
        s.continue_count(outcome.nodes);
        let check = s.run_check(&CheckInput {
            chosen: choice.best_move,
            chosen_score: choice.score,
            roots: &roots,
            completed: outcome.depth,
            pack_level: ctx.setup.pack_level,
            cap,
        });
        let nodes = s.nodes().saturating_sub(outcome.nodes);
        let qnodes = s.qnodes();
        if let Some(r) = self.report.as_mut() {
            r.check = Some(CheckReport {
                demoted: check.first_demoted.is_some(),
                nodes,
                from: check.first_demoted,
                depth: check.depth,
            });
        }
        Finish { nodes, qnodes, stop: Some(check.stop), change: check.change }
    }

    fn family_lines(&mut self, _pos: &Position, _played: Move, book: bool) -> Vec<(String, String)> {
        if book {
            return Vec::new();
        }
        let Some(r) = self.report.take() else {
            return Vec::new();
        };
        let hsel = (r.candidate_sum * 10).checked_div(r.selected).unwrap_or(0);
        let mut lines = vec![("hsel".to_string(), format!("{hsel} hroot={}/{}", r.roots, r.legal))];
        if let Some(c) = r.check {
            let from = c.from.map_or_else(|| "-".to_string(), |m| m.to_uci());
            lines.push((
                "hcheck".to_string(),
                format!(
                    "{} hchecknodes={} hfrom={from} hcheckdepth={}",
                    if c.demoted { "demoted" } else { "ok" },
                    c.nodes,
                    c.depth
                ),
            ));
        }
        lines
    }
}

/// The human family.
pub struct Human {
    core: HumanCore,
    game: GameState,
}

impl Human {
    pub fn new() -> Human {
        Human { core: HumanCore::new(), game: GameState::new() }
    }
}

impl Default for Human {
    fn default() -> Human {
        Human::new()
    }
}

impl Family for Human {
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
