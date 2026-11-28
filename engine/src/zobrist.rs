//! Zobrist hashing constants.
//!
//! The constants come from a fixed-seed SplitMix64 generator evaluated at
//! compile time, so they are identical on every platform and build.

use crate::rng::splitmix64_step;

pub struct Zobrist {
    /// `piece[piece code][square]`
    pub piece: [[u64; 64]; 12],
    /// XOR-ed in when Black is to move.
    pub side: u64,
    /// Indexed by the 4-bit castling-rights mask.
    pub castling: [u64; 16],
    /// Indexed by the file of the en-passant square. Only part of the key
    /// when a legal en-passant capture exists.
    pub ep_file: [u64; 8],
}

const ZOBRIST_SEED: u64 = 0x43_45_43_5F_32_30_32_36; // "CEC_2026"

const fn generate() -> Zobrist {
    let mut state = ZOBRIST_SEED;
    let mut z = Zobrist {
        piece: [[0; 64]; 12],
        side: 0,
        castling: [0; 16],
        ep_file: [0; 8],
    };
    let mut p = 0;
    while p < 12 {
        let mut s = 0;
        while s < 64 {
            let (ns, v) = splitmix64_step(state);
            state = ns;
            z.piece[p][s] = v;
            s += 1;
        }
        p += 1;
    }
    let (ns, v) = splitmix64_step(state);
    state = ns;
    z.side = v;
    // castling[0] stays 0 so that "no rights" contributes nothing.
    let mut c = 1;
    while c < 16 {
        let (ns, v) = splitmix64_step(state);
        state = ns;
        z.castling[c] = v;
        c += 1;
    }
    let mut f = 0;
    while f < 8 {
        let (ns, v) = splitmix64_step(state);
        state = ns;
        z.ep_file[f] = v;
        f += 1;
    }
    z
}

pub static ZOBRIST: Zobrist = generate();

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn constants_are_distinct_and_stable() {
        let mut all: Vec<u64> = Vec::new();
        for p in 0..12 {
            all.extend_from_slice(&ZOBRIST.piece[p]);
        }
        all.push(ZOBRIST.side);
        all.extend_from_slice(&ZOBRIST.castling[1..]);
        all.extend_from_slice(&ZOBRIST.ep_file);
        let n = all.len();
        all.sort_unstable();
        all.dedup();
        assert_eq!(all.len(), n);
        assert!(!all.contains(&0));
        assert_eq!(ZOBRIST.castling[0], 0);
        // Pin the generator: a change here changes every hash key.
        let (_, first) = splitmix64_step(ZOBRIST_SEED);
        assert_eq!(ZOBRIST.piece[0][0], first);
    }
}
