//! Search limits and the node-budget clock.
//!
//! League games are played on a NODE budget, not on wall time. With the UCI
//! option `NodeClock=true`, `wtime/btime/winc/binc` count nodes and the
//! engine turns them into a hard per-move node cap. Whenever a node cap
//! applies (from the node clock or from `go nodes N`) the wall clock is not
//! consulted at all, which makes searches reproducible bit for bit.

use std::time::{Duration, Instant};

use crate::types::{Color, Move};

/// Deepest nominal search depth any family may be asked for.
pub const MAX_DEPTH: u32 = 100;

/// Parsed numbers are clamped to this magnitude so that later arithmetic
/// cannot overflow.
pub const MAX_CLOCK_VALUE: i64 = 1_000_000_000_000_000;

/// Safety margin (milliseconds) kept back in wall-clock mode for I/O delays.
pub const MOVE_OVERHEAD_MS: i64 = 30;

/// The parameters of a UCI `go` command, as sent.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct GoParams {
    pub wtime: Option<i64>,
    pub btime: Option<i64>,
    pub winc: Option<i64>,
    pub binc: Option<i64>,
    pub movestogo: Option<i64>,
    pub depth: Option<i64>,
    pub nodes: Option<i64>,
    pub movetime: Option<i64>,
    /// `go mate N`: mate in N moves; searched as a depth limit of 2N plies.
    pub mate: Option<i64>,
    pub infinite: bool,
    pub perft: Option<i64>,
    /// `go searchmoves m1 m2 ...` as written (UCI text, not yet checked).
    pub searchmoves: Option<Vec<String>>,
}

/// What the clock values of a `go` command count.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ClockUnit {
    Milliseconds,
    Nodes,
}

/// The mover's clock as sent by the GUI / match runner. Families may use it
/// for their own allocation, but must never exceed `Limits::node_limit`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ClockInfo {
    pub unit: ClockUnit,
    pub remaining: i64,
    pub increment: i64,
    pub movestogo: Option<i64>,
}

/// Wall-clock budget for one move (never present when a node cap applies).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TimeBudget {
    /// Do not start another iteration after this much time.
    pub soft_ms: u64,
    /// Abort the search at this point.
    pub hard_ms: u64,
}

/// Limits handed to a family for one search.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Limits {
    /// Nominal depth limit, `1..=MAX_DEPTH`.
    pub max_depth: u32,
    /// Hard cap on the number of nodes (positions entered). The reported
    /// node count of the search must not exceed it. `Some(0)` means "answer
    /// without searching".
    pub node_limit: Option<u64>,
    /// Wall-clock budget; always `None` when `node_limit` is set.
    pub time: Option<TimeBudget>,
    /// `go infinite`: the UCI layer holds `bestmove` back until `stop`.
    pub infinite: bool,
    /// The mover's raw clock, when the `go` command carried one.
    pub clock: Option<ClockInfo>,
    /// `go searchmoves`: only these root moves may be played (`None`: all
    /// legal moves). The UCI layer keeps only legal moves and leaves this
    /// `None` when none is left.
    pub searchmoves: Option<Vec<Move>>,
}

impl Limits {
    /// No limit at all except the maximum depth.
    pub fn unlimited() -> Limits {
        Limits {
            max_depth: MAX_DEPTH,
            node_limit: None,
            time: None,
            infinite: false,
            clock: None,
            searchmoves: None,
        }
    }

    pub fn nodes(n: u64) -> Limits {
        Limits {
            node_limit: Some(n),
            ..Limits::unlimited()
        }
    }

    pub fn depth(d: u32) -> Limits {
        Limits {
            max_depth: d.clamp(1, MAX_DEPTH),
            ..Limits::unlimited()
        }
    }

}

/// A `go` command turned into search limits, plus remarks about parameters
/// that were reinterpreted; the UCI layer prints them as `info string` lines.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GoPlan {
    pub limits: Limits,
    pub notes: Vec<String>,
}

/// Baseline node-clock allocation: `remaining/30 + inc*3/4`, clamped to
/// `[1, remaining]`. With nothing left (`remaining <= 0`) the allowance is 0,
/// i.e. the engine must answer without searching.
pub fn node_allowance(remaining: i64, increment: i64) -> u64 {
    if remaining <= 0 {
        return 0;
    }
    let inc = increment.max(0) as i128;
    let rem = remaining as i128;
    let raw = rem / 30 + inc * 3 / 4;
    raw.clamp(1, rem) as u64
}

