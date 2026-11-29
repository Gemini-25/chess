//! How abilities, personality and options turn into search parameters.
//!
//! Every lever of the alpha-beta family is defined here, in one place, as a
//! small integer formula or table:
//!
//! | ability  | lever                                                        |
//! |----------|--------------------------------------------------------------|
//! | vision   | hard move-count pruning of quiet moves (`QuietLimit`) and the |
//! |          | number of killer moves in the ordering (`killer_slots`)      |
//! | focus    | size of the evaluation noise and of the root-score noise      |
//! | mental   | extra noise while under pressure (bad score or low budget)    |
//! | memory   | transposition-table and history-table size, scaled to B       |
//! | opening  | number of own moves played with the free book search          |
//! | positional, endgame | passed on to the evaluation (`EvalParams`)        |
//!
//! `calc` is a budget multiplier owned by the match runner and `diligence`
//! belongs to phase 2; the engine uses neither.
//!
//! The family pack (`PackFeatures`) is not an ability lever: its search
//! features are switched on by `talent.pack_level` alone, in three levels.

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

/// Own moves of the opening book search: 0 at opening 1, 8 at opening 20.
pub const BOOK_MOVES_MAX: usize = 8;
/// Node cap of one book search in units of the base budget B.
pub const BOOK_BUDGET_FACTOR: u64 = 8;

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

/// Quiet-move limit `(base8 + slope8 * depth) / 8` at vision 1, 10 and 19
/// as `(base8, slope8)`; linear between the anchors. The harm of the
/// pruning falls off steeply as the limit grows, hence the two slopes.
pub const QUIET_LIMIT_ANCHORS: [(i32, i32); 3] = [(48, 20), (62, 27), (88, 40)];

/// `1000 * ((20 - level) / 19)^1.2` for level 1..=20: how much of the
/// maximal noise a focus (or mental) level leaves. The curve is a little
/// steeper than linear at the weak end because the first bit of noise
/// costs the most.
const DEFICIT_PERMILLE: [i32; 20] = [
    1000, 937, 875, 814, 753, 693, 634, 576, 519, 463, 408, 354, 302, 251, 201, 154, 109, 67, 29, 0,
];
/// Under budget pressure when `remaining * BUDGET_PRESSURE_DIVISOR` is less
/// than the game's base budget (20 %).
pub const BUDGET_PRESSURE_DIVISOR: i64 = 5;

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

/// Own moves played with the book search: linear from 0 (opening 1) to 8
/// (opening 20), rounded to the nearest move.
pub fn book_moves(opening: u8) -> usize {
    let o = opening.clamp(1, 20) as usize;
    ((o - 1) * BOOK_MOVES_MAX * 2 + 19) / 38
}

/// Noise amplitude of a level: `max` at level 1, 0 at level 20.
fn deficit(level: u8, max: i32) -> i32 {
    DEFICIT_PERMILLE[level.clamp(1, 20) as usize - 1] * max / 1000
}

/// Shift of the draw score caused by the contempt axis (hundredths).
pub fn contempt_shift(contempt: i32) -> i32 {
    -(contempt.clamp(-200, 200) * CONTEMPT_CP_PER_UNIT) / 100
}

/// Hard move-count pruning of quiet moves ("vision").
///
/// At a node with `depth` plies left only the first
/// `(base8 + slope8 * depth) / 8` quiet moves in ordering sequence are
/// searched; the rest is never looked at. Vision 20 has no limit. The limit
/// grows with vision at every depth, so a higher vision never sees less.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct QuietLimit {
    /// False: no pruning at all (vision 20).
    pub active: bool,
    pub base8: i32,
    pub slope8: i32,
}

impl QuietLimit {
    pub const NONE: QuietLimit = QuietLimit { active: false, base8: 0, slope8: 0 };

    pub fn for_vision(vision: u8) -> QuietLimit {
        let v = vision.clamp(1, 20) as i32;
        if v >= 20 {
            return QuietLimit::NONE;
        }
        // Vision 1: 6 + 2.5 * depth quiet moves; vision 10: 7.75 + 3.4 *
        // depth; vision 19: 11 + 5 * depth (which hardly ever prunes).
        let (lo, hi, step) = if v <= 10 {
            (QUIET_LIMIT_ANCHORS[0], QUIET_LIMIT_ANCHORS[1], v - 1)
        } else {
            (QUIET_LIMIT_ANCHORS[1], QUIET_LIMIT_ANCHORS[2], v - 10)
        };
        QuietLimit {
            active: true,
            base8: lo.0 + step * (hi.0 - lo.0) / 9,
            slope8: lo.1 + step * (hi.1 - lo.1) / 9,
        }
    }

