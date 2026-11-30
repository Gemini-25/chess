//! Choosing a child and progressive widening (docs/m3-families.md 7.5).
//!
//! At a position n (side to move S) every opened child c has the score
//!
//! ```text
//! q_c = visits(c) > 0 ? V(c) : (initial value of c, else fpu(n))
//! fpu(n) = (visits(n) > 0 ? -V(n) : Q of the root's static evaluation) - MCTS_FPU_REDUCTION
//! u_c = MCTS_C_PUCT * prior(c) * sqrt_fp(visits(n) + 1) / (256_000 * (1 + visits(c)))
//! s_c = q_c + u_c
//! ```
//!
//! V(c) is seen by S (the side that moved into c). The order of the rules
//! (`choose`): a proven win, the best selectable child by `s_c`, the next
//! stub (opened whatever the widening says), the best refuted child; when
//! every stub has a node and all are proven losses the position is proven;
//! otherwise it is closed (only children that cannot be stored are left).
//! Equal scores go to the earlier stub.
//!
//! Vision is the width of the widening:
//!
//! ```text
//! opened_target(n) = min(stub_len, max(1, (PW_BASE8 * 256 + PW_SLOPE8 * sqrt_fp(visits(n))) / 2048))
//! ```
//!
//! with `PW_BASE8`, `PW_SLOPE8` linear in vision from 1 to 10 and from 10
//! to 19 (16/4, 24/8, 40/16) and 48/20 at vision 20: about 2 + 0.5 sqrt(n)
//! children at vision 1, 3 + sqrt(n) at 10, 6 + 2.5 sqrt(n) at 20.

use crate::family::common::scale::sqrt_fp;

use super::tree::{State, Tree, NONE, NO_INIT};

/// Divisor of the exploration term (`256` of `sqrt_fp` x `1000` of the
/// permille prior).
pub const PUCT_DIVISOR: i64 = 256_000;

/// Progressive widening of a player (from its vision).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Widening {
    /// `PW_BASE8`: children opened at once, times 8.
    pub base8: u64,
    /// `PW_SLOPE8`: children per square root of the visits, times 8.
    pub slope8: u64,
}

impl Widening {
    pub fn for_vision(vision: u8) -> Widening {
        let v = vision.clamp(1, 20) as u64;
        let (base8, slope8) = if v == 20 {
            (48, 20)
        } else if v <= 10 {
            (16 + (v - 1) * 8 / 9, 4 + (v - 1) * 4 / 9)
        } else {
            (24 + (v - 10) * 16 / 9, 8 + (v - 10) * 8 / 9)
        };
        Widening { base8, slope8 }
    }

    /// The widening times `permille` / 1000 (1000: unchanged).
    pub fn scaled(self, permille: u64) -> Widening {
        if permille == 1000 {
            return self;
        }
        Widening { base8: self.base8 * permille / 1000, slope8: self.slope8 * permille / 1000 }
    }

    /// Children to be opened at a position with `visits` visits and
    /// `stub_len` legal moves.
    pub fn target(&self, visits: u32, stub_len: u16) -> u16 {
        let t = (self.base8 * 256 + self.slope8 * sqrt_fp(visits as u64)) / 2048;
        t.max(1).min(stub_len as u64) as u16
    }
}

/// The selection constants of a search.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Puct {
    pub c_puct: i64,
    pub fpu_reduction: i64,
    /// Q of the root's static evaluation (side to move's view): the first
    /// play urgency of the root before its first visit.
    pub root_fpu_base: i64,
}

/// What `choose` decided at a position.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Pick {
    /// Go to the child of this stub (absolute index).
    Child(usize),
    /// Open the next stub (absolute index) and go to its child.
    Open(usize),
    /// Every stub has a node and every child is a proven loss: the position
    /// is a proven win for the side that moved into it.
    Proven,
    /// Nothing can be chosen (tree full): the playout ends here.
    Closed,
}

/// The child to go to from node `n` with `opened` stubs open (see the
/// module documentation).
pub fn choose(tree: &Tree, n: u32, opened: u16, puct: &Puct) -> Pick {
    let node = &tree.nodes[n as usize];
    let start = node.stub_start as usize;
    let parent_q = if node.visits > 0 { -(node.value as i64) } else { puct.root_fpu_base };
    let fpu = parent_q - puct.fpu_reduction;
    let sqrt_n1 = sqrt_fp(node.visits as u64 + 1) as i64;

    let mut win: Option<(u8, usize)> = None;
    let mut best: Option<(i64, usize)> = None;
    let mut best_refuted: Option<(i64, usize)> = None;
    for i in start..start + opened as usize {
        let st = tree.stubs[i];
        let (q, visits, refuted) = if st.node == NONE {
            if tree.full {
                continue;
            }
            let init = tree.init_of(i);
            ((if init == NO_INIT { fpu } else { init as i64 }), 0u32, false)
        } else if !st.has_node() {
            continue;
        } else {
            let c = &tree.nodes[st.node as usize];
            match c.state {
                State::ProvenWin => {
                    if win.is_none_or(|(m, _)| c.mate_plies < m) {
                        win = Some((c.mate_plies, i));
                    }
                    continue;
                }
                State::ProvenLoss => continue,
                _ => {}
            }
            (c.value as i64, c.visits, c.refuted)
        };
        let u = puct.c_puct * st.prior as i64 * sqrt_n1 / (PUCT_DIVISOR * (1 + visits as i64));
        let s = q + u;
        let slot = if refuted { &mut best_refuted } else { &mut best };
        if slot.is_none_or(|(b, _)| s > b) {
            *slot = Some((s, i));
        }
    }
    if let Some((_, i)) = win {
        return Pick::Child(i);
    }
    if let Some((_, i)) = best {
        return Pick::Child(i);
    }
    if opened < node.stub_len && !tree.full {
        return Pick::Open(start + opened as usize);
    }
    if let Some((_, i)) = best_refuted {
        return Pick::Child(i);
    }
    let all_lost = node.stub_len > 0
        && opened == node.stub_len
        && tree.stubs[start..start + node.stub_len as usize]
            .iter()
            .all(|st| st.has_node() && tree.nodes[st.node as usize].state == State::ProvenLoss);
    if all_lost {
        Pick::Proven
    } else {
        Pick::Closed
    }
}
