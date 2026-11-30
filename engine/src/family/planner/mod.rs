//! The "planner" family (계획형): a plan chosen from the position, kept
//! for a few moves, and an alpha-beta search that prefers the plan
//! (docs/m3-families.md, section 8).
//!
//! At the start of every own move the player reviews its plan (`state`):
//! one of eight plans (king-side attack, queen-side advance, central break,
//! weak pawn, open file, trade into an endgame, outpost, consolidate; see
//! `eval::plan`) or none, re-chosen every four own moves and at once when
//! it no longer applies. The search (`search`) is alpha-beta with three
//! plan levers: the progress of the plan is an evaluation term (at most
//! 120 cp times the plan weight 3, fixed to the player's colour), quiet
//! moves that fit the plan are ordered right behind the killers (so the
//! vision limit keeps them), and root moves that fit it get a 50 cp bonus
//! (weight and bonus since reports/m3-decisions.md, decision 7). The bonus is part of the
//! planner's own view: the candidate pass, the personality choice, the
//! reported score and the score the mental drop looks at all include it.
//! A wrong plan is pushed in one direction until it loses.
//!
//! | ability    | lever                                                         |
//! |------------|---------------------------------------------------------------|
//! | vision     | quiet-move limit of alpha-beta (plan moves ordered first among |
//! |            | the quiet moves) and the killer slots (1 below vision 10)     |
//! | focus      | evaluation and root-score noise, and the plan-choice noise    |
//! |            | (twice the evaluation noise)                                  |
//! | mental     | the extra noise under pressure (`common::game`)               |
//! | opening    | book moves (`common::book`; the plan is still chosen)         |
//! | endgame    | `EvalParams`: endgame rules and grasp                         |
//! | positional | `EvalParams`: knowledge step                                  |
//! | memory     | transposition and history tables (`common::setup`; with the   |
//! |            | pack two tables that together stay within `Hash`)             |
//!
//! Personality: the evaluation weights (not the plan term) and the
//! personality choice among the near-equal root moves; the plan choice has
//! no personality.
//!
//! The family pack (`pack`): level 1 checks the chosen move with a search
//! without the plan (after the personality choice, with every node left)
//! on the moves where the plan entered the plan search's decision, level 2
//! also reads the opponent's plan, level 3 strengthens both.
//!
//! Info lines (after `style`): on every move of a player (book moves
//! included) `plan=<name|none> plantarget=<target> planage=<n>
//! planchange=<0|1> planfit=<0|1>`, and from pack level 1 on, on ordinary
//! moves, `plancheck=skipped|kept|overruled oppplan=<name|->` (`skipped`:
//! the check did not run on this move).
//!
//! State kept between moves (cleared by `new_game`): the plan search's
//! table (also cleared before a search whose plan, target, opponent plan or
//! colour differ from the last one), the check's table, the history
//! tables, the book tables, the shared game state, the game track and one
//! plan state per colour (cleared when a position does not continue the
//! last one).

pub mod pack;
pub mod search;
pub mod state;

use crate::eval::plan::{fits, plan_name, PlanEval, PlanId, Target, PLAN_EVAL_PERMILLE};
use crate::eval::EvalParams;
use crate::family::alphabeta::params::{PackFeatures, QuietLimit, SearchParams};
use crate::family::alphabeta::search::{search_with, SearchInput, Searcher, Tables, INFINITY};
use crate::family::common::budget::{move_allowance, Budget};
use crate::family::common::driver::{self, CoreOutcome, FamilyCore, Finish, MoveContext};
use crate::family::common::game::GameState;
use crate::family::common::noise::Noise;
use crate::family::common::setup::{history_slots, PlayerSetup, TT_ENTRY_BYTES, TT_MIN_ENTRIES};
use crate::family::common::style::{Choice, STYLE_PASS_BUDGET_DIVISOR};
use crate::family::common::track::GameTrack;
use crate::family::{Family, SearchMonitor, SearchRequest, SearchResult};
use crate::limits::Deadline;
use crate::position::Position;
use crate::profile::{Effective, Profile};
use crate::tuning::{self, Knob};
use crate::types::{Color, Move};

use pack::{
    judge, plan_search_cap, CheckRecord, CheckTree, PLAN_BAN_MOVES, PLAN_CHECK_NARROW, PLAN_OPP_PERMILLE,
    PLAN_WRONG_MARGIN_CP,
};
use search::{decided, gets_root_bonus, PlannerTree};
use state::{PlanReport, PlanState, PLAN_PERIOD};

pub const NAME: &str = "planner";

/// Table entries of each of the two tables of a pack player: at most half
/// of `Hash` each.
pub fn half_hash_entries(hash_mb: u32) -> usize {
    let bytes = hash_mb.max(1) as usize * (1 << 20) / 2;
    (bytes / TT_ENTRY_BYTES).max(TT_MIN_ENTRIES)
}

