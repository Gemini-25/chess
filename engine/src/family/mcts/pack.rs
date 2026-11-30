//! The MCTS family pack (docs/m3-families.md 7.14): "verify a widening
//! with a shallow alpha-beta search to filter tactical mistakes".
//!
//! * In the tree: when a new stub of a position at tree ply p is entered
//!   for the first time and `verify_depth(L, p)` is 1 or more, the leaf is
//!   valued by the alpha-beta normal search (`negamax_here`, no alpha-beta
//!   pack) to that depth instead of the quiescence search. When that value
//!   is more than `MCTS_VERIFY_PRUNE_Q` below the best V of the visited
//!   siblings, the child is marked `refuted` and is chosen only when
//!   nothing else is left. The tree verification never takes more than
//!   `MCTS_VERIFY_SHARE_CAP` of the move's nodes so far: each verification
//!   runs under a node limit of the room left by that share
//!   (`verify_room`); one that hits it is cut (its nodes count, its value
//!   is dropped, the leaf gets its quiescence value) and every
//!   verification depth becomes one less until the end of the move. With
//!   less than `MCTS_VERIFY_MIN_ROOM` of room the leaf is not verified.
//!   (The design checked the share every 1024 nodes between playouts; one
//!   deep verification inside a playout was then not bounded, see
//!   reports/m3-verification.md.)
//! * At the root (`Run::root_verify`): before the first playout, every root
//!   child is searched at root depth 1, 2, ... `ROOT_VERIFY_DEPTH[L]`
//!   (depth 1: the child's quiescence search; depth k: `negamax_here(k - 1)`
//!   from the child), within `MCTS_ROOT_VERIFY_SHARE` of the move's nodes.
//!   The last completed round gives every root child its first visit. The
//!   playouts use all the nodes that are left.
//!
//! | level | verification depth by tree ply p | root verification |
//! |-------|----------------------------------|-------------------|
//! | 1     | p <= 2: 1                        | 2                 |
//! | 2     | p <= 2: 2, p <= 6: 1             | 3                 |
//! | 3     | p <= 1: 3, p <= 4: 2, else 1     | 4                 |
//!
//! Every node of the verification counts (`verifynodes`). The mixing ratio
//! of the backup is the same with the pack.

/// A verified child this far (Q) below the best visited sibling is refuted
/// (about 100 centipawns near 0).
pub const MCTS_VERIFY_PRUNE_Q: i64 = 225_000;
/// Share (permille) of a node-limited move the root verification may use.
pub const MCTS_ROOT_VERIFY_SHARE: u64 = 250;
/// Share (permille) of the move's nodes the tree verification may use at
/// any time.
pub const MCTS_VERIFY_SHARE_CAP: u64 = 500;
/// A verification cut by the share lowers every verification depth by one
/// ply, at most this much in all (3: no verification left at any level).
pub const MCTS_VERIFY_MAX_LOWER: i32 = 3;
/// Less room than this (nodes) and a leaf is not verified.
pub const MCTS_VERIFY_MIN_ROOM: u64 = 128;

/// Nodes a tree verification starting after `nodes` nodes of the move may
/// use, when the tree verification used `tree_verify` of them: the most x
/// with `tree_verify + x <= MCTS_VERIFY_SHARE_CAP * (nodes + x) / 1000`.
pub fn verify_room(nodes: u64, tree_verify: u64) -> u64 {
    let cap = crate::tuning::value(crate::tuning::Knob::McShareCap, MCTS_VERIFY_SHARE_CAP as i64) as u128;
    let allowed = cap * nodes as u128;
    let used = 1000 * tree_verify as u128;
    (allowed.saturating_sub(used) / (1000 - cap)).min(u64::MAX as u128) as u64
}
/// Depth of the root verification by pack level.
pub const ROOT_VERIFY_DEPTH: [u32; 4] = [0, 2, 3, 4];

/// Verification depth of a new child of a position at tree ply `ply`
/// (0: no verification).
pub fn verify_depth(level: u8, ply: usize) -> i32 {
    match level {
        1 => (ply <= 2) as i32,
        2 => {
            if ply <= 2 {
                2
            } else if ply <= 6 {
                1
            } else {
                0
            }
        }
        3 => {
            if ply <= 1 {
                3
            } else if ply <= 4 {
                2
            } else {
                1
            }
        }
        _ => 0,
    }
}
