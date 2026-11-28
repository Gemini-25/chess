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

/// Like `perft`, but gives up (returns `None`) once `abort()` is true.
/// The callback is polled only at nodes with at least 3 plies left.
pub fn perft_abortable(pos: &mut Position, depth: u32, abort: &dyn Fn() -> bool) -> Option<u64> {
    if depth < 3 {
        return Some(perft(pos, depth));
    }
    if abort() {
        return None;
    }
    let mut list = MoveList::new();
    generate_legal(pos, &mut list);
    let mut nodes = 0u64;
    for &m in list.iter() {
        pos.make_move(m);
        let sub = perft_abortable(pos, depth - 1, abort);
        pos.unmake_move();
        nodes += sub?;
    }
    Some(nodes)
}

/// perft split by root move, sorted by UCI move text. `None` when aborted.
pub fn divide(
    pos: &mut Position,
    depth: u32,
    abort: &dyn Fn() -> bool,
) -> Option<Vec<(Move, u64)>> {
    let mut out: Vec<(Move, u64)> = Vec::new();
    if depth == 0 {
        return Some(out);
    }
    let list = pos.legal_moves();
    for &m in list.iter() {
        pos.make_move(m);
        let sub = perft_abortable(pos, depth - 1, abort);
        pos.unmake_move();
        out.push((m, sub?));
    }
    out.sort_by_key(|(m, _)| m.to_uci());
    Some(out)
}
