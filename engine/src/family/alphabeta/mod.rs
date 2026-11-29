//! The "alphabeta" family: the league's classical alpha-beta player.
//!
//! A search is shaped by the player's profile (see `profile::Effective`
//! and `params`):
//!
//! * an ordinary move: the player's own evaluation, noise, vision, tables
//!   and budget rule;
//! * an opening-knowledge move: while the player's own move index (history
//!   length / 2) is below `params::book_moves(opening)`, the move is found
//!   by a search with referee settings and a cap of `8 x BaseBudget` nodes
//!   on empty tables. It costs nothing: the result reports `nodes 0`, and
//!   the real count goes out as `info string book=1 realnodes=<n>`;
//! * the referee (`"referee": true`): every ability at 20, no personality,
//!   no noise, a draw worth 0, and all tables cleared before every search,
//!   so the answer is a pure function of the position with its history, the
//!   node limit and the pack level. The node limit also sizes the tables
//!   (`params::referee_table_entries`); `Hash` is their upper bound and only
//!   matters when it is smaller than `node limit / 2` entries.
//!
//! Ordinary and opening-knowledge moves end with the personality choice
//! (`style`): among the root moves whose own score is within the style
//! window of the best move, the player plays the one that fits its
//! personality best. The referee never does.
//!
//! Talent (`profile::Effective`): an awakened talent plays with every
//! ability at 20 except for its flaw, with a wider style window, and, from
//! `talent.pack_level` 1 on, with the family pack (`search::pack`).
//!
//! State kept between the moves of one game (cleared by `new_game`): the
//! transposition and history tables, the base budget of the game (the
//! mover's remaining budget at the first clocked `go` after `ucinewgame`)
//! and the score of the previous search. The last two decide whether the
//! player is "under pressure" (mental drop): its previous own score was at
//! or below the tilt threshold, or its remaining budget is below 20 % of
//! the base budget of the game.

pub mod noise;
pub mod ordering;
pub mod params;
pub mod search;
pub mod style;
pub mod time;
pub mod tt;

use crate::eval::EvalParams;
use crate::family::{Family, Score, SearchMonitor, SearchRequest, SearchResult};
use crate::limits::{ClockUnit, Deadline};
use crate::profile::Profile;

use noise::Noise;
use params::{book_moves, SearchParams, BOOK_BUDGET_FACTOR, BUDGET_PRESSURE_DIVISOR};
use search::{Outcome, SearchInput, Tables};
use time::Budget;

pub const NAME: &str = "alphabeta";

pub struct AlphaBeta {
    tables: Tables,
    /// Base budget of the current game: the mover's remaining nodes at the
    /// first clocked `go` since `new_game`.
    game_base: Option<i64>,
    /// Own score (internal units) of the previous search of this game.
    last_score: Option<i32>,
}

impl AlphaBeta {
    pub fn new() -> AlphaBeta {
        AlphaBeta { tables: Tables::new(), game_base: None, last_score: None }
    }

    /// Base budget of the current game as inferred from the first clocked
    /// `go` (for tests and diagnostics).
    pub fn game_base(&self) -> Option<i64> {
        self.game_base
    }
}

impl Default for AlphaBeta {
    fn default() -> AlphaBeta {
        AlphaBeta::new()
    }
}