    /// Number of quiet moves searched at `depth` (at least 1).
    #[inline]
    pub fn at(&self, depth: i32) -> i32 {
        if !self.active {
            return i32::MAX;
        }
        ((self.base8 + self.slope8 * depth.max(1)) / 8).max(1)
    }
}

/// The search features of the alpha-beta family pack.
///
/// None of them is part of the normal feature set and no ability unlocks
/// them; `talent.pack_level` does, in three levels of increasing strength:
///
/// | level | adds                                                           |
/// |-------|----------------------------------------------------------------|
/// | 1     | exchange evaluation (SEE): captures that lose material are     |
/// |       | skipped in the quiescence search and ordered behind the quiet  |
/// |       | moves in the main search; delta pruning in the quiescence      |
/// |       | search                                                         |
/// | 2     | pruning by the static evaluation: reverse futility pruning,    |
/// |       | futility pruning of quiet moves, internal iterative reduction  |
/// | 3     | finer ordering and selectivity: counter moves and continuation |
/// |       | history, late move pruning, SEE pruning near the horizon, the  |
/// |       | "improving" flag, a steeper reduction table adjusted by        |
/// |       | history, a null-move reduction that grows with depth and       |
/// |       | margin, singular extensions (with multi-cut), ProbCut and      |
/// |       | razoring                                                       |
///
/// Level 0 switches everything off: the search then is the normal one.
/// The split follows measured strength: every level is clearly stronger
/// than the one below at equal nodes (`reports/m2-alphabeta.md`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PackFeatures {
    /// Quiescence search: captures that lose material by SEE are skipped.
    pub qs_see: bool,
    /// Quiescence search: captures that cannot lift the score to alpha
    /// even with a margin are skipped.
    pub qs_delta: bool,
    /// Losing captures are ordered behind the quiet moves.
    pub see_ordering: bool,
    /// Reverse futility pruning (static null move).
    pub rfp: bool,
    /// Futility pruning of quiet moves near the horizon.
    pub futility: bool,
    /// Internal iterative reduction.
    pub iir: bool,
    /// Late move pruning near the horizon.
    pub lmp: bool,
    /// Counter-move heuristic.
    pub counter_moves: bool,
    /// Continuation history (one and two plies back).
    pub cont_history: bool,
    /// Late-move reductions adjusted by history, node type and trend.
    pub history_lmr: bool,
    /// The "improving" flag steers the pruning margins.
    pub improving: bool,
    /// Null-move reduction that grows with depth and margin.
    pub null_adaptive: bool,
    /// SEE pruning of quiet moves and losing captures near the horizon.
    pub see_prune: bool,
    /// Singular extensions, multi-cut and negative extensions.
    pub singular: bool,
    /// ProbCut.
    pub probcut: bool,
    /// Razoring.
    pub razoring: bool,
    /// A steeper late-move reduction table.
    pub lmr_deep: bool,
}

impl PackFeatures {
    pub const QS_SEE: u32 = 1 << 0;
    pub const QS_DELTA: u32 = 1 << 1;
    pub const SEE_ORDERING: u32 = 1 << 2;
    pub const RFP: u32 = 1 << 3;
    pub const FUTILITY: u32 = 1 << 4;
    pub const IIR: u32 = 1 << 5;
    pub const LMP: u32 = 1 << 6;
    pub const COUNTER_MOVES: u32 = 1 << 7;
    pub const CONT_HISTORY: u32 = 1 << 8;
    pub const HISTORY_LMR: u32 = 1 << 9;
    pub const IMPROVING: u32 = 1 << 10;
    pub const NULL_ADAPTIVE: u32 = 1 << 11;
    pub const SEE_PRUNE: u32 = 1 << 12;
    pub const SINGULAR: u32 = 1 << 13;
    pub const PROBCUT: u32 = 1 << 14;
    pub const RAZORING: u32 = 1 << 15;
    pub const LMR_DEEP: u32 = 1 << 16;

    /// What each level adds to the level below.
    pub const LEVEL_1: u32 = Self::QS_SEE | Self::QS_DELTA | Self::SEE_ORDERING;
    pub const LEVEL_2: u32 = Self::RFP | Self::FUTILITY | Self::IIR;
    pub const LEVEL_3: u32 = Self::LMP
        | Self::SEE_PRUNE
        | Self::COUNTER_MOVES
        | Self::CONT_HISTORY
        | Self::HISTORY_LMR
        | Self::IMPROVING
        | Self::NULL_ADAPTIVE
        | Self::LMR_DEEP
        | Self::SINGULAR
        | Self::PROBCUT
        | Self::RAZORING;

