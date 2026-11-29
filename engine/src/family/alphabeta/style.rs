//! The personality choice at the root.
//!
//! The search hands over its best move together with the candidates: the
//! other root moves whose own score is within the style window of the best
//! move (see `search::Searcher::style_pass`). Among the best move and the
//! candidates the player plays the move with the highest
//! `eval::style_affinity`; ties go to the earlier move in search order, and
//! the best move comes first. A neutral personality has affinity 0 for
//! every move and therefore always plays the best move.
//!
//! When a candidate is played, the reported score and line are those of the
//! candidate (its own search score, at most the style window below the best
//! score), so that `bestmove` always is the first move of the reported line.

use crate::eval::{style_affinity, Personality};
use crate::position::Position;
use crate::types::Move;

use super::search::{Outcome, StyleOutcome};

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
    if super::params::tuning::choice_off() {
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
pub fn choose(pos: &Position, personality: &Personality, outcome: &Outcome) -> Choice {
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
    use crate::family::alphabeta::search::{RootMove, StopReason, StyleCandidate, StyleOff};

    /// Two Knights Defence after 1.e4 e5 2.Nf3 Nc6 3.Bc4 Nf6.
    const ITALIAN: &str = "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4";

    fn mv(pos: &Position, uci: &str) -> Move {
        pos.parse_uci_move(uci).unwrap()
    }

    fn outcome(pos: &Position, best: &str, style: StyleOutcome) -> Outcome {
        let best = mv(pos, best);
        Outcome {
            best_move: best,
            score: 30,
            pv: vec![best],
            nodes: 1000,
            qnodes: 400,
            style_nodes: 150,
            depth: 5,
            stop: StopReason::Nodes,
            root_moves: Vec::<RootMove>::new(),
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
