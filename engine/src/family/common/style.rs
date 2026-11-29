//! The personality choice at the root (the spec's second layer), shared by
//! every family.
//!
//! A search hands over its best move together with the candidates: the
//! other root moves whose own score is within the style window of the best
//! move (alpha-beta finds them with `Searcher::style_pass`). Among the best
//! move and the candidates the player plays the move with the highest
//! `eval::style_affinity`; ties go to the earlier move in search order, and
//! the best move comes first. A neutral personality has affinity 0 for
//! every move and therefore always plays the best move.
//!
//! When a candidate is played, the reported score and line are those of the
//! candidate (its own search score, at most the style window below the best
//! score), so that `bestmove` always is the first move of the reported line.
//!
//! The choice is off (`StyleOff`) when the player's own score is beyond
//! `STYLE_MAX_ABS_SCORE_CP`, when a mate is in sight, when there is only one
//! legal move and when no move could be compared with the best one.

use crate::eval::{style_affinity, Personality};
use crate::family::MATE_BOUND;
use crate::position::Position;
use crate::types::Move;

use super::driver::CoreOutcome;

/// The personality choice is switched off when the player's own score is
/// beyond this many centipawns (either way); mate scores are beyond it.
pub const STYLE_MAX_ABS_SCORE_CP: i32 = 200;
/// The candidate pass runs only while the search has used at most
/// `allowance / STYLE_PASS_BUDGET_DIVISOR` nodes of the move.
pub const STYLE_PASS_BUDGET_DIVISOR: u64 = 4;

/// A root move whose own score is within the style window of the best move.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StyleCandidate {
    pub mv: Move,
    /// The player's own score of the move: the result of the candidate
    /// search, lowered to what deeper iterations found. At least
    /// `best - window` and never above the best score.
    pub score: i32,
    /// The line the candidate search found, starting with `mv`.
    pub pv: Vec<Move>,
}

/// Why the personality choice did not take place.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StyleOff {
    /// Exactly one legal move.
    Forced,
    /// No candidate pass could run within its share of the budget, so no
    /// move was compared with the best.
    Depth,
    /// The player's own score is beyond `STYLE_MAX_ABS_SCORE_CP`.
    Score,
    /// A mate is in sight (for either side).
    Mate,
}

impl StyleOff {
    pub const fn name(self) -> &'static str {
        match self {
            StyleOff::Forced => "forced",
            StyleOff::Depth => "depth",
            StyleOff::Score => "score",
            StyleOff::Mate => "mate",
        }
    }
}

/// What the search knows about the alternatives to its best move.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StyleOutcome {
    /// The search ran without the candidate pass (the referee).
    Disabled,
    Off(StyleOff),
    /// The candidates that are still within the window of the final best
    /// score, in search order. The best move itself is not in the list.
    On {
        /// Iteration of the candidate pass (the depth the candidates were
        /// compared with the best move at).
        depth: u32,
        /// Final score of the best move.
        best_score: i32,
        /// Style window in centipawns.
        window: i32,
        candidates: Vec<StyleCandidate>,
    },
}

/// Result of the latest candidate pass.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StylePass {
    pub depth: u32,
    /// Best move of that iteration with its score and line.
    pub best: StyleCandidate,
    pub candidates: Vec<StyleCandidate>,
}

/// What the personality may choose from, given the final best move and
/// its score: the candidates of the latest pass (and the best move of
/// that pass, when a deeper iteration replaced it) that are still within
/// the window of the final score. A move is struck out when its own
/// score from the pass is below `score - window`, or when a deeper
/// iteration searched it and found it below `score - window`.
///
/// `enabled`: the search ran the candidate pass at all; `root_count`: the
/// number of root moves; `root_of(mv)`: the depth and score of the latest
/// search of root move `mv` (`None` when it is not a root move).
pub fn strike_out(
    enabled: bool,
    root_count: usize,
    pass: Option<StylePass>,
    window_cp: i32,
    best_move: Move,
    score: i32,
    root_of: impl Fn(Move) -> Option<(u32, i32)>,
) -> StyleOutcome {
    if !enabled {
        return StyleOutcome::Disabled;
    }
    if root_count < 2 {
        return StyleOutcome::Off(StyleOff::Forced);
    }
    if score.abs() >= MATE_BOUND {
        return StyleOutcome::Off(StyleOff::Mate);
    }
    if score.abs() > STYLE_MAX_ABS_SCORE_CP {
        return StyleOutcome::Off(StyleOff::Score);
    }
    let Some(pass) = pass else {
        return StyleOutcome::Off(StyleOff::Depth);
    };
    let window = window_cp.max(0);
    let floor = score - window;
    let mut candidates = Vec::new();
    for mut c in std::iter::once(pass.best).chain(pass.candidates) {
        if c.mv == best_move || c.score < floor {
            continue;
        }
        let Some((root_depth, root_score)) = root_of(c.mv) else {
            continue;
        };
        if root_depth > pass.depth {
            if root_score < floor {
                continue;
            }
            c.score = c.score.min(root_score);
        }
        c.score = c.score.min(score);
        candidates.push(c);
    }
    StyleOutcome::On { depth: pass.depth, best_score: score, window, candidates }
}

