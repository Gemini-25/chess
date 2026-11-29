//! Leaves: the end of the game by the rules, and the leaf cache
//! (docs/m3-families.md 7.6).
//!
//! A position entered for the first time (tree ply p, moved into by M, S to
//! move) is checked in this order:
//!
//! 1. insufficient material or a repetition in the search
//!    (`is_search_repetition(p)`): a draw, `Terminal`, worth the Q of M's
//!    draw value;
//! 2. no legal move: checkmate (`ProvenWin` for M at `p` plies) or
//!    stalemate (a draw);
//! 3. the 50-move rule (mate first): a draw;
//! 4. at `MCTS_MAX_TREE_PLY`: `Static` with the quiescence value;
//! 5. otherwise the quiescence value (or, with the family pack, a shallow
//!    alpha-beta search), and the position is expanded.
//!
//! The leaf cache keeps quiescence results (centipawns, side to move's
//! view) between the moves of a game. Its key is (Zobrist key, 50-move
//! counter, the player's colour): the values depend on the player's
//! evaluation weights and noise, both fixed to its colour. Each colour has
//! its own `table_entries(memory, B, Hash)` slots of 16 bytes (both
//! together at most `Hash`), so a process that searches for both colours
//! without `ucinewgame` gives each colour exactly the answers of a process
//! that searches for that colour alone. A slot is always overwritten. A
//! hit costs no quiescence node (entering the position still costs one).
//! It changes results (a hit leaves nodes for more playouts), like a
//! transposition table.

use crate::movegen::{generate_legal, MoveList};
use crate::position::Position;
use crate::types::Color;

/// Why a position ended by the rules.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Ended {
    /// A draw (insufficient material, repetition, stalemate, 50 moves).
    Draw,
    /// The side to move is checkmated.
    Mated,
}

/// Rules 1 to 3 of the module documentation for `pos` at tree ply `ply`;
/// `legal` receives the legal moves (also when the position did not end).
pub fn by_rules(pos: &Position, ply: usize, legal: &mut MoveList) -> Option<Ended> {
    legal.clear();
    if pos.is_insufficient_material() || pos.is_search_repetition(ply) {
        return Some(Ended::Draw);
    }
    generate_legal(pos, legal);
    if legal.is_empty() {
        return Some(if pos.in_check() { Ended::Mated } else { Ended::Draw });
    }
    if pos.is_fifty_move_draw() {
        return Some(Ended::Draw);
    }
    None
}

/// Bytes of one slot.
pub const CACHE_ENTRY_BYTES: usize = 16;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct Entry {
    tag: u64,
    value: i16,
    filled: bool,
}

/// The leaf cache (see the module documentation).
#[derive(Clone, Debug, Default)]
pub struct LeafCache {
    entries: Vec<Entry>,
}

impl LeafCache {
    pub fn new() -> LeafCache {
        LeafCache::default()
    }

    /// Gives the cache `per_colour` slots for each colour, at most
    /// `hash_mb` MiB in all (a new size empties it).
    pub fn fit(&mut self, per_colour: usize, hash_mb: u32) {
        let cap = hash_mb.max(1) as usize * (1 << 20) / CACHE_ENTRY_BYTES / 2;
        let n = 2 * per_colour.clamp(1, cap);
        if n != self.entries.len() {
            self.entries = vec![Entry::default(); n];
        }
    }

    /// Slot of `tag` for `player` (the even slots are White's).
    #[inline]
    fn slot(&self, tag: u64, player: Color) -> usize {
        let half = (self.entries.len() / 2) as u64;
        2 * (tag % half) as usize + player.index()
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    pub fn clear(&mut self) {
        self.entries.fill(Entry::default());
    }

    /// The key of `pos` for the player of colour `player`.
    pub fn tag(pos: &Position, player: Color) -> u64 {
        pos.key()
            ^ (pos.halfmove_clock() as u64 + 1).wrapping_mul(0x9E37_79B9_7F4A_7C15)
            ^ (player.index() as u64 + 1).wrapping_mul(0xC2B2_AE3D_27D4_EB4F)
    }

    pub fn probe(&self, tag: u64, player: Color) -> Option<i32> {
        if self.entries.is_empty() {
            return None;
        }
        let e = self.entries[self.slot(tag, player)];
        (e.filled && e.tag == tag).then_some(e.value as i32)
    }

    pub fn store(&mut self, tag: u64, player: Color, value: i32) {
        if self.entries.is_empty() {
            return;
        }
        let i = self.slot(tag, player);
        let value = value.clamp(i16::MIN as i32, i16::MAX as i32) as i16;
        self.entries[i] = Entry { tag, value, filled: true };
    }

    /// Number of filled entries.
    pub fn used(&self) -> usize {
        self.entries.iter().filter(|e| e.filled).count()
    }

    /// A hash of the whole content (tests: a search left the cache alone).
    pub fn digest(&self) -> u64 {
        let mut h = 0xCBF2_9CE4_8422_2325u64;
        for e in &self.entries {
            for v in [e.tag, e.value as u16 as u64, e.filled as u64] {
                h = (h ^ v).wrapping_mul(0x0000_0100_0000_01B3);
            }
        }
        h
    }
}
