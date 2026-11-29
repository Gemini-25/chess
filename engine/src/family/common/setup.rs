//! From the effective profile to the values every family plays with.
//!
//! The family-independent part of the old `alphabeta::params`: noise
//! widths (focus and mental), the value of a draw (DrawScore and contempt),
//! table sizes (memory), the family-pack level and the style window. A
//! family adds its own levers on top (alpha-beta: the vision limit, the
//! killer slots and the pack features, see `alphabeta::params`).
//!
//! | ability  | lever                                                        |
//! |----------|--------------------------------------------------------------|
//! | focus    | size of the evaluation noise and of the root-score noise      |
//! | mental   | extra noise while under pressure (bad score or low budget)    |
//! | memory   | transposition-table and history-table size, scaled to B       |
//!
//! Focus and mental act through the two noise widths only, in every
//! family: a player "without noise" is the same as a player with focus 20
//! and mental 20.

use crate::family::EngineOptions;
use crate::profile::Effective;

/// Bytes of one transposition-table entry (see `tt::Entry`).
pub const TT_ENTRY_BYTES: usize = 16;
/// Smallest transposition table.
pub const TT_MIN_ENTRIES: usize = 16;
/// Slots of the complete history table: colour x from x to.
pub const HISTORY_FULL_SLOTS: usize = 2 * 64 * 64;
/// Smallest history table.
pub const HISTORY_MIN_SLOTS: usize = 32;
/// The history table has one slot per this many table entries.
pub const HISTORY_DIVISOR: usize = 8;

/// Centipawns a draw is worth less (more) per 1.00 of contempt: at +2.00 a
/// draw counts as -30 cp for the player, at -2.00 as +30 cp.
pub const CONTEMPT_CP_PER_UNIT: i32 = 15;

/// Amplitude (centipawns) of the evaluation noise at focus 1.
pub const EVAL_NOISE_MAX_CP: i32 = 20;
/// Amplitude (centipawns) of the root-score noise at focus 1.
pub const ROOT_NOISE_MAX_CP: i32 = 42;
/// Extra amplitude of the evaluation noise at mental 1 while under pressure.
pub const TILT_EVAL_NOISE_MAX_CP: i32 = 30;
/// Extra amplitude of the root-score noise at mental 1 while under pressure.
pub const TILT_ROOT_NOISE_MAX_CP: i32 = 100;

/// `1000 * ((20 - level) / 19)^1.2` for level 1..=20: how much of the
/// maximal noise a focus (or mental) level leaves. The curve is a little
/// steeper than linear at the weak end because the first bit of noise
/// costs the most.
const DEFICIT_PERMILLE: [i32; 20] = [
    1000, 937, 875, 814, 753, 693, 634, 576, 519, 463, 408, 354, 302, 251, 201, 154, 109, 67, 29, 0,
];

/// `16 * 2^(8 * (m - 1) / 19)` for memory `m = 1..=20`: the logarithmic
/// scale from 16 (B/64 entries) to 4096 (4B entries), rounded.
const MEMORY_FACTOR: [u64; 20] = [
    16, 21, 29, 38, 51, 69, 92, 123, 165, 221, 296, 397, 531, 711, 952, 1275, 1707, 2285, 3059,
    4096,
];

/// Number of transposition-table entries for a memory level: `B/64` at
/// memory 1, `4B` at memory 20, logarithmic in between, never more than the
/// `Hash` option allows and never fewer than `TT_MIN_ENTRIES`.
pub fn table_entries(memory: u8, base_budget: u64, hash_mb: u32) -> usize {
    let m = memory.clamp(1, 20) as usize;
    let wanted = (base_budget as u128) * (MEMORY_FACTOR[m - 1] as u128) / 1024;
    let cap = (hash_mb.max(1) as u128) * (1 << 20) / (TT_ENTRY_BYTES as u128);
    wanted.min(cap).max(TT_MIN_ENTRIES as u128) as usize
}

/// One table entry per this many nodes of a referee-style search with a
/// node cap: the same ratio the perfect player has between its table (`4B`
/// entries) and the search its table is meant for (`8B` nodes).
pub const REFEREE_NODES_PER_ENTRY: u64 = 2;

/// Number of transposition-table entries of a search with referee settings
/// (the referee itself and the opening-book search).
///
/// With a node cap the size follows the cap alone (`nodes / 2`), so that the
/// referee's answer does not depend on `BaseBudget`: it is a function of the
/// position, the node limit and the pack level. Without a cap (`go depth`,
/// `go infinite`, wall-clock searches) the size is that of the perfect
/// player, `4B`. The `Hash` option is the upper bound either way.
pub fn referee_table_entries(node_cap: Option<u64>, base_budget: u64, hash_mb: u32) -> usize {
    match node_cap {
        Some(nodes) => {
            let wanted = (nodes / REFEREE_NODES_PER_ENTRY) as u128;
            let cap = (hash_mb.max(1) as u128) * (1 << 20) / (TT_ENTRY_BYTES as u128);
            wanted.min(cap).max(TT_MIN_ENTRIES as u128) as usize
        }
        None => table_entries(20, base_budget, hash_mb),
    }
}

