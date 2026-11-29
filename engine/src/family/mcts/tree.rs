//! The MCTS tree and its memory limit (docs/m3-families.md 7.3).
//!
//! The tree is two vectors: `nodes` (one `Node` per stored position) and
//! `stubs` (the legal moves of every expanded position, in prior order).
//! A position's children are `stubs[stub_start .. stub_start + opened]`;
//! a stub whose `node` is `NONE` leads to a position not entered yet, and
//! `FULL` marks a child that could not be stored because the tree was full.
//!
//! Values (`value`, `sum_q`, `leaf_q`) are on the Q scale
//! (`common::scale`) and seen by the side that moved into the position.
//!
//! The memory limit counts entries, not real bytes, so the point where the
//! tree is full depends on counts alone and is the same on every machine:
//!
//! ```text
//! tree_bytes = 48 x nodes + 8 x stubs (+ 4 x stubs with MCTS_EXPAND_EVAL)
//! byte_cap   = MCTS_TREE_HASH_MULT x Hash (MiB) x 2^20
//! node_cap   = MCTS_TREE_NODES_PER_ENTRY x table_entries(memory, B, Hash)
//! ```

use crate::types::Move;

/// Accounting size of a node (the real one is at most this, see tests).
pub const MCTS_NODE_BYTES: u64 = 48;
/// Accounting size of a stub (the real one is exactly this).
pub const MCTS_STUB_BYTES: u64 = 8;
/// Accounting size of the initial value of a stub (`MCTS_EXPAND_EVAL`).
pub const MCTS_INIT_Q_BYTES: u64 = 4;
/// The tree may hold this many times `Hash` (accounting bytes).
pub const MCTS_TREE_HASH_MULT: u64 = 4;
/// Nodes per transposition-table entry of the memory scale: the memory
/// ability's lever on the tree.
pub const MCTS_TREE_NODES_PER_ENTRY: usize = 8;

/// `Stub::node` of a child not entered yet.
pub const NONE: u32 = u32::MAX;
/// `Stub::node` of a child that could not be stored (tree full).
pub const FULL: u32 = u32::MAX - 1;
/// `init_q` of a stub without an initial value.
pub const NO_INIT: i32 = i32::MIN;

/// One legal move of an expanded position.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Stub {
    pub mv: Move,
    /// Prior probability in permille (at least 1).
    pub prior: u16,
    /// The child's node, `NONE` or `FULL`.
    pub node: u32,
}

impl Stub {
    /// True when the child has a node.
    #[inline]
    pub fn has_node(&self) -> bool {
        self.node != NONE && self.node != FULL
    }
}

/// What a stored position is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum State {
    /// An ordinary position with stubs.
    Expanded,
    /// A position without stubs and a fixed value (the tree-depth limit,
    /// or no room for its stubs).
    Static,
    /// Ended by the rules (a draw).
    Terminal,
    /// Proven win for the side that moved into it.
    ProvenWin,
    /// Proven loss for the side that moved into it.
    ProvenLoss,
}

impl State {
    #[inline]
    pub fn proven(self) -> bool {
        matches!(self, State::ProvenWin | State::ProvenLoss)
    }
}

/// One stored position.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Node {
    /// The move from the parent (`Move::NULL` at the root).
    pub mv: Move,
    pub parent: u32,
    pub stub_start: u32,
    /// Number of legal moves (0 unless `Expanded`).
    pub stub_len: u16,
    /// Stubs that may be chosen, from the first on.
    pub opened: u16,
    pub visits: u32,
    /// Sum of the samples (each clamped to `-Q_MAX..=Q_MAX`).
    pub sum_q: i64,
    /// The mixed value V (`±(Q_PROVEN - mate_plies)` once proven).
    pub value: i32,
    /// The value given to the position when it was first entered.
    pub leaf_q: i32,
    /// Plies from the root.
    pub ply: u8,
    pub state: State,
    /// Plies from the root to the mated position (proven positions).
    pub mate_plies: u8,
    /// Family pack: the verification found the move behind this position
    /// to be a tactical mistake.
    pub refuted: bool,
}

impl Node {
    pub const ROOT: Node = Node {
        mv: Move::NULL,
        parent: NONE,
        stub_start: 0,
        stub_len: 0,
        opened: 0,
        visits: 0,
        sum_q: 0,
        value: 0,
        leaf_q: 0,
        ply: 0,
        state: State::Expanded,
        mate_plies: 0,
        refuted: false,
    };
}

/// How a newly entered position can be stored.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Store {
    /// As it is (with its stubs, if any).
    Full,
    /// Only as a node without stubs (`Static`).
    NodeOnly,
    /// Not at all: the tree is full.
    Nothing,
}

/// The tree of one search (see the module documentation).
#[derive(Clone, Debug, Default)]
pub struct Tree {
    pub nodes: Vec<Node>,
    pub stubs: Vec<Stub>,
    /// Initial values of the stubs, parallel to `stubs` (only with
    /// `MCTS_EXPAND_EVAL`; empty otherwise).
    pub init_q: Vec<i32>,
    /// True once a position could not be stored.
    pub full: bool,
    pub node_cap: usize,
    pub byte_cap: u64,
    /// `init_q` is kept and counted.
    pub with_init: bool,
}

