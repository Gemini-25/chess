//! A small alpha-beta search used only by the evaluation tests and by the
//! `evalmatch` example. It is NOT the league's alpha-beta family: it exists
//! so that the evaluation can be exercised by something that looks ahead
//! (mating technique, strength comparisons between parameter sets) before
//! the real search is written, and stays as an independent yardstick later.
//!
//! Iterative deepening principal-variation search with a transposition
//! table, killer moves, a history table, check extension, null-move
//! pruning, late-move reductions and a capture quiescence search. One node = one `make_move` (null moves
//! included); the node limit is a hard cap; no clock, no randomness.

#![allow(dead_code)]

use cec_engine::eval::{evaluate, see, EvalParams};
use cec_engine::movegen::{generate_legal, generate_noisy, MoveList, MAX_MOVES};
use cec_engine::position::{Position, Status};
use cec_engine::types::{Move, PieceType};

pub const MATE: i32 = 30_000;
pub const MATE_BOUND: i32 = MATE - 500;
const INF: i32 = 32_000;
const MAX_PLY: usize = 96;
const VALUE: [i32; 6] = [100, 320, 330, 500, 900, 0];

#[derive(Clone, Copy, Default)]
struct Entry {
    key: u64,
    mv: Move,
    score: i16,
    depth: i8,
    /// 0 empty, 1 exact, 2 lower bound, 3 upper bound.
    bound: u8,
}

pub struct MiniSearch {
    pub params: EvalParams,
    tt: Vec<Entry>,
    mask: usize,
    killers: [[Move; 2]; MAX_PLY],
    history: Vec<i32>,
    nodes: u64,
    limit: u64,
    stopped: bool,
}

#[derive(Clone, Copy, Debug)]
pub struct Found {
    pub best: Option<Move>,
    /// Score from the side to move's point of view (mate = `MATE - plies`).
    pub score: i32,
    pub nodes: u64,
    pub depth: i32,
}

impl MiniSearch {
    pub fn new(params: EvalParams, tt_bits: u32) -> MiniSearch {
        let size = 1usize << tt_bits;
        MiniSearch {
            params,
            tt: vec![Entry::default(); size],
            mask: size - 1,
            killers: [[Move::NULL; 2]; MAX_PLY],
            history: vec![0; 2 * 64 * 64],
            nodes: 0,
            limit: 0,
            stopped: false,
        }
    }

    /// Forgets everything (new game).
    pub fn clear(&mut self) {
        for e in self.tt.iter_mut() {
            *e = Entry::default();
        }
        self.killers = [[Move::NULL; 2]; MAX_PLY];
        for h in self.history.iter_mut() {
            *h = 0;
        }
    }

    #[inline]
    fn enter(&mut self) -> bool {
        if self.nodes >= self.limit {
            self.stopped = true;
            return false;
        }
        self.nodes += 1;
        true
    }

    fn order(&self, pos: &Position, list: &mut MoveList, tt_move: Move, ply: usize) {
        let n = list.len();
        let mut keys = [0i32; MAX_MOVES];
        let side = pos.side_to_move().index();
        for (i, &m) in list.iter().enumerate() {
            keys[i] = if m == tt_move {
                i32::MAX
            } else if m.is_capture() || m.is_promotion() {
                let victim = if m.is_en_passant() {
                    100
                } else {
                    pos.piece_type_on(m.to_sq()).map_or(0, |p| VALUE[p.index()])
                };
                let attacker = pos.piece_type_on(m.from_sq()).map_or(0, |p| p.index() as i32);
                let promo = m.promotion().map_or(0, |p| VALUE[p.index()]);
                1_000_000 + victim * 16 + promo - attacker
            } else if ply < MAX_PLY && m == self.killers[ply][0] {
                900_000
            } else if ply < MAX_PLY && m == self.killers[ply][1] {
                800_000
            } else {
                self.history[side * 4096 + m.from_sq() as usize * 64 + m.to_sq() as usize]
            };
        }
        let moves = list.as_mut_slice();
        for i in 1..n {
            let (m, k) = (moves[i], keys[i]);
            let mut j = i;
            while j > 0 && keys[j - 1] < k {
                moves[j] = moves[j - 1];
                keys[j] = keys[j - 1];
                j -= 1;
            }
            moves[j] = m;
            keys[j] = k;
        }
    }

    fn quiesce(&mut self, pos: &mut Position, ply: usize, mut alpha: i32, beta: i32) -> i32 {
        if pos.is_insufficient_material() {
            return 0;
        }
        let stand = evaluate(pos, &self.params);
        if ply >= MAX_PLY - 1 || stand >= beta {
            return stand;
        }
        if stand > alpha {
            alpha = stand;
        }
        let mut list = MoveList::new();
        generate_noisy(pos, &mut list);
        self.order(pos, &mut list, Move::NULL, MAX_PLY);
        let mut best = stand;
        for &m in list.iter() {
            if matches!(m.promotion(), Some(p) if p != PieceType::Queen) {
                continue;
            }
            // Captures that lose material on the spot are not followed.
            if see(pos, m) < 0 {
                continue;
            }
            if !self.enter() {
                return best;
            }
            pos.make_move(m);
            let score = -self.quiesce(pos, ply + 1, -beta, -alpha);
            pos.unmake_move();
            if self.stopped {
                return best;
            }
            if score > best {
                best = score;
                if score > alpha {
                    alpha = score;
                    if alpha >= beta {
                        break;
                    }
                }
            }
        }
        best
    }

