//! Development knobs for screening matches (reports/m3-decisions.md,
//! section 14, step 2; docs/m3-families.md 7.17).
//!
//! A knob is a family constant that a screening build (cargo feature
//! `tuning`) may change at run time, through the UCI option `Tune` (listed
//! by tuning builds only) or `examples/abmatch --tune`. League builds have
//! no such option and no knob store: `value` and `value_at` return the
//! constant the call site passes, so a league build plays exactly as if
//! this module did not exist.
//!
//! Knobs are process-wide. One engine process is one player, so through
//! UCI a knob changes that player only; in `abmatch` both players share
//! them (a knob of one family never touches the other families).
//!
//! Syntax of a knob setting (several are separated by spaces):
//!
//! ```text
//! name=value          a knob with one value, or every pack level of a
//!                     per-level knob
//! name=a,b,c,d        the four pack levels of a per-level knob
//! name[i]=value       pack level i (0..3) of a per-level knob
//! ```
//!
//! A value is an integer or, for some knobs, a word (`KnobDef::words`).
//! Out-of-range values are refused, never clamped.

/// The knobs. The order is that of `KNOBS`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Knob {
    McCount,
    McReuse,
    McExpand,
    McMix,
    McCpuct,
    McFpu,
    McTreeMult,
    McRootShare,
    McShareCap,
    McRootDepth,
    McLeafWin,
    McPrior,
    McLeafSee,
    McLeafDepth,
    McWiden,
    McBareKing,
    McReport,
    McQPrior,
    McLeafPly,
    KnOrderDepth,
    KnOrderNodes,
    KnStages,
    KnStagesDeep,
    PlEvalPermille,
    PlRootBonus,
    PlOrder,
    PlMinSuit,
    PlKeepBonus,
    PlPeriod,
    PlBan,
    PlWrongMargin,
    PlCheckShare,
    PlNarrow,
    HuBareKing,
}

/// Number of knobs.
pub const KNOB_COUNT: usize = 34;

/// Description of one knob.
#[derive(Clone, Copy, Debug)]
pub struct KnobDef {
    pub knob: Knob,
    pub name: &'static str,
    /// The league values: one, or four (one per family-pack level).
    pub defaults: &'static [i64],
    pub min: i64,
    pub max: i64,
    /// Words accepted in place of numbers.
    pub words: &'static [(&'static str, i64)],
    pub help: &'static str,
}

use crate::eval::plan::PLAN_EVAL_PERMILLE;
use crate::family::human::select::HUM_BARE_KING_TERM;
use crate::family::knowledge::search::{KN_ORDER_MIN_DEPTH, KN_ORDER_NODES, KN_ORDER_STAGES, KN_ORDER_STAGES_DEEP};
use crate::family::mcts::pack::{MCTS_ROOT_VERIFY_SHARE, MCTS_VERIFY_SHARE_CAP, ROOT_VERIFY_DEPTH};
use crate::family::mcts::tree::MCTS_TREE_NODES_PER_ENTRY;
use crate::family::mcts::{
    MCTS_COUNT_RULE, MCTS_C_PUCT, MCTS_EXPAND_EVAL, MCTS_FPU_REDUCTION, MCTS_LEAF_DEPTH, MCTS_LEAF_SEE,
    MCTS_LEAF_WINDOW_CP, MCTS_MIX_AVG_MIN_PERMILLE, MCTS_MIX_AVG_PERMILLE, MCTS_PRIOR_BARE_KING, MCTS_PRIOR_RULE,
    MCTS_LEAF_PLY, MCTS_QPRIOR_CHILDREN, MCTS_REPORT_TABLE, MCTS_TREE_REUSE, MCTS_WIDEN_PERMILLE,
};
use crate::family::planner::pack::{PLAN_BAN_MOVES, PLAN_CHECK_NARROW, PLAN_CHECK_SHARE_PERMILLE, PLAN_WRONG_MARGIN_CP};
use crate::family::planner::search::{PLAN_ORDER, PLAN_ROOT_BONUS_CP};
use crate::family::planner::state::{PLAN_KEEP_BONUS, PLAN_MIN_SUIT, PLAN_PERIOD};