impl Tree {
    pub fn new() -> Tree {
        Tree::default()
    }

    /// Empties the tree (capacity is kept: it does not change results).
    pub fn clear(&mut self) {
        self.nodes.clear();
        self.stubs.clear();
        self.init_q.clear();
        self.full = false;
    }

    /// Sets the limits of the next search.
    pub fn set_limits(&mut self, node_cap: usize, byte_cap: u64, with_init: bool) {
        self.node_cap = node_cap.max(1);
        self.byte_cap = byte_cap;
        self.with_init = with_init;
    }

    /// Accounting bytes of one stub.
    #[inline]
    pub fn stub_bytes(&self) -> u64 {
        MCTS_STUB_BYTES + if self.with_init { MCTS_INIT_Q_BYTES } else { 0 }
    }

    /// Accounting size of the tree.
    pub fn bytes(&self) -> u64 {
        MCTS_NODE_BYTES * self.nodes.len() as u64 + self.stub_bytes() * self.stubs.len() as u64
    }

    /// How a position with `k` stubs can be stored now.
    pub fn store_rule(&self, k: usize) -> Store {
        if self.nodes.len() >= self.node_cap {
            return Store::Nothing;
        }
        let bytes = self.bytes();
        if bytes + MCTS_NODE_BYTES + self.stub_bytes() * k as u64 <= self.byte_cap {
            Store::Full
        } else if bytes + MCTS_NODE_BYTES <= self.byte_cap {
            Store::NodeOnly
        } else {
            Store::Nothing
        }
    }

    /// Appends `node` with the stubs `moves` (move, prior) and their
    /// initial values (`init`, empty for none). Returns its index.
    pub fn push(&mut self, mut node: Node, moves: &[(Move, u16)], init: &[i32]) -> u32 {
        node.stub_start = self.stubs.len() as u32;
        node.stub_len = moves.len() as u16;
        for (i, &(mv, prior)) in moves.iter().enumerate() {
            self.stubs.push(Stub { mv, prior, node: NONE });
            if self.with_init {
                self.init_q.push(init.get(i).copied().unwrap_or(NO_INIT));
            }
        }
        let index = self.nodes.len() as u32;
        self.nodes.push(node);
        index
    }

    /// The stub range of node `n` (all its legal moves).
    #[inline]
    pub fn stub_range(&self, n: u32) -> std::ops::Range<usize> {
        let node = &self.nodes[n as usize];
        node.stub_start as usize..node.stub_start as usize + node.stub_len as usize
    }

    /// Initial value of stub `i` (`NO_INIT` when none).
    #[inline]
    pub fn init_of(&self, i: usize) -> i32 {
        if self.with_init {
            self.init_q[i]
        } else {
            NO_INIT
        }
    }

    /// Tree reuse (`MCTS_TREE_REUSE`): keeps the subtree below node `keep`
    /// as the new tree, copied depth first in stub order, with plies (and
    /// mate distances) two less. Children that could not be stored become
    /// enterable again.
    pub fn keep_subtree(&mut self, keep: u32) {
        let mut nodes: Vec<Node> = Vec::new();
        let mut stubs: Vec<Stub> = Vec::new();
        let mut init_q: Vec<i32> = Vec::new();
        // (old index, new parent index, index of the parent's stub that
        // leads to it)
        let mut todo: Vec<(u32, u32, usize)> = vec![(keep, NONE, usize::MAX)];
        while let Some((old, parent, from_stub)) = todo.pop() {
            let o = self.nodes[old as usize];
            let index = nodes.len() as u32;
            let mut n = o;
            n.parent = parent;
            n.ply = o.ply.saturating_sub(2);
            if o.state.proven() {
                n.mate_plies = o.mate_plies.saturating_sub(2);
            }
            n.stub_start = stubs.len() as u32;
            if parent == NONE {
                n.mv = Move::NULL;
                n.refuted = false;
            }
            nodes.push(n);
            if from_stub != usize::MAX {
                stubs[from_stub].node = index;
            }
            let range = o.stub_start as usize..o.stub_start as usize + o.stub_len as usize;
            let first = stubs.len();
            for i in range.clone() {
                let mut st = self.stubs[i];
                if !st.has_node() {
                    st.node = NONE;
                }
                stubs.push(st);
                if self.with_init {
                    init_q.push(self.init_q[i]);
                }
            }
            // Children in stub order: push them reversed onto the stack.
            for (j, i) in range.enumerate().rev() {
                let st = self.stubs[i];
                if st.has_node() {
                    todo.push((st.node, index, first + j));
                }
            }
        }
        self.nodes = nodes;
        self.stubs = stubs;
        self.init_q = init_q;
        self.full = false;
    }
}
