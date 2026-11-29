//! The deterministic "noise" of a player (lack of focus, loss of composure).
//! Shared by every family (moved here from `alphabeta::noise`, which
//! re-exports it).
//!
//! Noise is not random at run time: it is a pure function of the game seed
//! (UCI option `Seed`), the player's colour and the Zobrist key of the
//! position it is added to. The same player therefore misjudges the same
//! position in the same way every time it meets it in a game (which keeps
//! the transposition table consistent), and a game can be replayed bit for
//! bit. Integers only.
//!
//! Two kinds of noise exist:
//! * evaluation noise is added to every static evaluation;
//! * root noise is added to the score of every root move (keyed by the
//!   position after the move). One root move in sixteen suffers a "lapse":
//!   its noise is twice as large.
//!
//! Both have a triangular distribution over `-amplitude..=amplitude`.

use crate::rng::splitmix64_step;
use crate::types::Color;

const EVAL_SALT: u64 = 0x5EED_0E7A_1D0C_A11A;
const ROOT_SALT: u64 = 0x0B5E_55ED_C0FF_EE11;
/// A root lapse multiplies the noise by this.
pub const LAPSE_FACTOR: i32 = 2;
/// One root move in `LAPSE_ONE_IN` suffers a lapse.
pub const LAPSE_ONE_IN: u64 = 16;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Noise {
    eval_salt: u64,
    root_salt: u64,
    eval_amp: i32,
    root_amp: i32,
}

/// Triangular value in `-amp..=amp` from 32 hash bits.
#[inline(always)]
fn triangular(hash: u64, amp: i32) -> i32 {
    let a = (hash & 0xFFFF) as i64;
    let b = ((hash >> 16) & 0xFFFF) as i64;
    ((a + b - 0xFFFF) * amp as i64 / 0xFFFF) as i32
}

impl Noise {
    /// No noise at all (the referee, the book search, focus 20).
    pub const SILENT: Noise = Noise { eval_salt: 0, root_salt: 0, eval_amp: 0, root_amp: 0 };

    /// The noise of the player of `colour` in the game with `seed`.
    /// Amplitudes are in centipawns; negative values count as 0.
    pub fn new(seed: u64, colour: Color, eval_amp: i32, root_amp: i32) -> Noise {
        let who = seed ^ (0xC010_0000_0000_0001u64).wrapping_mul(colour.index() as u64 + 1);
        Noise {
            eval_salt: splitmix64_step(who ^ EVAL_SALT).1,
            root_salt: splitmix64_step(who ^ ROOT_SALT).1,
            eval_amp: eval_amp.clamp(0, 10_000),
            root_amp: root_amp.clamp(0, 10_000),
        }
    }

    #[inline(always)]
    pub fn eval_amp(&self) -> i32 {
        self.eval_amp
    }

    #[inline(always)]
    pub fn root_amp(&self) -> i32 {
        self.root_amp
    }

    pub fn is_silent(&self) -> bool {
        self.eval_amp == 0 && self.root_amp == 0
    }

    /// Noise added to the static evaluation of the position with `key`.
    #[inline]
    pub fn eval(&self, key: u64) -> i32 {
        if self.eval_amp == 0 {
            return 0;
        }
        triangular(splitmix64_step(key ^ self.eval_salt).1, self.eval_amp)
    }

    /// Noise added to the score of the root move that leads to the position
    /// with `key`.
    pub fn root(&self, key: u64) -> i32 {
        if self.root_amp == 0 {
            return 0;
        }
        let h = splitmix64_step(key ^ self.root_salt).1;
        let base = triangular(h, self.root_amp);
        if (h >> 32).is_multiple_of(LAPSE_ONE_IN) {
            base * LAPSE_FACTOR
        } else {
            base
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::rng::SplitMix64;

    #[test]
    fn silent_noise_is_zero() {
        let mut rng = SplitMix64::new(1);
        for _ in 0..1000 {
            let k = rng.next_u64();
            assert_eq!(Noise::SILENT.eval(k), 0);
            assert_eq!(Noise::SILENT.root(k), 0);
        }
        assert!(Noise::SILENT.is_silent());
        assert!(Noise::new(7, Color::White, 0, 0).is_silent());
        assert!(Noise::new(7, Color::White, -5, -5).is_silent());
    }

    #[test]
    fn noise_is_a_function_of_seed_colour_and_key() {
        let a = Noise::new(42, Color::White, 50, 50);
        let b = Noise::new(42, Color::White, 50, 50);
        let other_seed = Noise::new(43, Color::White, 50, 50);
        let other_colour = Noise::new(42, Color::Black, 50, 50);
        let mut rng = SplitMix64::new(9);
        let (mut diff_seed, mut diff_colour, mut diff_kind) = (0, 0, 0);
        for _ in 0..2000 {
            let k = rng.next_u64();
            assert_eq!(a.eval(k), b.eval(k));
            assert_eq!(a.root(k), b.root(k));
            diff_seed += (a.eval(k) != other_seed.eval(k)) as u32;
            diff_colour += (a.eval(k) != other_colour.eval(k)) as u32;
            diff_kind += (a.eval(k) != a.root(k)) as u32;
        }
        assert!(diff_seed > 1800 && diff_colour > 1800 && diff_kind > 1800);
    }

    #[test]
    fn distribution_is_bounded_centred_and_scales() {
        let mut rng = SplitMix64::new(3);
        for amp in [1, 7, 30, 70, 400] {
            let n = Noise::new(11, Color::Black, amp, amp);
            let (mut sum, mut min, mut max, mut lapses) = (0i64, 0i32, 0i32, 0u32);
            let count = 40_000;
            for _ in 0..count {
                let k = rng.next_u64();
                let e = n.eval(k);
                assert!(e.abs() <= amp, "eval noise {e} beyond {amp}");
                sum += e as i64;
                min = min.min(e);
                max = max.max(e);
                let r = n.root(k);
                assert!(r.abs() <= amp * LAPSE_FACTOR);
                lapses += (r.abs() > amp) as u32;
            }
            // Mean near zero, the tails are reached, lapses are rare.
            assert!(sum.abs() < count as i64 * amp as i64 / 50 + count as i64 / 2, "amp {amp}: sum {sum}");
            if amp >= 30 {
                assert!(min < -amp * 8 / 10 && max > amp * 8 / 10, "amp {amp}: {min}..{max}");
                assert!(lapses > 0 && lapses < count / LAPSE_ONE_IN as u32);
            }
        }
    }
}