/// Conventional wall-clock allocation: about `remaining/30 + inc/2`
/// (`remaining/(movestogo+1)` when fewer than 30 moves are left to the time
/// control), never more than what is left minus a safety margin.
pub fn allocate_time(remaining_ms: i64, increment_ms: i64, movestogo: Option<i64>) -> TimeBudget {
    let rem = remaining_ms.clamp(0, MAX_CLOCK_VALUE);
    let inc = increment_ms.clamp(0, MAX_CLOCK_VALUE);
    let safe = (rem - MOVE_OVERHEAD_MS).max(1);
    let divisor = match movestogo {
        Some(m) if m >= 1 => (m + 1).min(30),
        _ => 30,
    };
    let target = (rem / divisor + inc / 2).clamp(1, safe);
    TimeBudget {
        soft_ms: ((target + 1) / 2) as u64,
        hard_ms: target as u64,
    }
}

/// Turns a `go` command into search limits for the side to move.
///
/// Precedence: a node cap (`go nodes`, or the node clock) switches every
/// wall-clock limit off; otherwise `movetime` beats the clock. `mate N` is
/// searched as a depth limit of 2N plies.
///
/// A `go` never runs without a bound by accident. Only `go infinite` and,
/// in wall-clock mode, a `go` without any limit (UCI: search until `stop`)
/// run until stopped:
/// * node clock on: a `go` with neither `nodes`, the mover's own clock,
///   `depth`/`mate` nor `infinite` gets a node budget of 0, i.e. the engine
///   answers at once without searching (a match runner that sent the wrong
///   clock fails fast instead of hanging, and nothing is searched outside a
///   budget);
/// * node clock off: clock parameters that do not include the mover's own
///   time are read as an empty clock, which gives the minimal time budget.
pub fn plan_go(go: &GoParams, side: Color, node_clock: bool) -> GoPlan {
    plan_go_with(go, side, node_clock, &node_allowance)
}

/// `plan_go` with the node-clock allowance rule of the active family:
/// `allowance(remaining, increment)` is the hard node cap of one move. It
/// must be a pure function and must never exceed `remaining` (the result is
/// clamped to `0..=remaining` here in any case).
pub fn plan_go_with(
    go: &GoParams,
    side: Color,
    node_clock: bool,
    allowance: &dyn Fn(i64, i64) -> u64,
) -> GoPlan {
    let mut notes = Vec::new();
    let (remaining, increment) = match side {
        Color::White => (go.wtime, go.winc),
        Color::Black => (go.btime, go.binc),
    };
    let increment = increment.unwrap_or(0);

    let mut max_depth = match go.depth {
        Some(d) => d.clamp(1, MAX_DEPTH as i64) as u32,
        None => MAX_DEPTH,
    };
    if let Some(n) = go.mate {
        let plies = n.clamp(1, MAX_DEPTH as i64 / 2) as u32 * 2;
        max_depth = max_depth.min(plies);
        notes.push(format!("go: mate {n} is searched as depth {plies}"));
    }
    let depth_bound = go.depth.is_some() || go.mate.is_some();

    let mut node_limit: Option<u64> = go.nodes.map(|n| n.max(0) as u64);
    let mut clock = None;
    if let Some(rem) = remaining {
        clock = Some(ClockInfo {
            unit: if node_clock { ClockUnit::Nodes } else { ClockUnit::Milliseconds },
            remaining: rem,
            increment,
            movestogo: go.movestogo,
        });
        if node_clock {
            let allowance = allowance(rem, increment).min(rem.max(0) as u64);
            node_limit = Some(match node_limit {
                Some(n) => n.min(allowance),
                None => allowance,
            });
        }
    }

    if node_clock {
        if go.movetime.is_some() {
            notes.push("go: movetime is ignored while NodeClock is on".to_string());
        }
        if node_limit.is_none() && !depth_bound && !go.infinite {
            node_limit = Some(0);
            notes.push(
                "go: no node budget for the side to move while NodeClock is on; \
                 answering without search"
                    .to_string(),
            );
        }
    }

    let any_clock_parameter = go.wtime.is_some()
        || go.btime.is_some()
        || go.winc.is_some()
        || go.binc.is_some()
        || go.movestogo.is_some();
    let time = if node_limit.is_some() || node_clock {
        None
    } else if let Some(mt) = go.movetime {
        let t = (mt - MOVE_OVERHEAD_MS.min(mt / 2)).max(1) as u64;
        Some(TimeBudget { soft_ms: t, hard_ms: t })
    } else if let Some(rem) = remaining {
        Some(allocate_time(rem, increment, go.movestogo))
    } else if any_clock_parameter && !depth_bound && !go.infinite {
        notes.push(
            "go: no clock for the side to move; using the minimal time budget".to_string(),
        );
        Some(allocate_time(0, increment, go.movestogo))
    } else {
        None
    };

    GoPlan {
        limits: Limits {
            max_depth,
            node_limit,
            time,
            infinite: go.infinite,
            clock,
            searchmoves: None,
        },
        notes,
    }
}