/// Search parameters of a planner player: the shared values plus the
/// vision limit and the killer slots of alpha-beta (the alpha-beta pack is
/// never used). With the family pack the table is held to half of `Hash`
/// (the check's table takes the other half).
pub fn planner_params(setup: &PlayerSetup, vision: u8, hash_mb: u32) -> SearchParams {
    let mut setup = *setup;
    if setup.pack_level >= 1 {
        setup.tt_entries = setup.tt_entries.min(half_hash_entries(hash_mb));
        setup.history_slots = history_slots(setup.tt_entries);
    }
    let mut params =
        SearchParams::from_setup(&setup, QuietLimit::for_vision(vision), if vision >= 10 { 2 } else { 1 });
    params.pack = PackFeatures::NONE;
    params
}

/// A plan with its target.
type Aim = Option<(PlanId, Target)>;

/// What the plan search's table was last searched with (it is cleared
/// when this changes).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct SearchKey {
    plan: Aim,
    opp: Aim,
    colour: Color,
}

/// The check of one move, as reported.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum CheckReport {
    /// The check did not run (the plan did not enter the plan search's
    /// decision, no plan, a single legal move).
    Skipped,
    /// The check ran and kept the chosen move.
    Kept,
    /// The check ran and played its own best move.
    Overruled,
}

impl CheckReport {
    const fn name(self) -> &'static str {
        match self {
            CheckReport::Skipped => "skipped",
            CheckReport::Kept => "kept",
            CheckReport::Overruled => "overruled",
        }
    }
}

/// What the info lines of a move report.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct MoveReport {
    plan: PlanReport,
    /// Family pack level 2 and up: the opponent's plan.
    opp: Option<PlanId>,
    pack_level: u8,
    check: Option<CheckReport>,
}

/// Counts of the last ordinary move (tests and diagnostics).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct LastSearch {
    /// Used entries of the plan search's table right before the search.
    pub tt_used_before: usize,
    /// Nodes of the plan search B and of the check A.
    pub plan_nodes: u64,
    pub check_nodes: u64,
    /// Depth A completed (0: none or no check).
    pub check_depth: u32,
    /// The move the personality chose (before the check).
    pub chosen: Move,
    /// The check A ran on this move.
    pub checked: bool,
    /// The best move and score of the plan search B.
    pub plan_best: (Move, i32),
}

/// The planner part of a move (`common::driver` does the rest).
pub struct PlannerCore {
    /// The plan search B.
    tables: Tables,
    /// The check A (family pack).
    check: Tables,
    book: Tables,
    /// One plan state per colour (a process may play both sides).
    states: [PlanState; 2],
    track: GameTrack,
    /// `Seed` of the current move (the plan-choice noise).
    seed: u64,
    last_key: Option<SearchKey>,
    /// The deadline of a wall-clock move, shared by B and A.
    deadline: Option<Deadline>,
    report: Option<MoveReport>,
    last: LastSearch,
    /// Root moves of the last plan search B with their scores (the check
    /// looks up B's score of A's best move).
    b_roots: Vec<(Move, i32)>,
    /// The check A follows the last plan search B (decided in `play`).
    check_due: bool,
}

impl PlannerCore {
    fn new() -> PlannerCore {
        PlannerCore {
            tables: Tables::new(),
            check: Tables::new(),
            book: Tables::new(),
            states: [PlanState::default(), PlanState::default()],
            track: GameTrack::new(),
            seed: 0,
            last_key: None,
            deadline: None,
            report: None,
            last: LastSearch::default(),
            b_roots: Vec::new(),
            check_due: false,
        }
    }

    /// The player's evaluation and noise for `ctx`.
    fn prepare(&self, ctx: &MoveContext<'_>, params: &SearchParams) -> (EvalParams, Noise) {
        let e = ctx.e;
        let us = ctx.pos.side_to_move();
        let eval = EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights).for_player(us);
        let noise = Noise::new(ctx.options.seed, us, params.eval_noise_cp, params.root_noise_cp);
        (eval, noise)
    }

    /// The plan (and the opponent's) of the side to move.
    fn plans(&self, pos: &Position, pack_level: u8) -> (Aim, Aim) {
        let st = &self.states[pos.side_to_move().index()];
        let own = st.current.map(|h| (h.plan, h.target));
        let opp = if pack_level >= 2 { st.opp.map(|h| (h.plan, h.target)) } else { None };
        (own, opp)
    }

    /// True when the move may get the pack's check (known before the
    /// search; with `PLAN_CHECK_NARROW` the plan search then decides).
    fn checks(&self, ctx: &MoveContext<'_>) -> bool {
        ctx.setup.pack_level >= 1
            && ctx.pos.legal_moves().len() > 1
            && self.plans(ctx.pos, ctx.setup.pack_level).0.is_some()
    }

    /// A hash of the state kept between moves besides the plan states and
    /// the game track (tests: book moves and the referee leave it alone).
    pub fn state_digest(&self) -> u64 {
        let mut h = 0xCBF2_9CE4_8422_2325u64;
        for v in [
            self.tables.tt.used() as u64,
            self.tables.tt.len() as u64,
            self.tables.history.len() as u64,
            self.check.tt.used() as u64,
            self.check.tt.len() as u64,
            self.check.history.len() as u64,
            self.last_key.map_or(0, |k| 1 + k.colour.index() as u64),
        ] {
            h = (h ^ v).wrapping_mul(0x0000_0100_0000_01B3);
        }
        h
    }
}