/// Number of history slots that goes with a table of `tt_entries` entries.
/// At the full size (colour x from x to) every move has its own slot;
/// smaller tables share slots between moves.
pub fn history_slots(tt_entries: usize) -> usize {
    (tt_entries / HISTORY_DIVISOR).clamp(HISTORY_MIN_SLOTS, HISTORY_FULL_SLOTS)
}

/// Noise amplitude of a level: `max` at level 1, 0 at level 20.
pub fn deficit(level: u8, max: i32) -> i32 {
    DEFICIT_PERMILLE[level.clamp(1, 20) as usize - 1] * max / 1000
}

/// Shift of the draw score caused by the contempt axis (hundredths).
pub fn contempt_shift(contempt: i32) -> i32 {
    -(contempt.clamp(-200, 200) * CONTEMPT_CP_PER_UNIT) / 100
}

/// The family-independent values of one search.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PlayerSetup {
    /// True for the referee and for searches with referee settings (the
    /// opening-knowledge search).
    pub referee: bool,
    /// Amplitude of the evaluation noise in centipawns (0 = none).
    pub eval_noise_cp: i32,
    /// Amplitude of the root-score noise in centipawns (0 = none).
    pub root_noise_cp: i32,
    /// Value of a draw for the player (centipawns, own point of view).
    pub draw_score: i32,
    pub tt_entries: usize,
    pub history_slots: usize,
    /// Strength of the family pack (0 = off).
    pub pack_level: u8,
    /// Width of the root style window in centipawns (personality choice).
    pub style_window_cp: i32,
}

impl PlayerSetup {
    /// Values of a player. `under_pressure` adds the mental drop.
    pub fn for_player(e: &Effective, options: &EngineOptions, under_pressure: bool) -> PlayerSetup {
        let mut eval_noise = deficit(e.focus, EVAL_NOISE_MAX_CP);
        let mut root_noise = deficit(e.focus, ROOT_NOISE_MAX_CP);
        if under_pressure {
            eval_noise += deficit(e.mental, TILT_EVAL_NOISE_MAX_CP);
            root_noise += deficit(e.mental, TILT_ROOT_NOISE_MAX_CP);
        }
        let (draw_score, eval_noise, root_noise) = if e.referee {
            // The referee is objective: no contempt, no DrawScore, no noise.
            (0, 0, 0)
        } else {
            (
                options.draw_score + contempt_shift(e.personality.contempt),
                eval_noise,
                root_noise,
            )
        };
        let tt_entries = table_entries(e.memory, options.base_budget, options.hash_mb);
        PlayerSetup {
            referee: e.referee,
            eval_noise_cp: eval_noise,
            root_noise_cp: root_noise,
            draw_score,
            tt_entries,
            history_slots: history_slots(tt_entries),
            pack_level: e.pack_level,
            style_window_cp: e.style_window_cp,
        }
    }