/// `plan_go` without the remarks.
pub fn limits_from_go(go: &GoParams, side: Color, node_clock: bool) -> Limits {
    plan_go(go, side, node_clock).limits
}

/// Wall-clock deadline helper for families. Construct it only from
/// `Limits::time`; under a node cap that is `None` and no clock is read.
#[derive(Clone, Copy, Debug)]
pub struct Deadline {
    start: Instant,
    soft: Duration,
    hard: Duration,
}

impl Deadline {
    pub fn start(budget: &TimeBudget) -> Deadline {
        Deadline {
            start: Instant::now(),
            soft: Duration::from_millis(budget.soft_ms),
            hard: Duration::from_millis(budget.hard_ms),
        }
    }

    pub fn from_limits(limits: &Limits) -> Option<Deadline> {
        if limits.node_limit.is_some() {
            return None;
        }
        limits.time.as_ref().map(Deadline::start)
    }

    pub fn soft_expired(&self) -> bool {
        self.start.elapsed() >= self.soft
    }

    pub fn hard_expired(&self) -> bool {
        self.start.elapsed() >= self.hard
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn node_allowance_rule() {
        assert_eq!(node_allowance(3000, 0), 100);
        assert_eq!(node_allowance(3000, 100), 175);
        assert_eq!(node_allowance(29, 0), 1); // clamped up to 1
        assert_eq!(node_allowance(1, 0), 1);
        assert_eq!(node_allowance(10, 1000), 10); // clamped down to remaining
        assert_eq!(node_allowance(0, 1000), 0);
        assert_eq!(node_allowance(-5, 0), 0);
        assert_eq!(node_allowance(3000, -50), 100); // negative increment ignored
        // Extreme values must not overflow.
        assert_eq!(node_allowance(100, i64::MAX), 100);
        let big = i64::MAX as i128;
        assert_eq!(node_allowance(i64::MAX, i64::MAX) as i128, big / 30 + big * 3 / 4);
    }

    #[test]
    fn node_clock_limits_ignore_wall_time() {
        let go = GoParams {
            wtime: Some(60_000),
            btime: Some(30_000),
            winc: Some(400),
            binc: Some(0),
            movetime: Some(5),
            ..GoParams::default()
        };
        let w = limits_from_go(&go, Color::White, true);
        assert_eq!(w.node_limit, Some(60_000 / 30 + 300));
        assert_eq!(w.time, None);
        let b = limits_from_go(&go, Color::Black, true);
        assert_eq!(b.node_limit, Some(1000));
        assert_eq!(b.clock.map(|c| c.unit), Some(ClockUnit::Nodes));
    }

    #[test]
    fn go_nodes_combines_with_node_clock() {
        let go = GoParams {
            wtime: Some(60_000),
            nodes: Some(500),
            ..GoParams::default()
        };
        assert_eq!(limits_from_go(&go, Color::White, true).node_limit, Some(500));
        // Without the node clock, `nodes` switches the wall clock off.
        let l = limits_from_go(&go, Color::White, false);
        assert_eq!(l.node_limit, Some(500));
        assert_eq!(l.time, None);
    }

    #[test]
    fn wall_clock_allocation() {
        let t = allocate_time(60_000, 1000, None);
        assert_eq!(t.hard_ms, 2500);
        assert!(t.soft_ms <= t.hard_ms);
        // Never more than what is left minus the safety margin.
        assert_eq!(allocate_time(40, 10_000, None).hard_ms, 10);
        assert_eq!(allocate_time(5, 0, None).hard_ms, 1);
        assert_eq!(allocate_time(-100, 0, None).hard_ms, 1);
        assert_eq!(allocate_time(10_000, 0, Some(1)).hard_ms, 5000);
        let go = GoParams {
            wtime: Some(60_000),
            btime: Some(60_000),
            ..GoParams::default()
        };
        let l = limits_from_go(&go, Color::Black, false);
        assert_eq!(l.node_limit, None);
        assert_eq!(l.time.map(|t| t.hard_ms), Some(2000));
    }

    #[test]
    fn node_clock_never_searches_without_a_bound() {
        // No clock for the mover, no nodes, no depth, not infinite: budget 0.
        let cases = [
            GoParams::default(),
            GoParams { movetime: Some(50), ..GoParams::default() },
            GoParams { btime: Some(5000), binc: Some(10), ..GoParams::default() },
            GoParams { winc: Some(100), movestogo: Some(3), ..GoParams::default() },
        ];
        for go in &cases {
            let plan = plan_go(go, Color::White, true);
            assert_eq!(plan.limits.node_limit, Some(0), "{go:?}");
            assert_eq!(plan.limits.time, None);
            assert!(plan.notes.iter().any(|n| n.contains("no node budget")), "{go:?}");
        }
        // The same clock is a real budget for the side it belongs to.
        let go = GoParams { btime: Some(5000), binc: Some(10), ..GoParams::default() };
        let plan = plan_go(&go, Color::Black, true);
        assert_eq!(plan.limits.node_limit, Some(5000 / 30 + 7));
        assert!(plan.notes.is_empty());
        // Explicit bounds stay what they are: depth, mate, infinite.
        let go = GoParams { depth: Some(3), btime: Some(5000), ..GoParams::default() };
        let plan = plan_go(&go, Color::White, true);
        assert_eq!((plan.limits.node_limit, plan.limits.max_depth), (None, 3));
        assert!(plan.notes.is_empty());
        let go = GoParams { infinite: true, ..GoParams::default() };
        let plan = plan_go(&go, Color::White, true);
        assert_eq!(plan.limits.node_limit, None);
        assert!(plan.limits.infinite && plan.notes.is_empty());
        let go = GoParams { mate: Some(2), ..GoParams::default() };
        let plan = plan_go(&go, Color::White, true);
        assert_eq!((plan.limits.node_limit, plan.limits.max_depth), (None, 4));
    }

    #[test]
    fn wall_clock_without_the_movers_time_gets_the_minimal_budget() {
        let cases = [
            GoParams { btime: Some(1000), binc: Some(10), ..GoParams::default() },
            GoParams { btime: Some(1000), movestogo: Some(10), ..GoParams::default() },
            GoParams { winc: Some(5000), ..GoParams::default() },
            GoParams { movestogo: Some(1), ..GoParams::default() },
        ];
        for go in &cases {
            let plan = plan_go(go, Color::White, false);
            assert_eq!(plan.limits.node_limit, None, "{go:?}");
            assert_eq!(plan.limits.time.map(|t| t.hard_ms), Some(1), "{go:?}");
            assert!(plan.notes.iter().any(|n| n.contains("no clock for the side to move")));
        }
        // A `go` without any limit is the UCI "search until stop".
        let plan = plan_go(&GoParams::default(), Color::White, false);
        assert_eq!((plan.limits.node_limit, plan.limits.time), (None, None));
        assert!(plan.notes.is_empty());
        // Depth or infinite alone are not given a time budget either.
        let go = GoParams { depth: Some(4), btime: Some(1000), ..GoParams::default() };
        assert_eq!(plan_go(&go, Color::White, false).limits.time, None);
        let go = GoParams { infinite: true, btime: Some(1000), ..GoParams::default() };
        assert_eq!(plan_go(&go, Color::White, false).limits.time, None);
    }

    #[test]
    fn mate_is_a_depth_limit() {
        let go = GoParams { mate: Some(3), ..GoParams::default() };
        let plan = plan_go(&go, Color::White, false);
        assert_eq!(plan.limits.max_depth, 6);
        assert_eq!(plan.notes, vec!["go: mate 3 is searched as depth 6".to_string()]);
        // The smaller of depth and mate wins; nonsense values are clamped.
        let go = GoParams { mate: Some(3), depth: Some(2), ..GoParams::default() };
        assert_eq!(plan_go(&go, Color::White, false).limits.max_depth, 2);
        let go = GoParams { mate: Some(-7), ..GoParams::default() };
        assert_eq!(plan_go(&go, Color::White, false).limits.max_depth, 2);
        let go = GoParams { mate: Some(i64::MAX), ..GoParams::default() };
        assert_eq!(plan_go(&go, Color::White, false).limits.max_depth, MAX_DEPTH);
    }

    #[test]
    fn depth_is_clamped() {
        let go = GoParams {
            depth: Some(1_000_000),
            ..GoParams::default()
        };
        assert_eq!(limits_from_go(&go, Color::White, false).max_depth, MAX_DEPTH);
        let go = GoParams {
            depth: Some(-3),
            ..GoParams::default()
        };
        assert_eq!(limits_from_go(&go, Color::White, false).max_depth, 1);
    }
}
