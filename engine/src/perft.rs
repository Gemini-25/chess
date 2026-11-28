//! perft: exhaustive move-path counting used to validate move generation.

use crate::movegen::{generate_legal, MoveList};
use crate::position::Position;
use crate::types::Move;

/// Deepest perft the UCI layer accepts (keeps recursion depth bounded).
pub const MAX_PERFT_DEPTH: u32 = 32;

/// Number of leaf nodes at exactly `depth` plies (bulk counting at the last
/// ply: the legal moves are counted, not played).
pub fn perft(pos: &mut Position, depth: u32) -> u64 {
    if depth == 0 {
        return 1;
    }
    let mut list = MoveList::new();
    generate_legal(pos, &mut list);
    if depth == 1 {
        return list.len() as u64;
    }
    let mut nodes = 0u64;
    for &m in list.iter() {
        pos.make_move(m);
        nodes += perft(pos, depth - 1);
        pos.unmake_move();
    }
    nodes
}

/// Like `perft`, but gives up (returns `None`) once `abort` is true. The
/// callback receives the number of leaf nodes counted so far (`counted`,
/// which the caller starts at 0 and this function keeps up to date) and is
/// polled only at nodes with at least 3 plies left, i.e. at moments that
/// depend on nothing but the position and the depth.
pub fn perft_abortable(
    pos: &mut Position,
    depth: u32,
    counted: &mut u64,
    abort: &dyn Fn(u64) -> bool,
) -> Option<u64> {
    if depth < 3 {
        let nodes = perft(pos, depth);
        *counted += nodes;
        return Some(nodes);
    }
    if abort(*counted) {
        return None;
    }
    let mut list = MoveList::new();
    generate_legal(pos, &mut list);
    let mut nodes = 0u64;
    for &m in list.iter() {
        pos.make_move(m);
        let sub = perft_abortable(pos, depth - 1, counted, abort);
        pos.unmake_move();
        nodes += sub?;
    }
    Some(nodes)
}

/// perft split by root move, sorted by UCI move text. `None` when aborted;
/// `abort` is called with the number of leaf nodes counted so far.
pub fn divide(
    pos: &mut Position,
    depth: u32,
    abort: &dyn Fn(u64) -> bool,
) -> Option<Vec<(Move, u64)>> {
    let mut out: Vec<(Move, u64)> = Vec::new();
    if depth == 0 {
        return Some(out);
    }
    let mut counted = 0u64;
    let list = pos.legal_moves();
    for &m in list.iter() {
        pos.make_move(m);
        let sub = perft_abortable(pos, depth - 1, &mut counted, abort);
        pos.unmake_move();
        out.push((m, sub?));
    }
    out.sort_by_key(|(m, _)| m.to_uci());
    Some(out)
}
