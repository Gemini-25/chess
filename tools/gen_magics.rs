//! Development tool: searches magic multipliers for rook and bishop attacks
//! and prints them as Rust arrays for `engine/src/attacks.rs`.
//!
//! The engine itself never searches for magics at run time; it only uses the
//! constants printed by this program (and verifies them when the attack
//! tables are built). Build and run:
//!
//!     rustc -O tools/gen_magics.rs -o /tmp/gen_magics && /tmp/gen_magics

struct SplitMix64(u64);

impl SplitMix64 {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }
}

const ROOK_DIRS: [(i32, i32); 4] = [(1, 0), (-1, 0), (0, 1), (0, -1)];
const BISHOP_DIRS: [(i32, i32); 4] = [(1, 1), (1, -1), (-1, 1), (-1, -1)];

fn slide(sq: usize, occ: u64, dirs: &[(i32, i32); 4]) -> u64 {
    let mut out = 0u64;
    for &(df, dr) in dirs {
        let mut f = (sq % 8) as i32 + df;
        let mut r = (sq / 8) as i32 + dr;
        while (0..8).contains(&f) && (0..8).contains(&r) {
            let b = 1u64 << (r * 8 + f);
            out |= b;
            if occ & b != 0 {
                break;
            }
            f += df;
            r += dr;
        }
    }
    out
}

fn relevant_mask(sq: usize, dirs: &[(i32, i32); 4]) -> u64 {
    let mut out = 0u64;
    for &(df, dr) in dirs {
        let mut f = (sq % 8) as i32 + df;
        let mut r = (sq / 8) as i32 + dr;
        while (0..8).contains(&(f + df)) && (0..8).contains(&(r + dr)) {
            out |= 1u64 << (r * 8 + f);
            f += df;
            r += dr;
        }
    }
    out
}

fn find(sq: usize, dirs: &[(i32, i32); 4], rng: &mut SplitMix64) -> u64 {
    let mask = relevant_mask(sq, dirs);
    let bits = mask.count_ones();
    let size = 1usize << bits;
    let mut occs = Vec::with_capacity(size);
    let mut atts = Vec::with_capacity(size);
    let mut sub = 0u64;
    loop {
        occs.push(sub);
        atts.push(slide(sq, sub, dirs));
        sub = sub.wrapping_sub(mask) & mask;
        if sub == 0 {
            break;
        }
    }
    let mut used = vec![u64::MAX; size];
    loop {
        let magic = rng.next() & rng.next() & rng.next();
        if (mask.wrapping_mul(magic) >> 56).count_ones() < 6 {
            continue;
        }
        for u in used.iter_mut() {
            *u = u64::MAX;
        }
        let mut ok = true;
        for i in 0..size {
            let idx = (occs[i].wrapping_mul(magic) >> (64 - bits)) as usize;
            if used[idx] == u64::MAX {
                used[idx] = atts[i];
            } else if used[idx] != atts[i] {
                ok = false;
                break;
            }
        }
        if ok {
            return magic;
        }
    }
}

fn print_table(name: &str, dirs: &[(i32, i32); 4], rng: &mut SplitMix64) {
    println!("pub const {}: [u64; 64] = [", name);
    for sq in 0..64 {
        let m = find(sq, dirs, rng);
        if sq % 4 == 0 {
            print!("   ");
        }
        print!(" 0x{:016X},", m);
        if sq % 4 == 3 {
            println!();
        }
    }
    println!("];");
}

fn main() {
    let mut rng = SplitMix64(0x00C0_FFEE_2026_1129);
    print_table("ROOK_MAGICS", &ROOK_DIRS, &mut rng);
    print_table("BISHOP_MAGICS", &BISHOP_DIRS, &mut rng);
}