impl Family for AlphaBeta {
    fn name(&self) -> &'static str {
        NAME
    }

    fn new_game(&mut self) {
        self.tables.clear();
        self.game_base = None;
        self.last_score = None;
    }

    fn node_allowance(&self, profile: &Profile, remaining: i64, increment: i64) -> u64 {
        time::move_allowance(remaining, increment, profile.effective().personality.budget_habit)
    }

    fn search(
        &mut self,
        request: &SearchRequest<'_>,
        monitor: &mut dyn SearchMonitor,
    ) -> SearchResult {
        let limits = request.limits;
        let options = request.options;
        let pos = request.position;
        let e = request.profile.effective();

        let clock_remaining = match limits.clock {
            Some(c) if c.unit == ClockUnit::Nodes => Some(c.remaining),
            _ => None,
        };
        if self.game_base.is_none() && !e.referee {
            self.game_base = clock_remaining;
        }

        let legal = pos.legal_moves();
        let mut extras = vec![("family".to_string(), NAME.to_string())];
        if legal.is_empty() {
            let score = if pos.in_check() {
                Score::Mate(0)
            } else {
                Score::Cp(SearchParams::for_player(&e, options, false).draw_score)
            };
            return SearchResult { best_move: None, score, pv: Vec::new(), nodes: 0, depth: 0, extras };
        }

        let own_move_index = pos.history_len() / 2;
        let book = !e.referee
            && own_move_index < book_moves(e.opening)
            && limits.node_limit != Some(0);

        let outcome: Outcome;
        if e.referee || book {
            // Referee settings on empty tables. The node cap of the search
            // sizes the tables, so nothing but the position, the cap and
            // the pack level decides the answer.
            let budget = if book {
                Budget::fixed(BOOK_BUDGET_FACTOR.saturating_mul(options.base_budget))
            } else {
                match limits.node_limit {
                    Some(n) => Budget::fixed(n),
                    None => Budget::UNLIMITED,
                }
            };
            let node_cap = (budget.hard != u64::MAX).then_some(budget.hard);
            let params = SearchParams::for_referee(&e, options, node_cap);
            let eval = EvalParams::full();
            self.tables.fit(&params);
            self.tables.clear();
            let input = SearchInput {
                position: pos,
                eval: &eval,
                params,
                noise: Noise::SILENT,
                budget,
                max_depth: limits.max_depth,
                deadline: Deadline::from_limits(limits),
                report: !book,
                // A book move is still the player's move: the personality
                // chooses among the near-equal moves of the free search.
                style: book,
            };
            outcome = search::search(&input, &mut self.tables, monitor);
            if book {
                // Nothing of the free search may leak into the player's own
                // searches.
                self.tables.clear();
            }
        } else {
            let score_pressure = self.last_score.is_some_and(|s| s <= e.tilt_threshold_cp);
            let budget_pressure = match (self.game_base, clock_remaining) {
                (Some(base), Some(rem)) => rem.saturating_mul(BUDGET_PRESSURE_DIVISOR) < base,
                _ => false,
            };
            let under_pressure = e.mental < 20 && (score_pressure || budget_pressure);
            let params = SearchParams::for_player(&e, options, under_pressure);
            // The whole tree is judged by this player: its aggression
            // weighs its own king terms and the opponent's differently.
            let eval = EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights)
                .for_player(pos.side_to_move());
            let noise = Noise::new(
                options.seed,
                pos.side_to_move(),
                params.eval_noise_cp,
                params.root_noise_cp,
            );
            self.tables.fit(&params);
            self.tables.age();
            let input = SearchInput {
                position: pos,
                eval: &eval,
                params,
                noise,
                budget: Budget::plan(limits, legal.len() == 1),
                max_depth: limits.max_depth,
                deadline: Deadline::from_limits(limits),
                report: true,
                style: true,
            };
            outcome = search::search(&input, &mut self.tables, monitor);
            if under_pressure {
                let why = match (score_pressure, budget_pressure) {
                    (true, true) => "score+budget",
                    (true, false) => "score",
                    _ => "budget",
                };
                extras.push(("tilt".to_string(), why.to_string()));
            }
        }
        // The personality chooses among the near-equal root moves (never
        // for the referee, whose searches run without candidates).
        let choice = style::choose(pos, &e.personality, &outcome);
        if !e.referee {
            self.last_score = Some(choice.score);
        }

        extras.push(("stop".to_string(), outcome.stop.name().to_string()));
        if let Some(note) = &choice.note {
            extras.push(("style".to_string(), note.clone()));
        }
        let nodes = if book {
            // One line, directly before the final info line:
            // `info string book=1 realnodes=<n>`.
            extras.push(("book".to_string(), format!("1 realnodes={}", outcome.nodes)));
            0
        } else {
            extras.push(("qnodes".to_string(), outcome.qnodes.to_string()));
            if outcome.style != search::StyleOutcome::Disabled {
                extras.push(("stylenodes".to_string(), outcome.style_nodes.to_string()));
            }
            outcome.nodes
        };
        SearchResult {
            best_move: Some(choice.best_move),
            score: Score::from_internal(choice.score),
            pv: choice.pv,
            nodes,
            depth: outcome.depth,
            extras,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::family::{EngineOptions, SilentMonitor};
    use crate::limits::{ClockInfo, Limits};
    use crate::position::Position;

    /// A position 16 plies into a game (beyond every opening book).
    fn middlegame() -> Position {
        let mut pos = Position::startpos();
        for uci in "e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7"
            .split(' ')
        {
            let m = pos.parse_uci_move(uci).unwrap();
            pos.make_move(m);
        }
        pos
    }

    fn run(ab: &mut AlphaBeta, profile: &Profile, pos: &Position, limits: &Limits) -> SearchResult {
        let options = EngineOptions { base_budget: 200, ..EngineOptions::default() };
        let request = SearchRequest { position: pos, limits, profile, options: &options };
        ab.search(&request, &mut SilentMonitor)
    }

    fn tilt(result: &SearchResult) -> Option<&str> {
        result.extras.iter().find(|(k, _)| k == "tilt").map(|(_, v)| v.as_str())
    }

    fn profile(members: &str) -> Profile {
        Profile::from_json(&format!("{{\"family\": \"alphabeta\", {members}}}")).unwrap()
    }

    #[test]
    fn score_pressure_starts_exactly_at_the_threshold() {
        let pos = middlegame();
        let limits = Limits::nodes(300);
        let ordinary = profile(r#""abilities": {"mental": 5}"#);
        for (last, expect) in [(-149, None), (-150, Some("score")), (-900, Some("score")), (0, None)] {
            let mut ab = AlphaBeta::new();
            ab.last_score = Some(last);
            assert_eq!(tilt(&run(&mut ab, &ordinary, &pos, &limits)), expect, "last score {last}");
        }
        // A mate against the player counts as a bad score.
        let mut ab = AlphaBeta::new();
        ab.last_score = Some(-crate::family::MATE_SCORE + 6);
        assert_eq!(tilt(&run(&mut ab, &ordinary, &pos, &limits)), Some("score"));
        // No earlier score, no pressure; mental 20 is never under pressure.
        let mut ab = AlphaBeta::new();
        assert_eq!(tilt(&run(&mut ab, &ordinary, &pos, &limits)), None);
        let strong = profile(r#""abilities": {"mental": 20}"#);
        let mut ab = AlphaBeta::new();
        ab.last_score = Some(-500);
        assert_eq!(tilt(&run(&mut ab, &strong, &pos, &limits)), None);
    }

    #[test]
    fn glass_mental_breaks_at_minus_thirty() {
        let pos = middlegame();
        let limits = Limits::nodes(300);
        let glass = profile(r#""talent": {"stage": 1, "flaw": "glass_mental"}"#);
        let sound = profile(r#""talent": {"stage": 1}"#);
        let dormant = profile(r#""talent": {"stage": 0, "flaw": "glass_mental"}"#);
        for (last, expect) in [(-29, None), (-30, Some("score")), (-200, Some("score"))] {
            let mut ab = AlphaBeta::new();
            ab.last_score = Some(last);
            let result = run(&mut ab, &glass, &pos, &limits);
            assert_eq!(tilt(&result), expect, "last score {last}");
            assert_eq!(result.nodes, 300);
        }
        // Without the flaw an awakened talent has mental 20; a dormant
        // talent is an ordinary player with the ordinary threshold.
        for p in [&sound, &dormant] {
            let mut ab = AlphaBeta::new();
            ab.last_score = Some(-100);
            assert_eq!(tilt(&run(&mut ab, p, &pos, &limits)), None);
        }
        let mut ab = AlphaBeta::new();
        ab.last_score = Some(-150);
        assert_eq!(tilt(&run(&mut ab, &dormant, &pos, &limits)), Some("score"));
    }

    #[test]
    fn budget_pressure_is_below_a_fifth_of_the_first_clock() {
        let pos = middlegame();
        let p = profile(r#""abilities": {"mental": 5}"#);
        let clocked = |remaining: i64| Limits {
            clock: Some(ClockInfo {
                unit: ClockUnit::Nodes,
                remaining,
                increment: 0,
                movestogo: None,
            }),
            ..Limits::nodes(200)
        };
        let mut ab = AlphaBeta::new();
        assert_eq!(ab.game_base(), None);
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &clocked(50_000))), None);
        assert_eq!(ab.game_base(), Some(50_000));
        // The base is the first clock of the game, not the largest.
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &clocked(70_000))), None);
        assert_eq!(ab.game_base(), Some(50_000));
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &clocked(10_000))), None);
        ab.last_score = None;
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &clocked(9_999))), Some("budget"));
        ab.last_score = Some(-400);
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &clocked(9_999))), Some("score+budget"));
        // A search without a clock neither sets nor uses the base.
        ab.new_game();
        assert_eq!(ab.game_base(), None);
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &Limits::nodes(200))), None);
        assert_eq!(ab.game_base(), None);
        // The referee never keeps game state.
        let referee = profile(r#""referee": true"#);
        let before = ab.last_score;
        run(&mut ab, &referee, &pos, &clocked(123));
        assert_eq!(ab.game_base(), None);
        assert_eq!(ab.last_score, before);
    }

    #[test]
    fn allowance_uses_the_effective_budget_habit() {
        let ab = AlphaBeta::new();
        let saver = profile(r#""personality": {"budget_habit": 200}"#);
        let spender = profile(r#""personality": {"budget_habit": -200}"#);
        let binge = profile(r#""personality": {"budget_habit": 200}, "talent": {"stage": 2, "flaw": "budget_binge"}"#);
        let referee = profile(r#""referee": true, "personality": {"budget_habit": 200}"#);
        assert_eq!(ab.node_allowance(&saver, 900_000, 100), 20_100);
        assert_eq!(ab.node_allowance(&spender, 900_000, 100), 60_100);
        assert_eq!(ab.node_allowance(&binge, 900_000, 100), 60_100);
        assert_eq!(ab.node_allowance(&referee, 900_000, 100), 30_100);
    }

    #[test]
    fn no_legal_move() {
        let mut ab = AlphaBeta::new();
        let p = profile(r#""personality": {"contempt": 200}"#);
        let mated = Position::from_fen("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1").unwrap();
        let r = run(&mut ab, &p, &mated, &Limits::nodes(100));
        assert_eq!((r.best_move, r.score, r.nodes), (None, Score::Mate(0), 0));
        let stale = Position::from_fen("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1").unwrap();
        let r = run(&mut ab, &p, &stale, &Limits::nodes(100));
        assert_eq!((r.best_move, r.score, r.nodes), (None, Score::Cp(-30), 0));
    }
}