/// The move a search ends with after the personality had its say.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Choice {
    pub best_move: Move,
    /// Internal score of `best_move`.
    pub score: i32,
    pub pv: Vec<Move>,
    /// Value of the `style` info string (`None` for a search without the
    /// candidate pass).
    pub note: Option<String>,
    /// True when a candidate was played instead of the best move.
    pub picked: bool,
}

/// Index of the candidate the personality prefers to `best`, if any:
/// the highest affinity wins, and only a strictly higher affinity displaces
/// an earlier move.
pub fn preferred(
    pos: &Position,
    personality: &Personality,
    best: Move,
    candidates: &[Move],
) -> Option<usize> {
    #[cfg(feature = "tuning")]
    if crate::family::alphabeta::params::tuning::choice_off() {
        return None;
    }
    let mut top = style_affinity(pos, best, personality);
    let mut pick = None;
    for (i, &m) in candidates.iter().enumerate() {
        let a = style_affinity(pos, m, personality);
        if a > top {
            top = a;
            pick = Some(i);
        }
    }
    pick
}

/// Applies the personality to the outcome of a search of `pos`.
pub fn choose(pos: &Position, personality: &Personality, outcome: &CoreOutcome) -> Choice {
    let keep = |note: Option<String>| Choice {
        best_move: outcome.best_move,
        score: outcome.score,
        pv: outcome.pv.clone(),
        note,
        picked: false,
    };
    match &outcome.style {
        StyleOutcome::Disabled => keep(None),
        StyleOutcome::Off(why) => keep(Some(format!("off reason={}", why.name()))),
        StyleOutcome::On { depth, best_score, window, candidates } => {
            let moves: Vec<Move> = candidates.iter().map(|c| c.mv).collect();
            match preferred(pos, personality, outcome.best_move, &moves) {
                None => keep(Some(format!(
                    "best window={window} candidates={} depth={depth}",
                    candidates.len()
                ))),
                Some(i) => {
                    let c = &candidates[i];
                    Choice {
                        best_move: c.mv,
                        score: c.score,
                        pv: c.pv.clone(),
                        note: Some(format!(
                            "pick window={window} candidates={} depth={depth} best={} bestcp={best_score}",
                            candidates.len(),
                            outcome.best_move.to_uci()
                        )),
                        picked: true,
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::family::common::driver::StopReason;

    /// Two Knights Defence after 1.e4 e5 2.Nf3 Nc6 3.Bc4 Nf6.
    const ITALIAN: &str = "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4";

    fn mv(pos: &Position, uci: &str) -> Move {
        pos.parse_uci_move(uci).unwrap()
    }

    fn outcome(pos: &Position, best: &str, style: StyleOutcome) -> CoreOutcome {
        let best = mv(pos, best);
        CoreOutcome {
            best_move: best,
            score: 30,
            pv: vec![best],
            nodes: 1000,
            qnodes: 400,
            style_nodes: 150,
            depth: 5,
            stop: StopReason::Nodes,
            style,
        }
    }

    fn on(pos: &Position, candidates: &[(&str, i32)]) -> StyleOutcome {
        StyleOutcome::On {
            depth: 5,
            best_score: 30,
            window: 20,
            candidates: candidates
                .iter()
                .map(|&(uci, score)| {
                    let m = mv(pos, uci);
                    StyleCandidate { mv: m, score, pv: vec![m] }
                })
                .collect(),
        }
    }

    #[test]
    fn a_neutral_personality_plays_the_best_move() {
        let pos = Position::from_fen(ITALIAN).unwrap();
        let out = outcome(&pos, "d2d3", on(&pos, &[("f3g5", 25), ("c4f7", 12)]));
        let c = choose(&pos, &Personality::NEUTRAL, &out);
        assert_eq!((c.best_move, c.score, c.picked), (out.best_move, 30, false));
        assert_eq!(c.note.as_deref(), Some("best window=20 candidates=2 depth=5"));
        // Contempt and budget habit are not part of the choice.
        let other = Personality { contempt: 200, budget_habit: -200, ..Personality::NEUTRAL };
        assert_eq!(choose(&pos, &other, &out), c);
    }

    #[test]
    fn the_highest_affinity_wins_and_ties_keep_the_search_order() {
        let pos = Position::from_fen(ITALIAN).unwrap();
        let attacker = Personality { aggression: 200, ..Personality::NEUTRAL };
        // Ng5 attacks f7; Bxf7+ is a check and a sacrifice: the attacker
        // likes the sacrifice most.
        let out = outcome(&pos, "d2d3", on(&pos, &[("f3g5", 25), ("c4f7", 12)]));
        let c = choose(&pos, &attacker, &out);
        assert_eq!(c.best_move, mv(&pos, "c4f7"));
        assert_eq!((c.score, c.picked), (12, true));
        assert_eq!(c.pv, vec![mv(&pos, "c4f7")]);
        assert_eq!(
            c.note.as_deref(),
            Some("pick window=20 candidates=2 depth=5 best=d2d3 bestcp=30")
        );
        // Without the sacrifice among the candidates it is Ng5.
        let out = outcome(&pos, "d2d3", on(&pos, &[("f3g5", 25), ("b1c3", 28)]));
        assert_eq!(choose(&pos, &attacker, &out).best_move, mv(&pos, "f3g5"));
        // Equal affinity: the earlier move stays, and the best move is the
        // earliest of all.
        let out = outcome(&pos, "d2d3", on(&pos, &[("b1c3", 28), ("a2a3", 27)]));
        let c = choose(&pos, &attacker, &out);
        assert_eq!((c.best_move, c.picked), (mv(&pos, "d2d3"), false));
        let out = outcome(&pos, "f3g5", on(&pos, &[("d2d3", 28)]));
        assert!(!choose(&pos, &attacker, &out).picked);
        // A timid player avoids the attacking best move for a quiet one,
        // and among equally quiet candidates takes the first.
        let timid = Personality { aggression: -200, ..Personality::NEUTRAL };
        let out = outcome(&pos, "f3g5", on(&pos, &[("d2d3", 28), ("b1c3", 27)]));
        assert_eq!(choose(&pos, &timid, &out).best_move, mv(&pos, "d2d3"));
    }

    #[test]
    fn nothing_is_chosen_when_the_choice_is_off() {
        let pos = Position::from_fen(ITALIAN).unwrap();
        let attacker = Personality { aggression: 200, ..Personality::NEUTRAL };
        let out = outcome(&pos, "d2d3", StyleOutcome::Disabled);
        let c = choose(&pos, &attacker, &out);
        assert_eq!((c.best_move, c.note.clone(), c.picked), (out.best_move, None, false));
        for (why, text) in [
            (StyleOff::Forced, "off reason=forced"),
            (StyleOff::Depth, "off reason=depth"),
            (StyleOff::Score, "off reason=score"),
            (StyleOff::Mate, "off reason=mate"),
        ] {
            let out = outcome(&pos, "d2d3", StyleOutcome::Off(why));
            let c = choose(&pos, &attacker, &out);
            assert_eq!((c.best_move, c.score, c.picked), (out.best_move, 30, false));
            assert_eq!(c.note.as_deref(), Some(text));
        }
        // No candidates: the best move, whatever the personality.
        let out = outcome(&pos, "d2d3", on(&pos, &[]));
        let c = choose(&pos, &attacker, &out);
        assert_eq!(c.note.as_deref(), Some("best window=20 candidates=0 depth=5"));
        assert!(!c.picked);
    }
}
