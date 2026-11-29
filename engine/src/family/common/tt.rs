//! Transposition table (shared by the families; moved here from
//! `alphabeta::tt`, which re-exports it).
//!
//! One entry per slot, always replaced (only the stored move survives when
//! the same position is stored again without one). The number of entries is
//! any positive number, not just a power of two, because the "memory"
//! ability scales it finely; the slot is `key * len >> 64`.
//!
//! The table is a plain array: nothing depends on allocation addresses or
//! iteration order, so searches are reproducible.

use crate::family::{MATE_BOUND, MAX_PLY};
use crate::types::Move;

/// What a stored score says about the true value of the position.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Bound {
    /// The true value is at most the score (the node failed low).
    Upper,
    /// The true value is at least the score (the node failed high).
    Lower,
    Exact,
}

const BOUND_NONE: u8 = 0;
const BOUND_UPPER: u8 = 1;
const BOUND_LOWER: u8 = 2;
const BOUND_EXACT: u8 = 3;

#[derive(Clone, Copy)]
struct Entry {
    key: u64,
    mv: u16,
    score: i16,
    depth: i16,
    bound: u8,
}

const EMPTY: Entry = Entry { key: 0, mv: 0, score: 0, depth: 0, bound: BOUND_NONE };

/// A table hit.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Hit {
    /// Best move found last time (`Move::NULL` when none was stored).
    pub mv: Move,
    /// Score as stored: mate scores are relative to the stored node.
    pub score: i32,
    pub depth: i32,
    pub bound: Bound,
}

pub struct TransTable {
    entries: Vec<Entry>,
}

/// Mate scores are stored relative to the node (not to the root).
#[inline]
pub fn score_to_tt(score: i32, ply: usize) -> i32 {
    if score > MATE_BOUND {
        score + ply as i32
    } else if score < -MATE_BOUND {
        score - ply as i32
    } else {
        score
    }
}

#[inline]
pub fn score_from_tt(score: i32, ply: usize) -> i32 {
    if score > MATE_BOUND {
        score - ply as i32
    } else if score < -MATE_BOUND {
        score + ply as i32
    } else {
        score
    }
}