impl FamilyCore for PlannerCore {
    const NAME: &'static str = NAME;

    fn clear(&mut self) {
        self.tables.clear();
        self.check.clear();
        self.book.clear();
        self.states = [PlanState::default(), PlanState::default()];
        self.track.clear();
        self.last_key = None;
        self.deadline = None;
        self.report = None;
        self.last = LastSearch::default();
        self.b_roots.clear();
        self.check_due = false;
    }

    fn book_tables(&mut self) -> &mut Tables {
        &mut self.book
    }

    /// The game track, then the plan review (book moves included).
    fn before_move(&mut self, pos: &Position, e: &Effective, setup: &PlayerSetup, _book: bool) {
        if !self.track.advance(pos) {
            self.states = [PlanState::default(), PlanState::default()];
        }
        let us = pos.side_to_move();
        let level = e.pack_level.min(3);
        let noise = Noise::new(self.seed, us, setup.eval_noise_cp, setup.root_noise_cp);
        let st = &mut self.states[us.index()];
        let period = tuning::value_at(Knob::PlPeriod, level as usize, PLAN_PERIOD[level as usize] as i64) as u32;
        let plan = st.advance(pos, &noise, period, level >= 2);
        let opp = if level >= 2 { st.opp.map(|h| h.plan) } else { None };
        self.report = Some(MoveReport { plan, opp, pack_level: level, check: None });
    }

    fn play(&mut self, ctx: &MoveContext<'_>, monitor: &mut dyn SearchMonitor) -> CoreOutcome {
        let pos = ctx.pos;
        let us = pos.side_to_move();
        let level = ctx.setup.pack_level.min(3);
        let params = planner_params(&ctx.setup, ctx.e.vision, ctx.options.hash_mb);
        let (eval, noise) = self.prepare(ctx, &params);
        let (plan, opp) = self.plans(pos, level);
        let key = SearchKey { plan, opp, colour: us };
        self.tables.fit(&params);
        if self.last_key != Some(key) {
            // The table holds values of another plan term.
            self.tables.tt.clear();
        }
        self.tables.age();
        self.last_key = Some(key);
        self.last = LastSearch { tt_used_before: self.tables.tt.used(), ..LastSearch::default() };

        let checks = self.checks(ctx);
        let narrow = tuning::value(Knob::PlNarrow, PLAN_CHECK_NARROW as i64) != 0;
        let mut budget = ctx.budget;
        let mut extend_to = None;
        if checks && budget.hard != u64::MAX {
            budget.hard = plan_search_cap(budget.hard, level);
            if narrow {
                extend_to = Some(ctx.budget.hard);
            }
        }
        let plan_eval = PlanEval {
            plan,
            colour: us,
            permille: tuning::value(Knob::PlEvalPermille, PLAN_EVAL_PERMILLE as i64) as i32,
            opp: opp.map(|(p, t)| (p, t, PLAN_OPP_PERMILLE[level as usize])),
        };
        let style_cap = ctx.budget.hard / STYLE_PASS_BUDGET_DIVISOR;
        self.deadline = Deadline::from_limits(ctx.limits);
        let input = SearchInput {
            position: pos,
            eval: &eval,
            params,
            noise,
            budget,
            max_depth: ctx.limits.max_depth,
            deadline: self.deadline,
            report: true,
            style: true,
            searchmoves: ctx.limits.searchmoves.clone(),
        };
        let mut tree = PlannerTree::new(plan, plan_eval, style_cap);
        tree.extend_to = extend_to;
        let out = search_with(&input, &mut self.tables, monitor, tree);
        // The check follows when B stopped at its cap (it did not take the
        // check's share) and, narrowed, when the plan entered B's decision.
        // At the cap B decided the same way on the same best move
        // (`PlannerTree::extend_node_limit`).
        self.check_due = checks
            && out.nodes <= budget.hard
            && (!narrow || (gets_root_bonus(pos, plan, out.best_move) && !decided(out.score)));
        self.last.plan_nodes = out.nodes;
        self.last.plan_best = (out.best_move, out.score);
        self.b_roots = out.root_moves.iter().map(|r| (r.mv, r.score)).collect();
        out.into_core()
    }

