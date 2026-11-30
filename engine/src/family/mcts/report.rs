//! The reported score on the referee's scale (reports/m3-decisions.md,
//! decision 5 (a); docs/m3-families.md 7.8).
//!
//! The MCTS family judges moves on the Q scale and reports a smaller
//! centipawn score than the referee would give the same position (an
//! average with exploration samples, the knee of the scale). The runner's
//! adjudication and the player's own thresholds (mental pressure, the
//! personality choice's score limit) read the reported score in pawns, so
//! the family reports `report_cp(cp)`: a fixed, increasing, piecewise
//! linear map fitted to the referee (`REPORT_TABLE`, written by
//! `tools/gen_mcts_report_table.py`; strictly increasing below the clamp at
//! `EVAL_LIMIT`, which inputs from about 19,355 cp on reach). The move is
//! chosen exactly as before (the map keeps the order of the scores); only
//! the number changes.
//!
//! Exact values do not go through the map: mates are reported as mates,
//! and a root move that ends the game in a draw by the rules is reported
//! with the draw value (`DrawScore`, contempt included) like in every other
//! family (`search::MctsSearch::root_reported`).
//!
//! ```text
//! report_cp(x) = -report_cp(-x)                                  x < 0
//!              = y_i + (x - x_i) * (y_{i+1} - y_i) / (x_{i+1} - x_i)  x_i <= x < x_{i+1}
//!              = y_n + (x - x_n)                                  x >= x_n (slope 1)
//! ```
//!
//! within `±EVAL_LIMIT`. Beyond the last knot the fit has too few
//! positions (the referee's scores flatten out there), so the map goes on
//! with slope 1 instead of the last segment's. Integer arithmetic only.

use crate::eval::EVAL_LIMIT;

// BEGIN GENERATED REPORT TABLE (tools/gen_mcts_report_table.py)
/// Knots (MCTS score, referee score) in centipawns; 790 positions, MCTS at 120000 nodes, referee at 240000 nodes.
#[rustfmt::skip]
pub const REPORT_TABLE: [(i32, i32); 17] = [
    (0, 0), (10, 4), (28, 20), (51, 54), (69, 78), (90, 109),
    (113, 131), (144, 161), (181, 231), (224, 289), (277, 378), (333, 438),
    (390, 475), (481, 707), (562, 755), (655, 997), (798, 1443),
];
// END GENERATED REPORT TABLE

/// The reported score of an MCTS centipawn score `cp` (see the module
/// documentation).
pub fn report_cp(cp: i32) -> i32 {
    if cp < 0 {
        return -report_cp(cp.saturating_neg());
    }
    let t = &REPORT_TABLE;
    let x = cp as i64;
    let last = t[t.len() - 1];
    let y = match (0..t.len() - 1).find(|&k| x < t[k + 1].0 as i64) {
        Some(i) => {
            let (x0, y0) = (t[i].0 as i64, t[i].1 as i64);
            let (x1, y1) = (t[i + 1].0 as i64, t[i + 1].1 as i64);
            y0 + (x - x0) * (y1 - y0) / (x1 - x0)
        }
        None => last.1 as i64 + (x - last.0 as i64),
    };
    y.clamp(0, EVAL_LIMIT as i64) as i32
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn table_is_strictly_increasing_from_zero() {
        assert_eq!(REPORT_TABLE[0], (0, 0));
        for w in REPORT_TABLE.windows(2) {
            assert!(w[1].0 > w[0].0 && w[1].1 > w[0].1, "{:?}", w);
        }
        for &(x, y) in &REPORT_TABLE {
            assert!((0..=EVAL_LIMIT).contains(&x) && (0..=EVAL_LIMIT).contains(&y));
        }
    }

    #[test]
    fn report_is_odd_monotone_and_bounded() {
        assert_eq!(report_cp(0), 0);
        let mut last = report_cp(-EVAL_LIMIT);
        for cp in -EVAL_LIMIT + 1..=EVAL_LIMIT {
            let r = report_cp(cp);
            assert!(r >= last, "not monotone at {cp}");
            assert_eq!(r, -report_cp(-cp));
            assert!(r.abs() <= EVAL_LIMIT);
            last = r;
        }
        for &(x, y) in &REPORT_TABLE {
            assert_eq!(report_cp(x), y.min(EVAL_LIMIT));
        }
    }
}