impl TransTable {
    /// A table without entries; `resize` gives it a size.
    pub fn new() -> TransTable {
        TransTable { entries: Vec::new() }
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Sets the number of entries. Changing the size empties the table;
    /// asking for the current size keeps the contents.
    pub fn resize(&mut self, entries: usize) {
        if entries != self.entries.len() {
            self.entries = vec![EMPTY; entries];
        }
    }

    /// Forgets everything.
    pub fn clear(&mut self) {
        self.entries.fill(EMPTY);
    }

    #[inline(always)]
    fn slot(&self, key: u64) -> usize {
        ((key as u128 * self.entries.len() as u128) >> 64) as usize
    }

    #[inline]
    pub fn probe(&self, key: u64) -> Option<Hit> {
        if self.entries.is_empty() {
            return None;
        }
        let e = &self.entries[self.slot(key)];
        if e.key != key {
            return None;
        }
        let bound = match e.bound {
            BOUND_UPPER => Bound::Upper,
            BOUND_LOWER => Bound::Lower,
            BOUND_EXACT => Bound::Exact,
            _ => return None,
        };
        Some(Hit { mv: Move(e.mv), score: e.score as i32, depth: e.depth as i32, bound })
    }

    /// Stores a result. `score` must already be node-relative
    /// (`score_to_tt`).
    #[inline]
    pub fn store(&mut self, key: u64, mv: Move, score: i32, depth: i32, bound: Bound) {
        if self.entries.is_empty() {
            return;
        }
        let i = self.slot(key);
        let e = &mut self.entries[i];
        let mv = if mv.is_null() && e.key == key && e.bound != BOUND_NONE { e.mv } else { mv.0 };
        *e = Entry {
            key,
            mv,
            score: score.clamp(i16::MIN as i32, i16::MAX as i32) as i16,
            depth: depth.clamp(0, MAX_PLY as i32 * 2) as i16,
            bound: match bound {
                Bound::Upper => BOUND_UPPER,
                Bound::Lower => BOUND_LOWER,
                Bound::Exact => BOUND_EXACT,
            },
        };
    }

    /// Number of used entries (for tests and statistics).
    pub fn used(&self) -> usize {
        self.entries.iter().filter(|e| e.bound != BOUND_NONE).count()
    }
}

impl Default for TransTable {
    fn default() -> TransTable {
        TransTable::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::family::MATE_SCORE;
    use crate::rng::SplitMix64;

    #[test]
    fn entry_size() {
        assert_eq!(std::mem::size_of::<Entry>(), crate::family::common::setup::TT_ENTRY_BYTES);
    }

    #[test]
    fn store_and_probe() {
        let mut tt = TransTable::new();
        assert!(tt.probe(1).is_none());
        tt.store(1, Move(77), 5, 3, Bound::Exact); // no entries: ignored
        assert!(tt.probe(1).is_none());
        tt.resize(1000);
        assert_eq!(tt.len(), 1000);
        let mut rng = SplitMix64::new(5);
        for _ in 0..200 {
            let key = rng.next_u64();
            let mv = Move((rng.next_u64() & 0xFFFF) as u16);
            let score = rng.below(60_000) as i32 - 30_000;
            let depth = rng.below(40) as i32;
            for bound in [Bound::Upper, Bound::Lower, Bound::Exact] {
                tt.store(key, mv, score, depth, bound);
                assert_eq!(tt.probe(key), Some(Hit { mv, score, depth, bound }));
            }
            assert!(tt.probe(key ^ 1).is_none() || tt.slot(key ^ 1) != tt.slot(key));
        }
        assert!(tt.used() > 0 && tt.used() <= 200);
        // A store without a move keeps the old move of the same position.
        tt.store(99, Move(1234), 10, 2, Bound::Lower);
        tt.store(99, Move::NULL, -4, 5, Bound::Upper);
        assert_eq!(
            tt.probe(99),
            Some(Hit { mv: Move(1234), score: -4, depth: 5, bound: Bound::Upper })
        );
        tt.clear();
        assert_eq!(tt.used(), 0);
        assert!(tt.probe(99).is_none());
        // Same size: contents are kept; new size: emptied.
        tt.store(99, Move(1), 0, 1, Bound::Exact);
        tt.resize(1000);
        assert!(tt.probe(99).is_some());
        tt.resize(17);
        assert!(tt.probe(99).is_none());
        assert_eq!(tt.len(), 17);
    }

    #[test]
    fn every_slot_is_reachable_for_odd_sizes() {
        for len in [1usize, 2, 3, 17, 312, 1000] {
            let mut tt = TransTable::new();
            tt.resize(len);
            let mut rng = SplitMix64::new(len as u64);
            for _ in 0..len * 40 {
                let key = rng.next_u64();
                assert!(tt.slot(key) < len);
                tt.store(key, Move::NULL, 0, 0, Bound::Exact);
            }
            assert_eq!(tt.used(), len, "len {len}");
        }
    }

    #[test]
    fn mate_scores_are_node_relative() {
        for ply in [0usize, 1, 7, 40] {
            for score in [0, 150, -150, MATE_BOUND, -MATE_BOUND, MATE_SCORE - 9, -MATE_SCORE + 12] {
                assert_eq!(score_from_tt(score_to_tt(score, ply), ply), score);
            }
        }
        // A mate found 5 plies below a node at ply 3 is "mate in 5" there.
        assert_eq!(score_to_tt(MATE_SCORE - 8, 3), MATE_SCORE - 5);
        assert_eq!(score_from_tt(MATE_SCORE - 5, 10), MATE_SCORE - 15);
    }
}
