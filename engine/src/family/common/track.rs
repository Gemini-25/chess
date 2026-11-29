//! Game continuity: does a new position continue the one searched last?
//!
//! State that depends on the earlier moves of a game (the planner's plan,
//! a reused MCTS tree) is only valid while the positions a player is asked
//! about form one game. A new position continues the last one when both
//! start from the same position (the key with every move taken back) and
//! the moves of the last one are a proper prefix of the new moves. Taking
//! moves back, jumping to an unrelated position or forgetting
//! `ucinewgame` all break the chain. The check compares move lists only and
//! costs no nodes. Alpha-beta does not use it: its state between moves is
//! cleared only by `ucinewgame` and option changes.

use crate::position::Position;
use crate::types::Move;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct GameTrack {
    /// Key of the start position of the last recorded position (`None`:
    /// nothing recorded since the last `clear`).
    start_key: Option<u64>,
    /// Moves from the start position to the last recorded position.
    moves: Vec<Move>,
}

impl GameTrack {
    pub fn new() -> GameTrack {
        GameTrack::default()
    }

    pub fn clear(&mut self) {
        self.start_key = None;
        self.moves.clear();
    }

    /// True when `pos` continues the last recorded position (false when
    /// nothing is recorded).
    pub fn continues(&self, pos: &Position) -> bool {
        let Some(start) = self.start_key else {
            return false;
        };
        if start != pos.start_key() || pos.history_len() <= self.moves.len() {
            return false;
        }
        let history = pos.history_moves();
        history[..self.moves.len()] == self.moves[..]
    }

    /// Records `pos` as the position searched last.
    pub fn record(&mut self, pos: &Position) {
        self.start_key = Some(pos.start_key());
        self.moves = pos.history_moves();
    }

    /// `continues`, then `record`: returns whether `pos` continued the game.
    pub fn advance(&mut self, pos: &Position) -> bool {
        let continued = self.continues(pos);
        self.record(pos);
        continued
    }

    /// Number of moves of the last recorded position (0 when none).
    pub fn len(&self) -> usize {
        self.moves.len()
    }

    pub fn is_empty(&self) -> bool {
        self.start_key.is_none()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn after(moves: &str) -> Position {
        let mut pos = Position::startpos();
        for uci in moves.split_whitespace() {
            let m = pos.parse_uci_move(uci).unwrap();
            pos.make_move(m);
        }
        pos
    }

    #[test]
    fn a_game_continues_only_forward_from_the_same_start() {
        let mut t = GameTrack::new();
        assert!(t.is_empty());
        assert!(!t.advance(&after("e2e4 e7e5")), "nothing recorded yet");
        assert!(t.advance(&after("e2e4 e7e5 g1f3 b8c6")));
        assert_eq!(t.len(), 4);
        // The same position again, a move taken back, another line.
        assert!(!t.continues(&after("e2e4 e7e5 g1f3 b8c6")));
        assert!(!t.continues(&after("e2e4 e7e5 g1f3")));
        assert!(!t.continues(&after("e2e4 e7e5 b1c3 b8c6 f1c4")));
        assert!(t.continues(&after("e2e4 e7e5 g1f3 b8c6 f1b5")));
        // Another start position with the same moves is another game.
        let mut other = Position::from_fen(
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w Kkq - 0 1",
        )
        .unwrap();
        for uci in "e2e4 e7e5 g1f3 b8c6 f1b5".split(' ') {
            let m = other.parse_uci_move(uci).unwrap();
            other.make_move(m);
        }
        assert!(!t.continues(&other));
        // A position without history after a recorded game: a new game.
        assert!(!t.continues(&Position::startpos()));
        t.clear();
        assert!(t.is_empty() && !t.continues(&after("e2e4 e7e5 g1f3 b8c6 f1b5")));
    }
}
