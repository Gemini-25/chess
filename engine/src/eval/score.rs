//! A pair of middlegame / endgame values (centipawns, integers only).

use std::ops::{Add, AddAssign, Mul, Neg, Sub, SubAssign};

/// Middlegame and endgame value of one evaluation term. The two halves are
/// blended by the game phase at the very end of the evaluation.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub struct Score {
    pub mg: i32,
    pub eg: i32,
}

/// Shorthand constructor usable in constants: `s(10, 20)`.
#[inline(always)]
pub const fn s(mg: i32, eg: i32) -> Score {
    Score { mg, eg }
}

impl Score {
    pub const ZERO: Score = Score { mg: 0, eg: 0 };

    /// Multiplies both halves by `permille / 1000`, truncating toward zero
    /// (truncation is odd-symmetric, which keeps the evaluation colour
    /// symmetric).
    #[inline(always)]
    pub const fn permille(self, permille: i32) -> Score {
        Score {
            mg: self.mg * permille / 1000,
            eg: self.eg * permille / 1000,
        }
    }
}

impl Add for Score {
    type Output = Score;
    #[inline(always)]
    fn add(self, o: Score) -> Score {
        Score { mg: self.mg + o.mg, eg: self.eg + o.eg }
    }
}

impl Sub for Score {
    type Output = Score;
    #[inline(always)]
    fn sub(self, o: Score) -> Score {
        Score { mg: self.mg - o.mg, eg: self.eg - o.eg }
    }
}

impl AddAssign for Score {
    #[inline(always)]
    fn add_assign(&mut self, o: Score) {
        self.mg += o.mg;
        self.eg += o.eg;
    }
}

impl SubAssign for Score {
    #[inline(always)]
    fn sub_assign(&mut self, o: Score) {
        self.mg -= o.mg;
        self.eg -= o.eg;
    }
}

impl Neg for Score {
    type Output = Score;
    #[inline(always)]
    fn neg(self) -> Score {
        Score { mg: -self.mg, eg: -self.eg }
    }
}

impl Mul<i32> for Score {
    type Output = Score;
    #[inline(always)]
    fn mul(self, k: i32) -> Score {
        Score { mg: self.mg * k, eg: self.eg * k }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn arithmetic() {
        let a = s(10, -20);
        let b = s(3, 4);
        assert_eq!(a + b, s(13, -16));
        assert_eq!(a - b, s(7, -24));
        assert_eq!(-a, s(-10, 20));
        assert_eq!(a * 3, s(30, -60));
        let mut c = a;
        c += b;
        c -= s(1, 1);
        assert_eq!(c, s(12, -17));
    }

    #[test]
    fn permille_is_odd_symmetric() {
        for v in [-1999, -1001, -999, -1, 0, 1, 999, 1001, 1999] {
            for w in [0, 1, 333, 500, 999, 1000, 1500] {
                assert_eq!(s(v, -v).permille(w), -(s(-v, v).permille(w)));
            }
        }
        assert_eq!(s(7, -7).permille(500), s(3, -3));
    }
}