    fn negamax(
        &mut self,
        pos: &mut Position,
        depth: i32,
        ply: usize,
        mut alpha: i32,
        beta: i32,
        allow_null: bool,
    ) -> i32 {
        if ply > 0 && (pos.is_insufficient_material() || pos.is_search_repetition(ply)) {
            return 0;
        }
        let in_check = pos.in_check();
        let depth = if in_check { depth + 1 } else { depth };
        if depth <= 0 {
            return self.quiesce(pos, ply, alpha, beta);
        }
        if ply >= MAX_PLY - 1 {
            return evaluate(pos, &self.params);
        }

        let key = pos.key();
        let slot = (key as usize) & self.mask;
        let entry = self.tt[slot];
        let mut tt_move = Move::NULL;
        if entry.bound != 0 && entry.key == key {
            tt_move = entry.mv;
            // No cutoffs next to the root: a stored value knows nothing
            // about repetitions with the game history.
            if ply > 2 && entry.depth as i32 >= depth {
                let mut s = entry.score as i32;
                if s > MATE_BOUND {
                    s -= ply as i32;
                } else if s < -MATE_BOUND {
                    s += ply as i32;
                }
                match entry.bound {
                    1 => return s,
                    2 if s >= beta => return s,
                    3 if s <= alpha => return s,
                    _ => {}
                }
            }
        }

        let mut list = MoveList::new();
        generate_legal(pos, &mut list);
        if list.is_empty() {
            return if in_check { -MATE + ply as i32 } else { 0 };
        }
        if pos.is_fifty_move_draw() {
            return 0;
        }

        // Null move: if passing still fails high, so will a real move.
        // Not in check, not with pawns only (zugzwang), not twice in a row.
        let us = pos.side_to_move();
        let has_pieces = pos.color_bb(us)
            & !(pos.type_bb(PieceType::Pawn) | pos.type_bb(PieceType::King))
            != 0;
        if allow_null
            && !in_check
            && ply > 0
            && depth >= 3
            && has_pieces
            && beta.abs() < MATE_BOUND
            && evaluate(pos, &self.params) >= beta
        {
            if !self.enter() {
                return alpha;
            }
            pos.make_null_move();
            let score = -self.negamax(pos, depth - 3, ply + 1, -beta, -beta + 1, false);
            pos.unmake_move();
            if self.stopped {
                return alpha;
            }
            if score >= beta && score < MATE_BOUND {
                return beta;
            }
        }
        self.order(pos, &mut list, tt_move, ply);

        let alpha_in = alpha;
        let mut best = -INF;
        let mut best_move = Move::NULL;
        let side = pos.side_to_move().index();
        for (index, &m) in list.iter().enumerate() {
            if !self.enter() {
                break;
            }
            let quiet = !m.is_capture() && !m.is_promotion();
            pos.make_move(m);
            // Principal variation search: the first move gets the full
            // window, the others a null window. Late quiet moves are also
            // searched shallower first. Whatever surprises is searched
            // again properly.
            let mut score;
            if index == 0 {
                score = -self.negamax(pos, depth - 1, ply + 1, -beta, -alpha, true);
            } else {
                let mut reduction = 0;
                if quiet && index >= 3 && depth >= 3 && !in_check && !pos.in_check() {
                    reduction = 1 + i32::from(index >= 8 && depth >= 5) + i32::from(index >= 16 && depth >= 8);
                }
                score = -self.negamax(pos, depth - 1 - reduction, ply + 1, -alpha - 1, -alpha, true);
                if reduction > 0 && score > alpha && !self.stopped {
                    score = -self.negamax(pos, depth - 1, ply + 1, -alpha - 1, -alpha, true);
                }
                if score > alpha && score < beta && !self.stopped {
                    score = -self.negamax(pos, depth - 1, ply + 1, -beta, -alpha, true);
                }
            }
            pos.unmake_move();
            if self.stopped {
                break;
            }
            if score > best {
                best = score;
                best_move = m;
                if score > alpha {
                    alpha = score;
                    if alpha >= beta {
                        if quiet {
                            if ply < MAX_PLY && self.killers[ply][0] != m {
                                self.killers[ply][1] = self.killers[ply][0];
                                self.killers[ply][0] = m;
                            }
                            let h = &mut self.history
                                [side * 4096 + m.from_sq() as usize * 64 + m.to_sq() as usize];
                            *h = (*h + depth * depth).min(700_000);
                        }
                        break;
                    }
                }
            }
        }
        if self.stopped {
            // The value of an unfinished node must not be trusted or stored.
            return if best > -INF { best } else { alpha };
        }
        let mut stored = best;
        if stored > MATE_BOUND {
            stored += ply as i32;
        } else if stored < -MATE_BOUND {
            stored -= ply as i32;
        }
        let bound = if best >= beta {
            2
        } else if best > alpha_in {
            1
        } else {
            3
        };
        self.tt[slot] = Entry {
            key,
            mv: best_move,
            score: stored.clamp(-32_000, 32_000) as i16,
            depth: depth.clamp(0, 127) as i8,
            bound,
        };
        best
    }

