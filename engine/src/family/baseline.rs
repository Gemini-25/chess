//! The "baseline" family: plain iterative-deepening negamax alpha-beta with
//! a quiescence search, MVV-LVA move ordering and the shared material +
//! piece-square evaluation. Deliberately simple: it exists to pin down the
//! family interface, the node accounting and the determinism rules.
//!
//! Node accounting: a node is counted for every `make_move` (main search and
//! quiescence alike). Before every `make_move` the node cap is checked, so
//! the count can never exceed the cap; when the cap is hit the search unwinds
//! and the best fully searched root move so far is returned.
//!
//! Quiescence: stand pat, captures and queen promotions; after
//! `QS_FULL_PLIES` plies only recaptures. Without that bound a position in
//! which both sides have many pawns about to promote makes even a depth-1
//! search practically endless (hundreds of millions of nodes).

use crate::eval::simple::{evaluate, PIECE_VALUE};
use crate::family::{
    Family, Score, SearchInfo, SearchMonitor, SearchRequest, SearchResult, MATE_SCORE, MAX_PLY,
};
use crate::limits::Deadline;
use crate::movegen::{generate_legal, generate_noisy, MoveList, MAX_MOVES};
use crate::position::Position;
use crate::profile::Profile;
use crate::types::{Color, Move, PieceType, Square};

pub const NAME: &str = "baseline";

const INFINITY: i32 = 32_000;
/// The stop flag and the wall clock are polled every this many nodes.
const POLL_INTERVAL_MASK: u64 = 1023;
/// Number of quiescence plies in which every capture and queen promotion is
/// tried. Deeper in the quiescence search only recaptures on the square of
/// the previous move are followed, which keeps the tree finite in practice
/// even when both sides have many pawns about to promote.
pub const QS_FULL_PLIES: u32 = 8;

#[derive(Default)]
pub struct Baseline;

impl Baseline {
    pub fn new() -> Baseline {
        Baseline
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum StopReason {
    None,
    Nodes,
    Time,
    Signal,
}

struct Searcher<'a> {
    pos: Position,
    monitor: &'a mut dyn SearchMonitor,
    deadline: Option<Deadline>,
    node_limit: u64,
    nodes: u64,
    qnodes: u64,
    stop: StopReason,
    root_side: Color,
    draw_score: i32,
    /// Principal variation of the last completed iteration (move ordering).
    prev_pv: Vec<Move>,
    /// Triangular PV table: `pv[ply]` holds the line found from `ply`.
    pv: Vec<[Move; MAX_PLY + 1]>,
    pv_len: [usize; MAX_PLY + 2],
}

impl Searcher<'_> {
    #[inline]
    fn stopped(&self) -> bool {
        self.stop != StopReason::None
    }

    /// Checks the node cap before entering a new node. Returns false (and
    /// flags the stop) when no node is left.
    #[inline]
    fn may_enter_node(&mut self) -> bool {
        if self.nodes >= self.node_limit {
            self.stop = StopReason::Nodes;
            return false;
        }
        true
    }

    #[inline]
    fn count_node(&mut self) {
        self.nodes += 1;
        if self.nodes & POLL_INTERVAL_MASK == 0 {
            self.poll();
        }
    }

    fn poll(&mut self) {
        if self.stopped() {
            return;
        }
        if self.monitor.should_stop(self.nodes) {
            self.stop = StopReason::Signal;
        } else if let Some(d) = &self.deadline {
            if d.hard_expired() {
                self.stop = StopReason::Time;
            }
        }
    }

    /// Value of a draw for the side to move at `ply`.
    #[inline]
    fn draw_value(&self) -> i32 {
        if self.pos.side_to_move() == self.root_side {
            self.draw_score
        } else {
            -self.draw_score
        }
    }

    fn update_pv(&mut self, ply: usize, m: Move) {
        if ply >= MAX_PLY {
            return;
        }
        let child_len = self.pv_len[ply + 1].min(MAX_PLY - 1);
        let (head, tail) = self.pv.split_at_mut(ply + 1);
        let row = &mut head[ply];
        row[0] = m;
        row[1..=child_len].copy_from_slice(&tail[0][..child_len]);
        self.pv_len[ply] = child_len + 1;
    }

    /// MVV-LVA ordering key of a move (0 for quiet moves).
    fn order_key(&self, m: Move) -> i32 {
        let mut key = 0;
        if m.is_capture() {
            let victim = if m.is_en_passant() {
                PieceType::Pawn
            } else {
                self.pos.piece_type_on(m.to_sq()).unwrap_or(PieceType::Pawn)
            };
            let attacker = self.pos.piece_type_on(m.from_sq()).unwrap_or(PieceType::Pawn);
            key += 10_000 + PIECE_VALUE[victim.index()] * 16 - attacker.index() as i32;
        }
        if let Some(p) = m.promotion() {
            key += 9_000 + PIECE_VALUE[p.index()];
        }
        key
    }

