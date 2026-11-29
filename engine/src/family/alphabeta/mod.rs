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
//! The order of one move, book moves, the referee search, the personality
//! choice and the game state are shared with the other families
//! (`common::driver`, `common::book`, `common::style`, `common::game`);
//! this module supplies the alpha-beta search of an ordinary move.
//!
//! State kept between the moves of one game (cleared by `new_game`): the
//! transposition and history tables, the base budget of the game (the
//! mover's remaining budget at the first clocked `go` after `ucinewgame`)
//! and the score of the previous search. The last two decide whether the
//! player is "under pressure" (mental drop): its previous own score was at
//! or below the tilt threshold, or its remaining budget is below 20 % of
//! the base budget of the game.

pub mod ordering;
pub mod params;
pub mod search;

// Moved to `common` (shared by every family); re-exported under the
// Milestone 2 paths.
pub use crate::family::common::budget as time;
pub use crate::family::common::noise;
pub use crate::family::common::style;
pub use crate::family::common::tt;

use crate::eval::EvalParams;
use crate::family::common::driver::{self, CoreOutcome, FamilyCore, MoveContext};
use crate::family::common::game::GameState;
use crate::family::{Family, SearchMonitor, SearchRequest, SearchResult};
use crate::limits::Deadline;
use crate::profile::Profile;

use noise::Noise;
use params::SearchParams;
use search::{SearchInput, Tables};

pub const NAME: &str = "alphabeta";

/// The alpha-beta part of a move (`common::driver` does the rest).
pub struct AlphaBetaCore {
    tables: Tables,
}

impl FamilyCore for AlphaBetaCore {
    const NAME: &'static str = NAME;

    fn clear(&mut self) {
        self.tables.clear();
    }

    /// Book moves and referee searches use the player's own tables (sized
    /// and cleared for them, cleared again after a book move).
    fn book_tables(&mut self) -> &mut Tables {
        &mut self.tables
    }

    fn play(&mut self, ctx: &MoveContext<'_>, monitor: &mut dyn SearchMonitor) -> CoreOutcome {
        let e = ctx.e;
        let pos = ctx.pos;
        let params = SearchParams::from_setup(
            &ctx.setup,
            params::QuietLimit::for_vision(e.vision),
            if e.vision >= 10 { 2 } else { 1 },
        );
        // The whole tree is judged by this player: its aggression weighs
        // its own king terms and the opponent's differently.
        let eval = EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights)
            .for_player(pos.side_to_move());
        let noise = Noise::new(
            ctx.options.seed,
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
            budget: ctx.budget,
            max_depth: ctx.limits.max_depth,
            deadline: Deadline::from_limits(ctx.limits),
            report: true,
            style: true,
            searchmoves: ctx.limits.searchmoves.clone(),
        };
        search::search(&input, &mut self.tables, monitor).into_core()
    }
}

pub struct AlphaBeta {
    core: AlphaBetaCore,
    game: GameState,
}

impl AlphaBeta {
    pub fn new() -> AlphaBeta {
        AlphaBeta { core: AlphaBetaCore { tables: Tables::new() }, game: GameState::new() }
    }

    /// Base budget of the current game as inferred from the first clocked
    /// `go` (for tests and diagnostics).
    pub fn game_base(&self) -> Option<i64> {
        self.game.game_base()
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
        driver::new_game(&mut self.core, &mut self.game);
    }

    fn node_allowance(&self, profile: &Profile, remaining: i64, increment: i64) -> u64 {
        time::move_allowance(remaining, increment, profile.effective().personality.budget_habit)
    }

    fn search(
        &mut self,
        request: &SearchRequest<'_>,
        monitor: &mut dyn SearchMonitor,
    ) -> SearchResult {
        driver::play_move(&mut self.core, &mut self.game, request, monitor)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::family::{EngineOptions, Score, SilentMonitor};
    use crate::limits::{ClockInfo, ClockUnit, Limits};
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
            ab.game.set_last_score(Some(last));
            assert_eq!(tilt(&run(&mut ab, &ordinary, &pos, &limits)), expect, "last score {last}");
        }
        // A mate against the player counts as a bad score.
        let mut ab = AlphaBeta::new();
        ab.game.set_last_score(Some(-crate::family::MATE_SCORE + 6));
        assert_eq!(tilt(&run(&mut ab, &ordinary, &pos, &limits)), Some("score"));
        // No earlier score, no pressure; mental 20 is never under pressure.
        let mut ab = AlphaBeta::new();
        assert_eq!(tilt(&run(&mut ab, &ordinary, &pos, &limits)), None);
        let strong = profile(r#""abilities": {"mental": 20}"#);
        let mut ab = AlphaBeta::new();
        ab.game.set_last_score(Some(-500));
        assert_eq!(tilt(&run(&mut ab, &strong, &pos, &limits)), None);
    }