    /// Feature mask of a pack level (0..=3; larger values count as 3).
    pub const fn level_mask(level: u8) -> u32 {
        match level {
            0 => 0,
            1 => Self::LEVEL_1,
            2 => Self::LEVEL_1 | Self::LEVEL_2,
            _ => Self::LEVEL_1 | Self::LEVEL_2 | Self::LEVEL_3,
        }
    }

    pub const fn from_mask(mask: u32) -> PackFeatures {
        PackFeatures {
            qs_see: mask & Self::QS_SEE != 0,
            qs_delta: mask & Self::QS_DELTA != 0,
            see_ordering: mask & Self::SEE_ORDERING != 0,
            rfp: mask & Self::RFP != 0,
            futility: mask & Self::FUTILITY != 0,
            iir: mask & Self::IIR != 0,
            lmp: mask & Self::LMP != 0,
            counter_moves: mask & Self::COUNTER_MOVES != 0,
            cont_history: mask & Self::CONT_HISTORY != 0,
            history_lmr: mask & Self::HISTORY_LMR != 0,
            improving: mask & Self::IMPROVING != 0,
            null_adaptive: mask & Self::NULL_ADAPTIVE != 0,
            see_prune: mask & Self::SEE_PRUNE != 0,
            singular: mask & Self::SINGULAR != 0,
            probcut: mask & Self::PROBCUT != 0,
            razoring: mask & Self::RAZORING != 0,
            lmr_deep: mask & Self::LMR_DEEP != 0,
        }
    }

    /// The features of a pack level.
    pub fn for_level(level: u8) -> PackFeatures {
        #[cfg(feature = "tuning")]
        if let Some(mask) = tuning::mask_override(level) {
            return PackFeatures::from_mask(mask);
        }
        PackFeatures::from_mask(PackFeatures::level_mask(level))
    }

    /// The normal feature set: no pack feature at all.
    pub const NONE: PackFeatures = PackFeatures::from_mask(0);

    /// True when any feature is on (the pack search then replaces the
    /// normal one).
    pub const fn any(&self) -> bool {
        self.qs_see
            || self.qs_delta
            || self.see_ordering
            || self.rfp
            || self.futility
            || self.iir
            || self.lmp
            || self.counter_moves
            || self.cont_history
            || self.history_lmr
            || self.improving
            || self.null_adaptive
            || self.see_prune
            || self.singular
            || self.probcut
            || self.razoring
            || self.lmr_deep
    }

    /// True when the pack needs its own ordering tables.
    pub const fn needs_tables(&self) -> bool {
        self.counter_moves || self.cont_history
    }
}

/// Development hook (cargo feature `tuning`, never part of a league build):
/// lets a tuning tool replace the feature mask of a pack level for the
/// whole process, so that two feature sets can be played against each
/// other in one binary.
#[cfg(feature = "tuning")]
pub mod tuning {
    use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};

    const UNSET: u32 = u32::MAX;
    static MASKS: [AtomicU32; 4] =
        [AtomicU32::new(UNSET), AtomicU32::new(UNSET), AtomicU32::new(UNSET), AtomicU32::new(UNSET)];

    /// Replaces the feature mask of `level` (0..=3).
    pub fn set_mask(level: u8, mask: u32) {
        MASKS[level.min(3) as usize].store(mask, Ordering::SeqCst);
    }

    pub(super) fn mask_override(level: u8) -> Option<u32> {
        let m = MASKS[level.min(3) as usize].load(Ordering::SeqCst);
        (m != UNSET).then_some(m)
    }

    static CHOICE_OFF: AtomicBool = AtomicBool::new(false);

    /// Switches the personality choice at the root off for the whole
    /// process (the candidate pass still runs), to measure what the choice
    /// alone costs.
    pub fn set_choice_off(off: bool) {
        CHOICE_OFF.store(off, Ordering::SeqCst);
    }

    pub fn choice_off() -> bool {
        CHOICE_OFF.load(Ordering::SeqCst)
    }
}

/// Everything the search needs to know about the player.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SearchParams {
    pub quiet_limit: QuietLimit,
    /// Killer moves remembered per ply: 1 below vision 10, else 2.
    pub killer_slots: usize,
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
    /// The search features `pack_level` switches on.
    pub pack: PackFeatures,
    /// Width of the root style window in centipawns (personality choice).
    pub style_window_cp: i32,
}