    /// Values of the referee and of the opening-book search: no noise, a
    /// draw is worth 0. `pack_level` and `style_window_cp` are kept from `e`
    /// (the referee's own pack level, or the pack level and style window of
    /// the player whose book move this is). `node_cap` is the node limit of
    /// the search, which alone sizes the tables (see
    /// `referee_table_entries`).
    pub fn for_referee(e: &Effective, options: &EngineOptions, node_cap: Option<u64>) -> PlayerSetup {
        let tt_entries = referee_table_entries(node_cap, options.base_budget, options.hash_mb);
        PlayerSetup {
            referee: true,
            eval_noise_cp: 0,
            root_noise_cp: 0,
            draw_score: 0,
            tt_entries,
            history_slots: history_slots(tt_entries),
            pack_level: e.pack_level,
            style_window_cp: e.style_window_cp,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::profile::Profile;

    #[test]
    fn memory_scale_runs_from_b_over_64_to_4b() {
        let b = 20_000u64;
        assert_eq!(table_entries(1, b, 1024), (b / 64) as usize);
        assert_eq!(table_entries(20, b, 1024), (4 * b) as usize);
        // Logarithmic: every level multiplies by about 2^(8/19) = 1.34.
        let mut prev = table_entries(1, b, 1024);
        for m in 2..=20u8 {
            let n = table_entries(m, b, 1024);
            assert!(n * 100 >= prev * 125 && n * 100 <= prev * 145, "memory {m}: {prev} -> {n}");
            prev = n;
        }
        // Scaled to B.
        assert_eq!(table_entries(20, 100, 16), 400);
        assert_eq!(table_entries(1, 100, 16), TT_MIN_ENTRIES);
        // The Hash option is an upper bound: 1 MiB = 65536 entries.
        assert_eq!(table_entries(20, 100_000_000, 1), 65_536);
        assert_eq!(table_entries(20, 100_000_000, 1024), 1024 * 65_536);
        // Out-of-range levels are clamped.
        assert_eq!(table_entries(0, b, 16), table_entries(1, b, 16));
        assert_eq!(table_entries(99, b, 16), table_entries(20, b, 16));
    }

    #[test]
    fn referee_table_follows_the_node_cap_not_the_base_budget() {
        // Regression (milestone 2 verification): the referee's table was
        // sized by BaseBudget, so its answer depended on B.
        for b in [100u64, 5_000, 20_000, 1_000_000] {
            assert_eq!(referee_table_entries(Some(160_000), b, 16), 80_000);
            assert_eq!(referee_table_entries(Some(0), b, 16), TT_MIN_ENTRIES);
            assert_eq!(referee_table_entries(Some(u64::MAX), b, 16), 1 << 20);
        }
        // At the league's own budgets nothing changed: 8B nodes get the 4B
        // entries of the perfect player.
        for b in [100u64, 20_000, 50_000] {
            assert_eq!(referee_table_entries(Some(8 * b), b, 1024), table_entries(20, b, 1024));
        }
        // The Hash option still is the upper bound.
        assert_eq!(referee_table_entries(Some(64_000_000), 20_000, 1), 65_536);
        // Without a node cap the perfect player's size is used.
        assert_eq!(referee_table_entries(None, 20_000, 16), 80_000);
        let r = Profile::from_json(r#"{"referee": true}"#).unwrap().effective();
        let small = EngineOptions { base_budget: 5_000, ..EngineOptions::default() };
        let large = EngineOptions { base_budget: 20_000, ..EngineOptions::default() };
        assert_eq!(
            PlayerSetup::for_referee(&r, &small, Some(160_000)),
            PlayerSetup::for_referee(&r, &large, Some(160_000))
        );
    }

    #[test]
    fn history_size_follows_the_table() {
        assert_eq!(history_slots(0), HISTORY_MIN_SLOTS);
        assert_eq!(history_slots(312), 39);
        assert_eq!(history_slots(4316), 539);
        assert_eq!(history_slots(80_000), HISTORY_FULL_SLOTS);
        assert_eq!(history_slots(usize::MAX), HISTORY_FULL_SLOTS);
    }

    #[test]
    fn noise_and_draw_score_of_a_player() {
        let opts = EngineOptions { draw_score: 40, ..EngineOptions::default() };
        let setup = |json: &str, pressure: bool| {
            PlayerSetup::for_player(&Profile::from_json(json).unwrap().effective(), &opts, pressure)
        };
        let worst = setup(r#"{"abilities": {"focus": 1, "mental": 1}}"#, true);
        assert_eq!(worst.eval_noise_cp, EVAL_NOISE_MAX_CP + TILT_EVAL_NOISE_MAX_CP);
        assert_eq!(worst.root_noise_cp, ROOT_NOISE_MAX_CP + TILT_ROOT_NOISE_MAX_CP);
        assert!(!worst.referee);
        let calm = setup(r#"{"abilities": {"focus": 20, "mental": 20}}"#, true);
        assert_eq!((calm.eval_noise_cp, calm.root_noise_cp), (0, 0));
        let contempt = setup(r#"{"personality": {"contempt": 200}}"#, false);
        assert_eq!(contempt.draw_score, 10);
        // The referee: no noise, no DrawScore, no contempt; the player's
        // pack level and style window are kept by the book settings.
        let r = setup(r#"{"referee": true, "personality": {"contempt": 200}}"#, true);
        assert_eq!((r.referee, r.eval_noise_cp, r.root_noise_cp, r.draw_score), (true, 0, 0, 0));
        let p = Profile::from_json(r#"{"talent": {"stage": 2, "pack_level": 2}}"#).unwrap().effective();
        let book = PlayerSetup::for_referee(&p, &opts, Some(1000));
        assert_eq!((book.referee, book.pack_level, book.style_window_cp), (true, 2, p.style_window_cp));
        assert_eq!((book.eval_noise_cp, book.root_noise_cp, book.draw_score), (0, 0, 0));
        assert_eq!(book.tt_entries, 500);
        assert_eq!(book.history_slots, history_slots(500));
    }
}