    fn finish(
        &mut self,
        ctx: &MoveContext<'_>,
        outcome: &CoreOutcome,
        choice: &Choice,
        monitor: &mut dyn SearchMonitor,
    ) -> Finish {
        let level = ctx.setup.pack_level.min(3);
        if level == 0 {
            return Finish::NONE;
        }
        let due = self.check_due;
        if let Some(r) = self.report.as_mut() {
            r.check = Some(if due { CheckReport::Kept } else { CheckReport::Skipped });
        }
        if !due {
            return Finish::NONE;
        }
        let params = planner_params(&ctx.setup, ctx.e.vision, ctx.options.hash_mb);
        let (eval, noise) = self.prepare(ctx, &params);
        self.check.fit(&params);
        self.check.age();
        let input = SearchInput {
            position: ctx.pos,
            eval: &eval,
            params,
            noise,
            budget: Budget::fixed(ctx.budget.hard),
            max_depth: ctx.limits.max_depth,
            deadline: self.deadline,
            report: false,
            style: false,
            searchmoves: ctx.limits.searchmoves.clone(),
        };
        let mut record = CheckRecord::default();
        let mut s = Searcher::with_tree(&input, &mut self.check, monitor, CheckTree { record: &mut record });
        s.continue_count(outcome.nodes);
        let out = s.run(input.max_depth, input.budget, false);
        let nodes = out.nodes.saturating_sub(outcome.nodes);
        let best_in_b = record
            .best
            .as_ref()
            .and_then(|(m, _, _)| self.b_roots.iter().find(|r| r.0 == *m))
            .map(|r| r.1)
            .filter(|&v| v > -INFINITY);
        let margin =
            tuning::value_at(Knob::PlWrongMargin, level as usize, PLAN_WRONG_MARGIN_CP[level as usize] as i64) as i32;
        let change = judge(&record, choice.best_move, choice.score, best_in_b, margin);
        self.last.checked = true;
        self.last.check_nodes = nodes;
        self.last.check_depth = record.depth;
        self.last.chosen = choice.best_move;
        if change.is_some() {
            let index = (ctx.pos.history_len() / 2) as u32;
            let ban = tuning::value(Knob::PlBan, PLAN_BAN_MOVES as i64) as u32;
            self.states[ctx.pos.side_to_move().index()].ban_current(index, ban);
            if let Some(r) = self.report.as_mut() {
                r.check = Some(CheckReport::Overruled);
            }
        }
        Finish { nodes, qnodes: out.qnodes, stop: Some(out.stop), change }
    }

    fn family_lines(&mut self, pos: &Position, played: Move, book: bool) -> Vec<(String, String)> {
        let Some(r) = self.report.take() else {
            return Vec::new();
        };
        let p = r.plan;
        let fit = match p.plan {
            Some(plan) => fits(plan, p.target, pos, played),
            None => false,
        };
        let mut lines = vec![(
            "plan".to_string(),
            format!(
                "{} plantarget={} planage={} planchange={} planfit={}",
                plan_name(p.plan),
                p.target.text(),
                p.age,
                p.change as u8,
                fit as u8
            ),
        )];
        if !book && r.pack_level >= 1 {
            let check = r.check.unwrap_or(CheckReport::Skipped);
            let opp = r.opp.map_or("-", PlanId::name);
            lines.push(("plancheck".to_string(), format!("{} oppplan={opp}", check.name())));
        }
        lines
    }
}

/// The planner family.
pub struct Planner {
    core: PlannerCore,
    game: GameState,
}

impl Planner {
    pub fn new() -> Planner {
        Planner { core: PlannerCore::new(), game: GameState::new() }
    }

    /// See `PlannerCore::state_digest`.
    pub fn state_digest(&self) -> u64 {
        self.core.state_digest()
    }

    /// Counts of the last ordinary move.
    pub fn last_search(&self) -> LastSearch {
        self.core.last
    }

    /// The plan state of colour `c` (tests and diagnostics).
    pub fn plan_state(&self, c: Color) -> &PlanState {
        &self.core.states[c.index()]
    }

    /// Entries of the plan search's and the check's table.
    pub fn table_entries(&self) -> (usize, usize) {
        (self.core.tables.tt.len(), self.core.check.tt.len())
    }
}

impl Default for Planner {
    fn default() -> Planner {
        Planner::new()
    }
}

impl Family for Planner {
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
        self.core.seed = request.options.seed;
        driver::play_move(&mut self.core, &mut self.game, request, monitor)
    }
}

#[cfg(test)]
mod tests;