    #[test]
    fn glass_mental_breaks_at_minus_sixty() {
        let pos = middlegame();
        let limits = Limits::nodes(300);
        let glass = profile(r#""talent": {"stage": 1, "flaw": "glass_mental"}"#);
        let sound = profile(r#""talent": {"stage": 1}"#);
        let dormant = profile(r#""talent": {"stage": 0, "flaw": "glass_mental"}"#);
        for (last, expect) in [(-59, None), (-60, Some("score")), (-200, Some("score"))] {
            let mut ab = AlphaBeta::new();
            ab.game.set_last_score(Some(last));
            let result = run(&mut ab, &glass, &pos, &limits);
            assert_eq!(tilt(&result), expect, "last score {last}");
            assert_eq!(result.nodes, 300);
        }
        // Without the flaw an awakened talent has mental 20; a dormant
        // talent is an ordinary player with the ordinary threshold.
        for p in [&sound, &dormant] {
            let mut ab = AlphaBeta::new();
            ab.game.set_last_score(Some(-100));
            assert_eq!(tilt(&run(&mut ab, p, &pos, &limits)), None);
        }
        let mut ab = AlphaBeta::new();
        ab.game.set_last_score(Some(-150));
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
        ab.game.set_last_score(None);
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &clocked(9_999))), Some("budget"));
        ab.game.set_last_score(Some(-400));
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &clocked(9_999))), Some("score+budget"));
        // A search without a clock neither sets nor uses the base.
        ab.new_game();
        assert_eq!(ab.game_base(), None);
        assert_eq!(tilt(&run(&mut ab, &p, &pos, &Limits::nodes(200))), None);
        assert_eq!(ab.game_base(), None);
        // The referee never keeps game state.
        let referee = profile(r#""referee": true"#);
        let before = ab.game.last_score();
        run(&mut ab, &referee, &pos, &clocked(123));
        assert_eq!(ab.game_base(), None);
        assert_eq!(ab.game.last_score(), before);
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

    /// Every kind of move writes its lines in the shared vocabulary
    /// (`common::report`): ordinary moves (with tilt and a personality
    /// pick), book moves and referee searches of every pack level, which
    /// carry no pack line.
    #[test]
    fn info_strings_follow_the_shared_vocabulary() {
        use crate::family::common::report;
        let pos = middlegame();
        let mut kinds = std::collections::BTreeSet::new();
        let players = [
            r#""abilities": {"mental": 3}, "personality": {"aggression": 200, "trade": -150}"#,
            r#""abilities": {"opening": 1}, "personality": {"aggression": -200, "materialism": 200}, "talent": {"style_window_cp": 50}"#,
            r#""abilities": {"opening": 1}, "personality": {"aggression": 200, "structure": -200}, "talent": {"style_window_cp": 50}"#,
            r#""talent": {"stage": 3, "pack_level": 3, "style_window_cp": 50}, "personality": {"structure": 200}"#,
            r#""referee": true, "talent": {"pack_level": 3}"#,
            r#""referee": true"#,
        ];
        for members in players {
            let p = profile(members);
            let italian = Position::from_fen(
                "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 14",
            )
            .unwrap();
            for (start, limits) in [
                (Position::startpos(), Limits::nodes(3000)),
                (pos.clone(), Limits::nodes(3000)),
                (pos.clone(), Limits::nodes(0)),
                (pos.clone(), Limits::depth(3)),
                (italian.clone(), Limits::nodes(8000)),
                (italian, Limits::nodes(20_000)),
            ] {
                let mut ab = AlphaBeta::new();
                ab.game.set_last_score(Some(-400));
                let r = run(&mut ab, &p, &start, &limits);
                assert_eq!(report::check(&r.extras), Ok(()), "{members}: {:?}", r.extras);
                for (k, v) in &r.extras {
                    kinds.insert(if k == "style" { format!("style={}", v.split(' ').next().unwrap()) } else { k.clone() });
                }
            }
        }
        for k in ["family", "tilt", "stop", "style=pick", "style=best", "book", "qnodes", "stylenodes"] {
            assert!(kinds.contains(k), "no {k} line in {kinds:?}");
        }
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