    /// Searches `pos` with at most `node_limit` nodes and `max_depth` plies.
    /// Returns the best move of the deepest finished iteration (or of the
    /// first iteration if not even that one finished).
    pub fn search(&mut self, pos: &mut Position, node_limit: u64, max_depth: i32) -> Found {
        self.nodes = 0;
        self.limit = node_limit;
        self.stopped = false;
        let mut root = MoveList::new();
        generate_legal(pos, &mut root);
        let mut found = Found { best: root.as_slice().first().copied(), score: 0, nodes: 0, depth: 0 };
        if root.is_empty() {
            return found;
        }
        let mut pv_move = Move::NULL;
        for depth in 1..=max_depth {
            let mut list = root.clone();
            self.order(pos, &mut list, pv_move, 0);
            let mut alpha = -INF;
            let mut best_move = Move::NULL;
            for &m in list.iter() {
                if !self.enter() {
                    break;
                }
                pos.make_move(m);
                let score = -self.negamax(pos, depth - 1, 1, -INF, -alpha, true);
                pos.unmake_move();
                if self.stopped {
                    break;
                }
                if score > alpha {
                    alpha = score;
                    best_move = m;
                }
            }
            if self.stopped {
                // Keep a move from the unfinished iteration only if it beat
                // the previous best move, which was searched first.
                if !best_move.is_null() && (found.depth == 0 || best_move != pv_move) {
                    found.best = Some(best_move);
                    found.score = alpha;
                }
                break;
            }
            found.best = Some(best_move);
            found.score = alpha;
            found.depth = depth;
            pv_move = best_move;
            if alpha.abs() > MATE_BOUND && depth >= 2 {
                break;
            }
        }
        found.nodes = self.nodes;
        found
    }
}

/// Result of a game from White's point of view.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Outcome {
    WhiteWins,
    BlackWins,
    Draw,
}

pub struct GameRecord {
    pub outcome: Outcome,
    pub plies: u32,
    /// Nodes used by White and by Black.
    pub nodes: [u64; 2],
    /// True when the game ended by checkmate.
    pub mate: bool,
}

/// Plays one game from `start`. Both sides search with `nodes` nodes per
/// move. The game ends by the rules, or as a draw after `max_plies` plies.
/// With `adjudicate`, a game is also scored as won once both sides have
/// agreed for eight plies in a row that one side is at least 8 pawns ahead.
pub fn play_game(
    white: &mut MiniSearch,
    black: &mut MiniSearch,
    start: &Position,
    nodes: [u64; 2],
    max_plies: u32,
    adjudicate: bool,
) -> GameRecord {
    let mut pos = start.clone();
    white.clear();
    black.clear();
    let mut used = [0u64; 2];
    let mut plies = 0u32;
    let mut agree = 0i32;
    loop {
        match pos.status() {
            Status::Ongoing => {}
            Status::Checkmate => {
                let outcome = if pos.side_to_move().index() == 0 {
                    Outcome::BlackWins
                } else {
                    Outcome::WhiteWins
                };
                return GameRecord { outcome, plies, nodes: used, mate: true };
            }
            _ => return GameRecord { outcome: Outcome::Draw, plies, nodes: used, mate: false },
        }
        if plies >= max_plies {
            return GameRecord { outcome: Outcome::Draw, plies, nodes: used, mate: false };
        }
        let side = pos.side_to_move().index();
        let engine = if side == 0 { &mut *white } else { &mut *black };
        let found = engine.search(&mut pos, nodes[side], 64);
        used[side] += found.nodes;
        let Some(m) = found.best else {
            return GameRecord { outcome: Outcome::Draw, plies, nodes: used, mate: false };
        };
        if adjudicate {
            let white_score = if side == 0 { found.score } else { -found.score };
            if white_score >= 800 {
                agree = if agree > 0 { agree + 1 } else { 1 };
            } else if white_score <= -800 {
                agree = if agree < 0 { agree - 1 } else { -1 };
            } else {
                agree = 0;
            }
            if agree >= 8 {
                return GameRecord { outcome: Outcome::WhiteWins, plies, nodes: used, mate: false };
            }
            if agree <= -8 {
                return GameRecord { outcome: Outcome::BlackWins, plies, nodes: used, mate: false };
            }
        }
        pos.make_move(m);
        plies += 1;
    }
}
