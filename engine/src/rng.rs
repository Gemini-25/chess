//! Small deterministic pseudo random number generator (SplitMix64).
//!
//! This is the only source of randomness in the engine. Families must derive
//! every random decision from a generator seeded with the UCI `Seed` option so
//! that games are reproducible bit for bit. Integer arithmetic only.

#[derive(Clone, Debug)]
pub struct SplitMix64 {
    state: u64,
}

/// One SplitMix64 step usable in `const` context: returns (new state, output).
pub const fn splitmix64_step(state: u64) -> (u64, u64) {
    let s = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut z = s;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    (s, z ^ (z >> 31))
}

impl SplitMix64 {
    pub const fn new(seed: u64) -> SplitMix64 {
        SplitMix64 { state: seed }
    }

    #[inline]
    pub fn next_u64(&mut self) -> u64 {
        let (s, out) = splitmix64_step(self.state);
        self.state = s;
        out
    }

    /// Uniform-ish value in `0..n` (multiply-high reduction; 0 when `n == 0`).
    #[inline]
    pub fn below(&mut self, n: u64) -> u64 {
        if n == 0 {
            return 0;
        }
        (((self.next_u64() as u128) * (n as u128)) >> 64) as u64
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn known_sequence() {
        // Reference values of SplitMix64 with seed 0.
        let mut r = SplitMix64::new(0);
        assert_eq!(r.next_u64(), 0xE220_A839_7B1D_CDAF);
        assert_eq!(r.next_u64(), 0x6E78_9E6A_A1B9_65F4);
        assert_eq!(r.next_u64(), 0x06C4_5D18_8009_454F);
    }

    #[test]
    fn below_is_in_range() {
        let mut r = SplitMix64::new(42);
        for n in [1u64, 2, 3, 10, 1000, u64::MAX] {
            for _ in 0..100 {
                assert!(r.below(n) < n);
            }
        }
        assert_eq!(r.below(0), 0);
    }
}