const OFF_ON: &[(&str, i64)] = &[("off", 0), ("on", 1), ("false", 0), ("true", 1)];

/// Every knob, in the order of `Knob`.
pub const KNOBS: [KnobDef; KNOB_COUNT] = [
    KnobDef {
        knob: Knob::McCount,
        name: "mcts.count",
        defaults: &[MCTS_COUNT_RULE as i64],
        min: 0,
        max: 1,
        words: &[("rewalk", 0), ("a", 0), ("A", 0), ("leafonly", 1), ("b", 1), ("B", 1)],
        help: "node count rule: 0 rewalk (A), 1 leaf only (B)",
    },
    KnobDef {
        knob: Knob::McReuse,
        name: "mcts.reuse",
        defaults: &[MCTS_TREE_REUSE as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "keep the subtree of the reply between moves",
    },
    KnobDef {
        knob: Knob::McExpand,
        name: "mcts.expand",
        defaults: &[MCTS_EXPAND_EVAL as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "evaluate the children of a node when it is expanded",
    },
    KnobDef {
        knob: Knob::McMix,
        name: "mcts.mix",
        defaults: &[MCTS_MIX_AVG_PERMILLE],
        min: MCTS_MIX_AVG_MIN_PERMILLE,
        max: 1000,
        words: &[],
        help: "share of the average in the backup (permille, spec: 300 or more)",
    },
    KnobDef {
        knob: Knob::McCpuct,
        name: "mcts.cpuct",
        defaults: &[MCTS_C_PUCT],
        min: 0,
        max: 100_000_000,
        words: &[],
        help: "exploration constant (Q scale: 1000000 = 1.0)",
    },
    KnobDef {
        knob: Knob::McFpu,
        name: "mcts.fpu",
        defaults: &[MCTS_FPU_REDUCTION],
        min: -2_000_000,
        max: 2_000_000,
        words: &[],
        help: "first-play urgency reduction of unvisited children (Q scale)",
    },
    KnobDef {
        knob: Knob::McTreeMult,
        name: "mcts.treemult",
        defaults: &[MCTS_TREE_NODES_PER_ENTRY as i64],
        min: 1,
        max: 64,
        words: &[],
        help: "tree node limit per table entry of the player's memory",
    },
    KnobDef {
        knob: Knob::McRootShare,
        name: "mcts.rootshare",
        defaults: &[MCTS_ROOT_VERIFY_SHARE as i64],
        min: 0,
        max: 1000,
        words: &[],
        help: "pack: share of the move's nodes for the root verification (permille)",
    },
    KnobDef {
        knob: Knob::McShareCap,
        name: "mcts.sharecap",
        defaults: &[MCTS_VERIFY_SHARE_CAP as i64],
        min: 0,
        max: 900,
        words: &[],
        help: "pack: largest share of the tree verification (permille)",
    },
    KnobDef {
        knob: Knob::McRootDepth,
        name: "mcts.rootdepth",
        defaults: &[
            ROOT_VERIFY_DEPTH[0] as i64,
            ROOT_VERIFY_DEPTH[1] as i64,
            ROOT_VERIFY_DEPTH[2] as i64,
            ROOT_VERIFY_DEPTH[3] as i64,
        ],
        min: 0,
        max: 12,
        words: &[],
        help: "pack: depth of the root verification by pack level",
    },
    KnobDef {
        knob: Knob::McLeafWin,
        name: "mcts.leafwin",
        defaults: &[MCTS_LEAF_WINDOW_CP as i64],
        min: 0,
        max: 5000,
        words: &[],
        help: "(W) half-width of a leaf search's window around the parent's value (centipawns, 0: full window)",
    },
    KnobDef {
        knob: Knob::McPrior,
        name: "mcts.prior",
        defaults: &[MCTS_PRIOR_RULE as i64],
        min: 0,
        max: 2,
        words: &[],
        help: "(P) prior rule: 0 rank of the raw prior, 1 plus threat/escape/exchange terms for quiet moves, 2 as 1 without the exchange loss of checks",
    },
    KnobDef {
        knob: Knob::McLeafSee,
        name: "mcts.leafsee",
        defaults: &[MCTS_LEAF_SEE as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "(C) the leaf's quiescence search skips captures that lose material by SEE",
    },
    KnobDef {
        knob: Knob::McLeafDepth,
        name: "mcts.leafdepth",
        defaults: &[MCTS_LEAF_DEPTH as i64],
        min: 0,
        max: 4,
        words: &[],
        help: "(R1) depth of the alpha-beta search that values a new leaf (0: quiescence only)",
    },
    KnobDef {
        knob: Knob::McWiden,
        name: "mcts.widen",
        defaults: &[MCTS_WIDEN_PERMILLE as i64],
        min: 100,
        max: 10_000,
        words: &[],
        help: "width of the progressive widening (permille of the vision's width)",
    },
    KnobDef {
        knob: Knob::McBareKing,
        name: "mcts.bareking",
        defaults: &[MCTS_PRIOR_BARE_KING as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "the bare-king term in the priors of quiet moves (players who know endgame rule 4)",
    },
    KnobDef {
        knob: Knob::McReport,
        name: "mcts.report",
        defaults: &[MCTS_REPORT_TABLE as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "report the score through the fixed table on the referee's scale (decision 5)",
    },
    KnobDef {
        knob: Knob::McQPrior,
        name: "mcts.qprior",
        defaults: &[MCTS_QPRIOR_CHILDREN as i64],
        min: 0,
        max: 256,
        words: &[],
        help: "(P) children of a new position ranked by their quiescence value (0: off; with mcts.expand also initial values)",
    },
    KnobDef {
        knob: Knob::McLeafPly,
        name: "mcts.leafply",
        defaults: &[MCTS_LEAF_PLY as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "(R1) a new leaf is valued by a one-ply search over every move with quiescence (mcts.leafsee applies)",
    },
    KnobDef {
        knob: Knob::KnOrderDepth,
        name: "knowledge.order_depth",
        defaults: &[KN_ORDER_MIN_DEPTH as i64],
        min: 1,
        max: 16,
        words: &[],
        help: "evaluation ordering (stage 3) from this depth on, pack levels 0 and 1",
    },
    KnobDef {
        knob: Knob::KnOrderNodes,
        name: "knowledge.order_nodes",
        defaults: &[KN_ORDER_NODES as i64],
        min: 0,
        max: 1,
        words: &[("all", 0), ("pvall", 1)],
        help: "where stage 3 runs: 0 every position, 1 PV and expected all-positions",
    },
    KnobDef {
        knob: Knob::KnStages,
        name: "knowledge.stages",
        defaults: &[KN_ORDER_STAGES as i64],
        min: 1,
        max: 3,
        words: &[],
        help: "ordering stages at depth 1, pack levels 0 and 1: 3 table move, good captures, then evaluation; 2 no capture stage; 1 every move evaluated first",
    },
    KnobDef {
        knob: Knob::KnStagesDeep,
        name: "knowledge.stages_deep",
        defaults: &[KN_ORDER_STAGES_DEEP as i64],
        min: 1,
        max: 3,
        words: &[],
        help: "ordering stages at depth 2 or more, pack levels 0 and 1 (as knowledge.stages)",
    },
    KnobDef {
        knob: Knob::PlEvalPermille,
        name: "planner.eval_permille",
        defaults: &[PLAN_EVAL_PERMILLE as i64],
        min: 0,
        max: 5000,
        words: &[],
        help: "weight of the own plan term (permille)",
    },
    KnobDef {
        knob: Knob::PlRootBonus,
        name: "planner.root_bonus",
        defaults: &[PLAN_ROOT_BONUS_CP as i64],
        min: 0,
        max: 500,
        words: &[],
        help: "root bonus of a move that fits the plan (centipawns)",
    },
    KnobDef {
        knob: Knob::PlOrder,
        name: "planner.plan_order",
        defaults: &[PLAN_ORDER as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "quiet moves that fit the plan are ordered right behind the killers",
    },
    KnobDef {
        knob: Knob::PlMinSuit,
        name: "planner.min_suit",
        defaults: &[PLAN_MIN_SUIT as i64],
        min: -1000,
        max: 1000,
        words: &[],
        help: "a plan is chosen only with at least this suitability",
    },
    KnobDef {
        knob: Knob::PlKeepBonus,
        name: "planner.keep_bonus",
        defaults: &[PLAN_KEEP_BONUS as i64],
        min: -1000,
        max: 1000,
        words: &[],
        help: "suitability bonus of the current plan at a review",
    },
    KnobDef {
        knob: Knob::PlPeriod,
        name: "planner.period",
        defaults: &[PLAN_PERIOD[0] as i64, PLAN_PERIOD[1] as i64, PLAN_PERIOD[2] as i64, PLAN_PERIOD[3] as i64],
        min: 1,
        max: 64,
        words: &[],
        help: "own moves between plan reviews, by pack level",
    },
    KnobDef {
        knob: Knob::PlBan,
        name: "planner.ban",
        defaults: &[PLAN_BAN_MOVES as i64],
        min: 0,
        max: 64,
        words: &[],
        help: "pack: own moves a plan the check overruled stays banned",
    },
    KnobDef {
        knob: Knob::PlWrongMargin,
        name: "planner.wrong_margin",
        defaults: &[
            PLAN_WRONG_MARGIN_CP[0] as i64,
            PLAN_WRONG_MARGIN_CP[1] as i64,
            PLAN_WRONG_MARGIN_CP[2] as i64,
            PLAN_WRONG_MARGIN_CP[3] as i64,
        ],
        min: 0,
        max: 1000,
        words: &[],
        help: "pack: the check overrules the plan beyond this margin (centipawns), by pack level",
    },
    KnobDef {
        knob: Knob::PlCheckShare,
        name: "planner.check_share",
        defaults: &[
            PLAN_CHECK_SHARE_PERMILLE[0] as i64,
            PLAN_CHECK_SHARE_PERMILLE[1] as i64,
            PLAN_CHECK_SHARE_PERMILLE[2] as i64,
            PLAN_CHECK_SHARE_PERMILLE[3] as i64,
        ],
        min: 0,
        max: 900,
        words: &[],
        help: "pack: share of the allowance for the check search (permille), by pack level",
    },
    KnobDef {
        knob: Knob::PlNarrow,
        name: "planner.narrow",
        defaults: &[PLAN_CHECK_NARROW as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "pack: check only moves where the plan entered the plan search's decision (else every move with a plan)",
    },
    KnobDef {
        knob: Knob::HuBareKing,
        name: "human.bare_king",
        defaults: &[HUM_BARE_KING_TERM as i64],
        min: 0,
        max: 1,
        words: OFF_ON,
        help: "the bare-king term of the cheap score (players who know endgame rule 4)",
    },
];

/// The value of `knob` (its first element): `default` in league builds and
/// whenever the knob is not set.
#[inline(always)]
pub fn value(knob: Knob, default: i64) -> i64 {
    value_at(knob, 0, default)
}

/// Element `index` (a family-pack level, 0..3) of a per-level knob, or the
/// value of a single knob.
#[inline(always)]
pub fn value_at(knob: Knob, index: usize, default: i64) -> i64 {
    #[cfg(feature = "tuning")]
    {
        store::get(knob, index).unwrap_or(default)
    }
    #[cfg(not(feature = "tuning"))]
    {
        let _ = (knob, index);
        default
    }
}

/// The definition of `knob`.
pub fn def(knob: Knob) -> &'static KnobDef {
    &KNOBS[knob as usize]
}

/// One parsed setting: the knob and the value of each of its elements
/// (`None`: unchanged).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Setting {
    pub knob: Knob,
    pub values: [Option<i64>; 4],
}

fn parse_value(d: &KnobDef, text: &str) -> Result<i64, String> {
    let v = match d.words.iter().find(|(w, _)| *w == text) {
        Some(&(_, v)) => v,
        None => text.parse::<i64>().map_err(|_| format!("{}: bad value {text:?}", d.name))?,
    };
    if v < d.min || v > d.max {
        return Err(format!("{}: {v} is outside {}..={}", d.name, d.min, d.max));
    }
    Ok(v)
}

/// Parses one `name=value`, `name=a,b,c,d` or `name[i]=value`.
pub fn parse_setting(item: &str) -> Result<Setting, String> {
    let (key, text) = item.split_once('=').ok_or_else(|| format!("a knob setting is name=value, not {item:?}"))?;
    let (name, index) = match key.split_once('[') {
        Some((name, rest)) => {
            let i = rest
                .strip_suffix(']')
                .and_then(|s| s.parse::<usize>().ok())
                .filter(|&i| i < 4)
                .ok_or_else(|| format!("bad pack level in {item:?} (name[0..3])"))?;
            (name, Some(i))
        }
        None => (key, None),
    };
    let d = KNOBS.iter().find(|d| d.name == name).ok_or_else(|| format!("unknown knob {name:?}"))?;
    let per_level = d.defaults.len() == 4;
    let mut values = [None; 4];
    match index {
        Some(i) => {
            if !per_level {
                return Err(format!("{name} has no pack levels"));
            }
            values[i] = Some(parse_value(d, text)?);
        }
        None => {
            let parts: Vec<&str> = text.split(',').collect();
            if parts.len() == 1 {
                let v = parse_value(d, parts[0])?;
                for slot in values.iter_mut().take(d.defaults.len()) {
                    *slot = Some(v);
                }
            } else if parts.len() == 4 && per_level {
                for (slot, part) in values.iter_mut().zip(&parts) {
                    *slot = Some(parse_value(d, part)?);
                }
            } else {
                return Err(format!("{name} takes {} value(s), got {:?}", d.defaults.len(), text));
            }
        }
    }
    Ok(Setting { knob: d.knob, values })
}

/// Parses a whole specification (settings separated by white space; empty,
/// `default` or `reset`: no setting).
pub fn parse_spec(spec: &str) -> Result<Vec<Setting>, String> {
    let spec = spec.trim();
    if spec.is_empty() || spec == "default" || spec == "reset" {
        return Ok(Vec::new());
    }
    spec.split_whitespace().map(parse_setting).collect()
}

/// The knob list (name, defaults, range, help), one line per knob.
pub fn help_lines() -> Vec<String> {
    KNOBS
        .iter()
        .map(|d| {
            let defaults: Vec<String> = d.defaults.iter().map(|v| v.to_string()).collect();
            format!("{} default {} range {}..{}: {}", d.name, defaults.join(","), d.min, d.max, d.help)
        })
        .collect()
}

/// Run-time store of the knobs (tuning builds only).
#[cfg(feature = "tuning")]
mod store {
    use super::{Knob, KNOB_COUNT};
    use std::sync::atomic::{AtomicI64, Ordering};

    pub const UNSET: i64 = i64::MIN;
    static VALUES: [[AtomicI64; 4]; KNOB_COUNT] = [const { [const { AtomicI64::new(UNSET) }; 4] }; KNOB_COUNT];

    #[inline]
    pub fn get(knob: Knob, index: usize) -> Option<i64> {
        let v = VALUES[knob as usize][index.min(3)].load(Ordering::Relaxed);
        (v != UNSET).then_some(v)
    }

    pub fn put(knob: Knob, index: usize, v: i64) {
        VALUES[knob as usize][index.min(3)].store(v, Ordering::Relaxed);
    }

    pub fn clear() {
        for row in &VALUES {
            for cell in row {
                cell.store(UNSET, Ordering::Relaxed);
            }
        }
    }
}

/// Applies one setting on top of the current knobs (tuning builds only).
#[cfg(feature = "tuning")]
pub fn set(item: &str) -> Result<(), String> {
    let s = parse_setting(item)?;
    put(&s);
    Ok(())
}

#[cfg(feature = "tuning")]
fn put(s: &Setting) {
    for (i, v) in s.values.iter().enumerate() {
        if let Some(v) = *v {
            store::put(s.knob, i, v);
        }
    }
}

/// Every knob back to its league value (tuning builds only).
#[cfg(feature = "tuning")]
pub fn reset() {
    store::clear();
}

/// Replaces all knobs by `spec` (tuning builds only): the whole
/// specification is checked first, and on an error nothing changes.
/// Returns `describe()` of the new state.
#[cfg(feature = "tuning")]
pub fn apply(spec: &str) -> Result<String, String> {
    let settings = parse_spec(spec)?;
    store::clear();
    for s in &settings {
        put(s);
    }
    Ok(describe())
}

/// The knobs that differ from their league values, as a specification
/// (`default` when none does; tuning builds only).
#[cfg(feature = "tuning")]
pub fn describe() -> String {
    let mut out = Vec::new();
    for d in &KNOBS {
        let current: Vec<i64> =
            d.defaults.iter().enumerate().map(|(i, &def)| store::get(d.knob, i).unwrap_or(def)).collect();
        if current.as_slice() != d.defaults {
            let text: Vec<String> = current.iter().map(|v| v.to_string()).collect();
            out.push(format!("{}={}", d.name, text.join(",")));
        }
    }
    if out.is_empty() {
        "default".to_string()
    } else {
        out.join(" ")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn table_is_in_enum_order() {
        for (i, d) in KNOBS.iter().enumerate() {
            assert_eq!(d.knob as usize, i, "{}", d.name);
            assert!(d.defaults.len() == 1 || d.defaults.len() == 4, "{}", d.name);
            for &v in d.defaults {
                assert!(v >= d.min && v <= d.max, "{} default {v} outside its range", d.name);
            }
        }
        let mut names: Vec<&str> = KNOBS.iter().map(|d| d.name).collect();
        names.sort_unstable();
        names.dedup();
        assert_eq!(names.len(), KNOB_COUNT);
    }

    #[test]
    fn parses_the_three_forms() {
        let s = parse_setting("mcts.mix=300").unwrap();
        assert_eq!(s, Setting { knob: Knob::McMix, values: [Some(300), None, None, None] });
        let s = parse_setting("planner.period=6").unwrap();
        assert_eq!(s.values, [Some(6); 4]);
        let s = parse_setting("planner.period=4,5,6,7").unwrap();
        assert_eq!(s.values, [Some(4), Some(5), Some(6), Some(7)]);
        let s = parse_setting("planner.check_share[1]=125").unwrap();
        assert_eq!(s, Setting { knob: Knob::PlCheckShare, values: [None, Some(125), None, None] });
        let s = parse_setting("mcts.count=leafonly").unwrap();
        assert_eq!(s.values[0], Some(1));
        let s = parse_setting("knowledge.order_nodes=pvall").unwrap();
        assert_eq!(s.values[0], Some(1));
    }

    #[test]
    fn refuses_bad_settings() {
        for bad in [
            "mcts.mix=299",
            "mcts.mix=1001",
            "mcts.mix",
            "mcts.mix=x",
            "nope=1",
            "mcts.mix[1]=400",
            "planner.period[4]=3",
            "planner.period=1,2",
            "mcts.mix=1,2,3,4",
            "knowledge.stages=0",
        ] {
            assert!(parse_setting(bad).is_err(), "{bad} was accepted");
        }
        assert!(parse_spec("mcts.mix=400 bad").is_err());
        assert_eq!(parse_spec("  ").unwrap(), Vec::new());
        assert_eq!(parse_spec("default").unwrap(), Vec::new());
    }

    #[test]
    fn league_values_without_settings() {
        // Unset knobs (and every knob of a league build) are the constants.
        assert_eq!(value(Knob::McMix, 777), 777);
        assert_eq!(value_at(Knob::PlPeriod, 3, 2), 2);
    }
}