    /// Sorts the list: `first` (if present) to the front, then by MVV-LVA,
    /// ties in generation order (stable insertion sort; fully deterministic).
    fn order_moves(&self, list: &mut MoveList, first: Move) {
        let n = list.len();
        let mut keys = [0i32; MAX_MOVES];
        for (i, &m) in list.iter().enumerate() {
            keys[i] = if m == first { i32::MAX } else { self.order_key(m) };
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

    /// Quiescence search. `qply` counts the plies below the horizon and
    /// `last_to` is the destination square of the move that led here.
    ///
    /// Not in check: stand pat, then captures and queen promotions (under-
    /// promotions are left to the main search); from `QS_FULL_PLIES` on only
    /// recaptures on `last_to`. In check: every evasion, at any depth.
    fn quiescence(
        &mut self,
        ply: usize,
        qply: u32,
        last_to: Square,
        mut alpha: i32,
        beta: i32,
    ) -> i32 {
        if self.stopped() {
            return 0;
        }
        self.pv_len[ply] = 0;
        if self.pos.is_insufficient_material() {
            return self.draw_value();
        }
        if ply >= MAX_PLY - 1 {
            return evaluate(&self.pos);
        }

        let in_check = self.pos.in_check();
        let fifty = self.pos.is_fifty_move_draw();
        let mut list = MoveList::new();
        let mut best;
        if in_check {
            // All evasions; no standing pat while in check.
            generate_legal(&self.pos, &mut list);
            if list.is_empty() {
                return -MATE_SCORE + ply as i32;
            }
            if fifty {
                return self.draw_value();
            }
            best = -INFINITY;
        } else if fifty {
            // Not in check: either a legal move exists (50-move draw) or
            // none does (stalemate); a draw both ways.
            return self.draw_value();
        } else {
            best = evaluate(&self.pos);
            if best >= beta {
                return best;
            }
            if best > alpha {
                alpha = best;
            }
            generate_noisy(&self.pos, &mut list);
        }
        self.order_moves(&mut list, Move::NULL);

        let recaptures_only = qply >= QS_FULL_PLIES;
        for &m in list.iter() {
            if !in_check {
                if matches!(m.promotion(), Some(p) if p != PieceType::Queen) {
                    continue;
                }
                if recaptures_only && m.to_sq() != last_to {
                    continue;
                }
            }
            if !self.may_enter_node() {
                return 0;
            }
            self.pos.make_move(m);
            self.qnodes += 1;
            self.count_node();
            let score = -self.quiescence(ply + 1, qply + 1, m.to_sq(), -beta, -alpha);
            self.pos.unmake_move();
            if self.stopped() {
                return 0;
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

    /// `last_to` is the destination square of the move that led here.
    fn negamax(
        &mut self,
        depth: i32,
        ply: usize,
        last_to: Square,
        mut alpha: i32,
        beta: i32,
        on_pv: bool,
    ) -> i32 {
        if self.stopped() {
            return 0;
        }
        self.pv_len[ply] = 0;
        // Draws are recognised at every node, horizon nodes included.
        if self.pos.is_insufficient_material() || self.pos.is_search_repetition(ply) {
            return self.draw_value();
        }
        if depth <= 0 {
            return self.quiescence(ply, 0, last_to, alpha, beta);
        }
        if ply >= MAX_PLY - 1 {
            return evaluate(&self.pos);
        }

        let mut list = MoveList::new();
        generate_legal(&self.pos, &mut list);
        if list.is_empty() {
            return if self.pos.in_check() {
                -MATE_SCORE + ply as i32
            } else {
                self.draw_value()
            };
        }
        // Checkmate takes precedence over the 50-move rule, hence only now.
        if self.pos.is_fifty_move_draw() {
            return self.draw_value();
        }

        let pv_move = if on_pv {
            self.prev_pv.get(ply).copied().unwrap_or(Move::NULL)
        } else {
            Move::NULL
        };
        self.order_moves(&mut list, pv_move);

        let mut best = -INFINITY;
        for &m in list.iter() {
            if !self.may_enter_node() {
                return 0;
            }
            self.pos.make_move(m);
            self.count_node();
            let score = -self.negamax(
                depth - 1,
                ply + 1,
                m.to_sq(),
                -beta,
                -alpha,
                on_pv && m == pv_move,
            );
            self.pos.unmake_move();
            if self.stopped() {
                return 0;
            }
            if score > best {
                best = score;
                if score > alpha {
                    alpha = score;
                    self.update_pv(ply, m);
                    if alpha >= beta {
                        break;
                    }
                }
            }
        }
        best
    }

    /// Searches all root moves to `depth`. Returns the best fully searched
    /// move with its score and line; `None` when the search was stopped
    /// before the first root move was finished.
    fn search_root(&mut self, depth: i32, root_moves: &MoveList) -> Option<(i32, Vec<Move>)> {
        let mut list = root_moves.clone();
        let pv_move = self.prev_pv.first().copied().unwrap_or(Move::NULL);
        self.order_moves(&mut list, pv_move);

        let mut alpha = -INFINITY;
        let beta = INFINITY;
        let mut best: Option<(i32, Vec<Move>)> = None;
        self.pv_len[0] = 0;
        for &m in list.iter() {
            if !self.may_enter_node() {
                break;
            }
            self.pos.make_move(m);
            self.count_node();
            let score = -self.negamax(depth - 1, 1, m.to_sq(), -beta, -alpha, m == pv_move);
            self.pos.unmake_move();
            if self.stopped() {
                break;
            }
            if score > alpha {
                alpha = score;
                self.update_pv(0, m);
                let line = self.pv[0][..self.pv_len[0]].to_vec();
                best = Some((score, line));
            }
        }
        best
    }
}

impl Family for Baseline {
    fn name(&self) -> &'static str {
        NAME
    }

    fn new_game(&mut self) {
        // The baseline keeps no tables between searches.
    }

    /// The Milestone 1 evaluator, whatever the profile says.
    fn static_eval(&self, pos: &Position, _profile: &Profile) -> i32 {
        evaluate(pos)
    }

    /// The Milestone 1 search ignores `go searchmoves`.
    fn supports_searchmoves(&self) -> bool {
        false
    }

    fn search(
        &mut self,
        request: &SearchRequest<'_>,
        monitor: &mut dyn SearchMonitor,
    ) -> SearchResult {
        let pos = request.position.clone();
        let root_moves = pos.legal_moves();
        if root_moves.is_empty() {
            let score = if pos.in_check() {
                Score::Mate(0)
            } else {
                Score::Cp(request.options.draw_score)
            };
            return SearchResult {
                best_move: None,
                score,
                pv: Vec::new(),
                nodes: 0,
                depth: 0,
                extras: Vec::new(),
            };
        }

        let limits = request.limits;
        let mut s = Searcher {
            root_side: pos.side_to_move(),
            pos,
            monitor,
            deadline: Deadline::from_limits(limits),
            node_limit: limits.node_limit.unwrap_or(u64::MAX),
            nodes: 0,
            qnodes: 0,
            stop: StopReason::None,
            draw_score: request.options.draw_score,
            prev_pv: Vec::new(),
            pv: vec![[Move::NULL; MAX_PLY + 1]; MAX_PLY + 2],
            pv_len: [0; MAX_PLY + 2],
        };

        // Fallback when not even one root move can be searched: the first
        // move in static order, with the static evaluation as its score.
        let mut ordered = root_moves.clone();
        s.order_moves(&mut ordered, Move::NULL);
        let mut best_move = ordered.as_slice().first().copied().unwrap_or(Move::NULL);
        let mut best_score = evaluate(&s.pos);
        let mut best_pv = vec![best_move];
        let mut completed_depth = 0u32;

        // A stop that is already pending (for example `go` directly followed
        // by `stop`) must not cost 1024 nodes of latency.
        s.poll();

        let max_depth = limits.max_depth.clamp(1, (MAX_PLY - 2) as u32);
        let mut depth = 1u32;
        while depth <= max_depth && !s.stopped() {
            if depth > 1 {
                if let Some(d) = &s.deadline {
                    if d.soft_expired() {
                        s.stop = StopReason::Time;
                        break;
                    }
                }
            }
            let result = s.search_root(depth as i32, &root_moves);
            if let Some((score, line)) = result {
                // Also taken from an interrupted iteration: the previous best
                // move is searched first, so a fully searched root move of a
                // deeper iteration is never worse informed than the old one.
                if let Some(&first) = line.first() {
                    best_move = first;
                    best_score = score;
                    best_pv = line;
                }
            }
            if s.stopped() {
                break;
            }
            completed_depth = depth;
            s.prev_pv = best_pv.clone();
            s.monitor.on_info(&SearchInfo {
                depth,
                score: Score::from_internal(best_score),
                nodes: s.nodes,
                pv: best_pv.clone(),
            });
            depth += 1;
        }

        let reason = match s.stop {
            StopReason::None => "depth",
            StopReason::Nodes => "nodes",
            StopReason::Time => "time",
            StopReason::Signal => "stop",
        };
        SearchResult {
            best_move: Some(best_move),
            score: Score::from_internal(best_score),
            pv: best_pv,
            nodes: s.nodes,
            depth: completed_depth,
            extras: vec![
                ("family".to_string(), NAME.to_string()),
                ("qnodes".to_string(), s.qnodes.to_string()),
                ("stop".to_string(), reason.to_string()),
            ],
        }
    }
}