impl SearchParams {
    /// Parameters of a player. `under_pressure` adds the mental drop.
    pub fn for_player(e: &Effective, options: &EngineOptions, under_pressure: bool) -> SearchParams {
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
        SearchParams {
            quiet_limit: QuietLimit::for_vision(e.vision),
            killer_slots: if e.vision >= 10 { 2 } else { 1 },
            eval_noise_cp: eval_noise,
            root_noise_cp: root_noise,
            draw_score,
            tt_entries,
            history_slots: history_slots(tt_entries),
            pack_level: e.pack_level,
            pack: PackFeatures::for_level(e.pack_level),
            style_window_cp: e.style_window_cp,
        }
    }

    /// Parameters of the referee and of the opening-book search: every
    /// ability at 20, no noise, a draw is worth 0. `pack_level` and
    /// `style_window_cp` are kept from `e` (the referee's own pack level, or
    /// the pack level and style window of the player whose book move this
    /// is). `node_cap` is the node limit of the search, which alone sizes
    /// the tables (see `referee_table_entries`).
    pub fn for_referee(e: &Effective, options: &EngineOptions, node_cap: Option<u64>) -> SearchParams {
        let tt_entries = referee_table_entries(node_cap, options.base_budget, options.hash_mb);
        SearchParams {
            quiet_limit: QuietLimit::NONE,
            killer_slots: 2,
            eval_noise_cp: 0,
            root_noise_cp: 0,
            draw_score: 0,
            tt_entries,
            history_slots: history_slots(tt_entries),
            pack_level: e.pack_level,
            pack: PackFeatures::for_level(e.pack_level),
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
            SearchParams::for_referee(&r, &small, Some(160_000)),
            SearchParams::for_referee(&r, &large, Some(160_000))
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
    fn book_moves_are_linear_in_the_opening_ability() {
        assert_eq!(book_moves(1), 0);
        assert_eq!(book_moves(10), 4);
        assert_eq!(book_moves(20), 8);
        let mut prev = 0;
        for o in 1..=20u8 {
            let n = book_moves(o);
            assert!(n >= prev && n <= prev + 1, "opening {o}");
            prev = n;
        }
        assert_eq!(book_moves(0), 0);
        assert_eq!(book_moves(200), 8);
    }

    #[test]
    fn quiet_limit_is_monotone_in_vision_and_depth() {
        assert_eq!(QuietLimit::for_vision(20), QuietLimit::NONE);
        assert_eq!(QuietLimit::NONE.at(1), i32::MAX);
        for depth in 1..=30 {
            let mut prev = 0;
            for v in 1..=19u8 {
                let n = QuietLimit::for_vision(v).at(depth);
                assert!(n >= 1 && n >= prev, "vision {v} depth {depth}");
                prev = n;
            }
        }
        for v in 1..=19u8 {
            let q = QuietLimit::for_vision(v);
            assert!(q.active);
            for depth in 1..30 {
                assert!(q.at(depth + 1) >= q.at(depth));
            }
            assert_eq!(q.at(-5), q.at(1));
        }
        assert_eq!(QuietLimit::for_vision(1).at(1), 8);
        assert_eq!(QuietLimit::for_vision(1).at(4), 16);
        assert_eq!(QuietLimit::for_vision(10).at(1), 11);
        assert_eq!(QuietLimit::for_vision(10).at(4), 21);
        assert_eq!(QuietLimit::for_vision(19).at(1), 16);
        assert_eq!(QuietLimit::for_vision(19).at(4), 31);
    }

    #[test]
    fn noise_shrinks_with_focus_and_mental() {
        let opts = EngineOptions::default();
        let player = |focus: u8, mental: u8, pressure: bool| {
            let p = Profile::from_json(&format!(
                r#"{{"abilities": {{"focus": {focus}, "mental": {mental}}}}}"#
            ))
            .unwrap();
            SearchParams::for_player(&p.effective(), &opts, pressure)
        };
        let calm = player(20, 20, true);
        assert_eq!((calm.eval_noise_cp, calm.root_noise_cp), (0, 0));
        let worst = player(1, 1, false);
        assert_eq!((worst.eval_noise_cp, worst.root_noise_cp), (EVAL_NOISE_MAX_CP, ROOT_NOISE_MAX_CP));
        let tilted = player(1, 1, true);
        assert_eq!(tilted.eval_noise_cp, EVAL_NOISE_MAX_CP + TILT_EVAL_NOISE_MAX_CP);
        assert_eq!(tilted.root_noise_cp, ROOT_NOISE_MAX_CP + TILT_ROOT_NOISE_MAX_CP);
        // Mental 20 never adds anything; focus 20 leaves only the mental part.
        assert_eq!(player(7, 20, true), player(7, 20, false));
        assert_eq!(player(20, 1, true).root_noise_cp, TILT_ROOT_NOISE_MAX_CP);
        let mut prev = (i32::MAX, i32::MAX);
        for level in 1..=20u8 {
            let p = player(level, level, true);
            assert!(p.eval_noise_cp <= prev.0 && p.root_noise_cp <= prev.1);
            prev = (p.eval_noise_cp, p.root_noise_cp);
        }
    }

    #[test]
    fn contempt_moves_the_draw_score() {
        assert_eq!(contempt_shift(200), -30);
        assert_eq!(contempt_shift(-200), 30);
        assert_eq!(contempt_shift(0), 0);
        assert_eq!(contempt_shift(100), -15);
        assert_eq!(contempt_shift(9999), -30);
        let opts = EngineOptions { draw_score: 40, ..EngineOptions::default() };
        let p = Profile::from_json(r#"{"personality": {"contempt": 200}}"#).unwrap();
        assert_eq!(SearchParams::for_player(&p.effective(), &opts, false).draw_score, 10);
        // The referee ignores both DrawScore and contempt.
        let r = Profile::from_json(r#"{"referee": true, "personality": {"contempt": 200}}"#).unwrap();
        assert_eq!(SearchParams::for_player(&r.effective(), &opts, false).draw_score, 0);
        assert_eq!(
            SearchParams::for_player(&r.effective(), &opts, true),
            SearchParams::for_referee(&r.effective(), &opts, None)
        );
    }

    #[test]
    fn pack_levels_only_add_features() {
        assert_eq!(PackFeatures::for_level(0), PackFeatures::NONE);
        assert!(!PackFeatures::NONE.any() && !PackFeatures::NONE.needs_tables());
        let masks: Vec<u32> = (0..=3u8).map(PackFeatures::level_mask).collect();
        for w in masks.windows(2) {
            assert_eq!(w[0] & w[1], w[0], "a level keeps what the level below has");
            assert!(w[1].count_ones() > w[0].count_ones());
        }
        assert_eq!(PackFeatures::level_mask(9), PackFeatures::level_mask(3));
        assert_eq!(masks[3], (1 << 17) - 1, "every feature belongs to a level");
        let one = PackFeatures::for_level(1);
        assert!(one.any() && one.qs_see && one.qs_delta && one.see_ordering);
        assert!(!one.rfp && !one.lmp && !one.singular && !one.needs_tables());
        let two = PackFeatures::for_level(2);
        assert!(two.qs_see && two.rfp && two.futility && two.iir);
        assert!(!two.lmp && !two.cont_history && !two.singular && !two.needs_tables());
        let three = PackFeatures::for_level(3);
        assert!(three.rfp && three.lmp && three.cont_history && three.counter_moves && three.needs_tables());
        assert!(three.singular && three.probcut && three.razoring && three.lmr_deep);
        assert!(!two.lmr_deep && !one.lmr_deep);
        // The level comes from the talent block, for players and referee.
        let opts = EngineOptions::default();
        let p = Profile::from_json(r#"{"talent": {"stage": 2, "pack_level": 2}}"#).unwrap();
        let params = SearchParams::for_player(&p.effective(), &opts, false);
        assert_eq!((params.pack_level, params.pack), (2, two));
        let r = Profile::from_json(r#"{"referee": true, "talent": {"pack_level": 3}}"#).unwrap();
        assert_eq!(SearchParams::for_referee(&r.effective(), &opts, None).pack, three);
        let plain = Profile::from_json("{}").unwrap();
        assert_eq!(SearchParams::for_player(&plain.effective(), &opts, false).pack, PackFeatures::NONE);
    }

    #[test]
    fn vision_orders_better() {
        let opts = EngineOptions::default();
        let player = |vision: u8| {
            let p = Profile::from_json(&format!(r#"{{"abilities": {{"vision": {vision}}}}}"#)).unwrap();
            SearchParams::for_player(&p.effective(), &opts, false)
        };
        assert_eq!((player(9).killer_slots, player(10).killer_slots), (1, 2));
        assert!(player(19).quiet_limit.active && !player(20).quiet_limit.active);
    }
}
