//! Move ordering of the alpha-beta family: table move, captures by
//! MVV-LVA, queen promotions, killer moves, then quiet moves by history.
//!
//! This is the whole ordering of the normal feature set; anything finer
//! belongs to the family pack: `PackTables` holds its counter moves and
//! continuation history, and `search::pack` orders losing captures behind
//! the quiet moves with the exchange evaluation.

use crate::family::MAX_PLY;
use crate::movegen::{MoveList, MAX_MOVES};
use crate::position::Position;
use crate::types::{Color, Move, PieceType};

use super::params::HISTORY_FULL_SLOTS;

/// Ordering values of the move classes (higher = earlier).
pub const SCORE_TT_MOVE: i32 = 2_000_000_000;
pub const SCORE_CAPTURE: i32 = 1_000_000;
pub const SCORE_QUEEN_PROMOTION: i32 = 900_000;
pub const SCORE_KILLER: i32 = 800_000;
/// Family pack: the counter move comes right after the killers.
pub const SCORE_COUNTER_MOVE: i32 = SCORE_KILLER - 2;
/// Family pack: captures that lose material come after the quiet moves.
pub const SCORE_BAD_CAPTURE: i32 = -600_000;
/// Under-promotions come after every other move.
pub const SCORE_UNDER_PROMOTION: i32 = -1_000_000;

/// History values stay within `-HISTORY_MAX..=HISTORY_MAX`.
pub const HISTORY_MAX: i32 = 16_384;

/// Victim values for MVV-LVA (king never captured).
const VICTIM_VALUE: [i32; 6] = [100, 320, 330, 500, 900, 0];

/// History of quiet moves: how often a move (colour, from, to) caused a
/// cutoff. With fewer slots than moves several moves share one slot, which
/// is how a small "memory" blurs the ordering.
pub struct History {
    slots: Vec<i16>,
}

impl History {
    pub fn new() -> History {
        History { slots: Vec::new() }
    }

    pub fn len(&self) -> usize {
        self.slots.len()
    }

    pub fn is_empty(&self) -> bool {
        self.slots.is_empty()
    }

    /// Sets the number of slots; a new size empties the table.
    pub fn resize(&mut self, slots: usize) {
        let slots = slots.min(HISTORY_FULL_SLOTS);
        if slots != self.slots.len() {
            self.slots = vec![0; slots];
        }
    }

    pub fn clear(&mut self) {
        self.slots.fill(0);
    }

    /// Halves every value (called between the searches of one game so that
    /// old statistics fade).
    pub fn age(&mut self) {
        for v in self.slots.iter_mut() {
            *v /= 2;
        }
    }

    #[inline(always)]
    fn slot(&self, side: Color, m: Move) -> usize {
        let full = (side.index() << 12) | ((m.from_sq() as usize) << 6) | m.to_sq() as usize;
        if self.slots.len() == HISTORY_FULL_SLOTS {
            full
        } else {
            // 64-bit arithmetic throughout, so every platform agrees.
            let mixed = (full as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15) >> 24;
            (mixed % self.slots.len() as u64) as usize
        }
    }

    #[inline]
    pub fn get(&self, side: Color, m: Move) -> i32 {
        if self.slots.is_empty() {
            return 0;
        }
        self.slots[self.slot(side, m)] as i32
    }

    /// Moves the value toward `+HISTORY_MAX` (positive `bonus`) or
    /// `-HISTORY_MAX` (negative), the faster the larger `|bonus|`.
    #[inline]
    pub fn update(&mut self, side: Color, m: Move, bonus: i32) {
        if self.slots.is_empty() {
            return;
        }
        let i = self.slot(side, m);
        gravity(&mut self.slots[i], bonus);
    }
}

impl Default for History {
    fn default() -> History {
        History::new()
    }
}

/// Number of (piece, destination) pairs: 12 pieces x 64 squares.
pub const PIECE_TO: usize = 12 * 64;
/// "No move" as a (piece, destination) index: after a null move and before
/// the first move.
pub const NO_PIECE_TO: usize = usize::MAX;

/// Index of the pair (piece of `side`, destination square).
#[inline(always)]
pub fn piece_to(side: Color, pt: PieceType, to: u8) -> usize {
    (side.index() * 6 + pt.index()) * 64 + (to as usize & 63)
}

/// Moves a history value toward `+HISTORY_MAX` (positive `bonus`) or
/// `-HISTORY_MAX` (negative), the faster the larger `|bonus|`.
#[inline(always)]
fn gravity(value: &mut i16, bonus: i32) {
    let bonus = bonus.clamp(-HISTORY_MAX, HISTORY_MAX);
    let old = *value as i32;
    let new = old + bonus - old * bonus.abs() / HISTORY_MAX;
    *value = new.clamp(-HISTORY_MAX, HISTORY_MAX) as i16;
}

/// The ordering tables of the family pack (empty unless a pack level that
/// uses them is switched on):
///
/// * counter moves: the quiet move that refuted the previous move (piece,
///   destination) last time;
/// * continuation history: how well a quiet move (piece, destination) did
///   after a given earlier move (piece, destination). One table serves the
///   move one ply back and the move two plies back.
pub struct PackTables {
    counter: Vec<Move>,
    cont: Vec<i16>,
}

impl PackTables {
    pub fn new() -> PackTables {
        PackTables { counter: Vec::new(), cont: Vec::new() }
    }

    pub fn is_allocated(&self) -> bool {
        !self.counter.is_empty()
    }

    /// Allocates the tables (`wanted`) or frees them. Allocation starts
    /// from empty tables; keeping the size keeps the contents.
    pub fn resize(&mut self, wanted: bool) {
        if wanted && self.counter.is_empty() {
            self.counter = vec![Move::NULL; PIECE_TO];
            self.cont = vec![0; PIECE_TO * PIECE_TO];
        } else if !wanted && !self.counter.is_empty() {
            self.counter = Vec::new();
            self.cont = Vec::new();
        }
    }

    pub fn clear(&mut self) {
        self.counter.fill(Move::NULL);
        self.cont.fill(0);
    }

    /// Halves the continuation history (between the searches of a game).
    pub fn age(&mut self) {
        for v in self.cont.iter_mut() {
            *v /= 2;
        }
    }

    /// The move that refuted `prev` last time (`Move::NULL` when unknown).
    #[inline]
    pub fn counter(&self, prev: usize) -> Move {
        match self.counter.get(prev) {
            Some(&m) => m,
            None => Move::NULL,
        }
    }

    #[inline]
    pub fn set_counter(&mut self, prev: usize, m: Move) {
        if let Some(slot) = self.counter.get_mut(prev) {
            *slot = m;
        }
    }

    /// Continuation history of the move `cur` after the move `prev`.
    #[inline]
    pub fn cont(&self, prev: usize, cur: usize) -> i32 {
        if prev >= PIECE_TO || cur >= PIECE_TO {
            return 0;
        }
        match self.cont.get(prev * PIECE_TO + cur) {
            Some(&v) => v as i32,
            None => 0,
        }
    }

    #[inline]
    pub fn update_cont(&mut self, prev: usize, cur: usize, bonus: i32) {
        if prev >= PIECE_TO || cur >= PIECE_TO {
            return;
        }
        if let Some(v) = self.cont.get_mut(prev * PIECE_TO + cur) {
            gravity(v, bonus);
        }
    }
}

impl Default for PackTables {
    fn default() -> PackTables {
        PackTables::new()
    }
}

/// Killer moves: quiet moves that caused a cutoff at the same ply.
pub struct Killers {
    moves: [[Move; 2]; MAX_PLY + 2],
}

impl Killers {
    pub fn new() -> Killers {
        Killers { moves: [[Move::NULL; 2]; MAX_PLY + 2] }
    }

    #[inline]
    pub fn get(&self, ply: usize) -> [Move; 2] {
        self.moves[ply.min(MAX_PLY + 1)]
    }

    /// Remembers `m` at `ply`; with `slots == 1` only the latest killer is
    /// kept.
    #[inline]
    pub fn add(&mut self, ply: usize, m: Move, slots: usize) {
        let k = &mut self.moves[ply.min(MAX_PLY + 1)];
        if k[0] == m {
            return;
        }
        if slots >= 2 {
            k[1] = k[0];
        }
        k[0] = m;
    }
}

impl Default for Killers {
    fn default() -> Killers {
        Killers::new()
    }
}

/// MVV-LVA value of a capture: most valuable victim first, then the least
/// valuable attacker.
#[inline]
pub fn mvv_lva(pos: &Position, m: Move) -> i32 {
    let victim = if m.is_en_passant() {
        PieceType::Pawn
    } else {
        pos.piece_type_on(m.to_sq()).unwrap_or(PieceType::Pawn)
    };
    let attacker = pos.piece_type_on(m.from_sq()).unwrap_or(PieceType::Pawn);
    VICTIM_VALUE[victim.index()] * 16 - attacker.index() as i32
}

/// Ordering value of the legal move `m` of `pos`.
#[inline]
pub fn move_score(
    pos: &Position,
    m: Move,
    tt_move: Move,
    killers: [Move; 2],
    killer_slots: usize,
    history: Option<&History>,
) -> i32 {
    if m == tt_move {
        return SCORE_TT_MOVE;
    }
    match m.promotion() {
        Some(PieceType::Queen) => {
            let capture = if m.is_capture() { mvv_lva(pos, m) } else { 0 };
            return SCORE_CAPTURE + 20_000 + capture;
        }
        Some(_) => return SCORE_UNDER_PROMOTION,
        None => {}
    }
    if m.is_capture() {
        return SCORE_CAPTURE + mvv_lva(pos, m);
    }
    if m == killers[0] {
        return SCORE_KILLER;
    }
    if killer_slots >= 2 && m == killers[1] {
        return SCORE_KILLER - 1;
    }
    match history {
        Some(h) => h.get(pos.side_to_move(), m),
        None => 0,
    }
}

/// Fills `scores[i]` for every move of `list`.
pub fn score_moves(
    pos: &Position,
    list: &MoveList,
    scores: &mut [i32; MAX_MOVES],
    tt_move: Move,
    killers: [Move; 2],
    killer_slots: usize,
    history: Option<&History>,
) {
    for (i, &m) in list.iter().enumerate() {
        scores[i] = move_score(pos, m, tt_move, killers, killer_slots, history);
    }
}

/// Ordering values for the quiescence search: captures by MVV-LVA, queen
/// promotions first; in check the evasions that are not captures follow in
/// generation order.
pub fn score_noisy(pos: &Position, list: &MoveList, scores: &mut [i32; MAX_MOVES]) {
    for (i, &m) in list.iter().enumerate() {
        scores[i] = move_score(pos, m, Move::NULL, [Move::NULL; 2], 0, None);
    }
}

/// Selection step: brings the best not yet picked move to index `i` and
/// returns it. Ties keep generation order, so the sequence is fully
/// deterministic.
#[inline]
pub fn pick_next(list: &mut MoveList, scores: &mut [i32; MAX_MOVES], i: usize) -> Move {
    let moves = list.as_mut_slice();
    let n = moves.len();
    let mut best = i;
    for j in i + 1..n {
        if scores[j] > scores[best] {
            best = j;
        }
    }
    if best != i {
        // Rotate instead of swapping, to keep the remaining moves in
        // generation order.
        let (m, s) = (moves[best], scores[best]);
        let mut j = best;
        while j > i {
            moves[j] = moves[j - 1];
            scores[j] = scores[j - 1];
            j -= 1;
        }
        moves[i] = m;
        scores[i] = s;
    }
    moves[i]
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::movegen::generate_legal;
    use crate::types::parse_square;

    fn sq(name: &str) -> u8 {
        parse_square(name).unwrap()
    }

    #[test]
    fn history_updates_saturate_and_age() {
        let mut h = History::new();
        let m = Move::new(sq("g1"), sq("f3"), 0);
        // No slots: reads 0 and ignores updates.
        h.update(Color::White, m, 500);
        assert_eq!(h.get(Color::White, m), 0);
        h.resize(HISTORY_FULL_SLOTS);
        assert_eq!(h.len(), HISTORY_FULL_SLOTS);
        for _ in 0..1000 {
            h.update(Color::White, m, 900);
        }
        let top = h.get(Color::White, m);
        assert!(top > HISTORY_MAX * 9 / 10 && top <= HISTORY_MAX, "{top}");
        assert_eq!(h.get(Color::Black, m), 0);
        for _ in 0..1000 {
            h.update(Color::White, m, -900);
        }
        assert!(h.get(Color::White, m) < -HISTORY_MAX * 9 / 10);
        h.age();
        assert!(h.get(Color::White, m) > -HISTORY_MAX * 6 / 10);
        h.clear();
        assert_eq!(h.get(Color::White, m), 0);
        // Extreme bonuses cannot overflow.
        h.update(Color::White, m, i32::MAX);
        h.update(Color::White, m, i32::MIN + 1);
        assert!(h.get(Color::White, m).abs() <= HISTORY_MAX);
    }

    #[test]
    fn small_history_tables_share_slots() {
        let mut h = History::new();
        h.resize(32);
        let pos = Position::startpos();
        let mut list = MoveList::new();
        generate_legal(&pos, &mut list);
        for &m in list.iter() {
            h.update(Color::White, m, 400);
            assert!(h.get(Color::White, m) > 0);
        }
        // More than the cap is not allocated.
        h.resize(usize::MAX);
        assert_eq!(h.len(), HISTORY_FULL_SLOTS);
    }

    #[test]
    fn pack_tables_are_empty_until_wanted() {
        let mut t = PackTables::new();
        let (a, b) = (piece_to(Color::White, PieceType::Knight, sq("f3")), piece_to(Color::Black, PieceType::Pawn, sq("e5")));
        assert!(a < PIECE_TO && b < PIECE_TO && a != b);
        assert_eq!(piece_to(Color::Black, PieceType::King, 63), PIECE_TO - 1);
        // Not allocated: reads give nothing, writes are ignored.
        let m = Move::new(sq("g1"), sq("f3"), 0);
        t.set_counter(b, m);
        t.update_cont(b, a, 500);
        assert_eq!((t.counter(b), t.cont(b, a)), (Move::NULL, 0));
        assert!(!t.is_allocated());
        t.resize(true);
        assert!(t.is_allocated());
        t.set_counter(b, m);
        for _ in 0..500 {
            t.update_cont(b, a, 900);
        }
        assert_eq!(t.counter(b), m);
        assert!(t.cont(b, a) > HISTORY_MAX * 9 / 10 && t.cont(b, a) <= HISTORY_MAX);
        assert_eq!((t.cont(a, b), t.counter(a)), (0, Move::NULL));
        // "No move" on either side reads 0 and is never written.
        t.update_cont(NO_PIECE_TO, a, 900);
        t.update_cont(a, NO_PIECE_TO, 900);
        t.set_counter(NO_PIECE_TO, m);
        assert_eq!((t.cont(NO_PIECE_TO, a), t.cont(a, NO_PIECE_TO), t.counter(NO_PIECE_TO)), (0, 0, Move::NULL));
        // Asking for the same state keeps the contents; aging halves them.
        t.resize(true);
        let before = t.cont(b, a);
        t.age();
        assert_eq!(t.cont(b, a), before / 2);
        assert_eq!(t.counter(b), m);
        t.clear();
        assert_eq!((t.counter(b), t.cont(b, a)), (Move::NULL, 0));
        t.resize(false);
        assert!(!t.is_allocated());
    }

    #[test]
    fn killers_keep_one_or_two_moves() {
        let a = Move::new(1, 18, 0);
        let b = Move::new(6, 21, 0);
        let c = Move::new(12, 28, 1);
        let mut k = Killers::new();
        k.add(3, a, 2);
        k.add(3, a, 2);
        k.add(3, b, 2);
        assert_eq!(k.get(3), [b, a]);
        k.add(3, c, 2);
        assert_eq!(k.get(3), [c, b]);
        k.add(4, a, 1);
        k.add(4, b, 1);
        assert_eq!(k.get(4), [b, Move::NULL]);
        // Out-of-range plies are folded instead of panicking.
        k.add(100_000, a, 2);
        assert_eq!(k.get(99_999)[0], a);
    }

    #[test]
    fn ordering_sequence() {
        // White can capture a queen with a pawn or a knight, a pawn with the
        // queen, promote, or play quiet moves.
        let pos = Position::from_fen("3q3k/1P6/8/4q3/3P1pN1/8/3Q4/6K1 w - - 0 1").unwrap();
        let mut list = MoveList::new();
        generate_legal(&pos, &mut list);
        let tt_move = pos.parse_uci_move("g1f1").unwrap();
        let killer = pos.parse_uci_move("g4h6").unwrap();
        let killer2 = pos.parse_uci_move("d2c3").unwrap();
        let quiet_good = pos.parse_uci_move("d2d3").unwrap();
        let mut h = History::new();
        h.resize(HISTORY_FULL_SLOTS);
        h.update(Color::White, quiet_good, 300);
        let mut scores = [0i32; MAX_MOVES];
        score_moves(&pos, &list, &mut scores, tt_move, [killer, killer2], 2, Some(&h));
        let total = list.len();
        let mut order = Vec::new();
        for i in 0..total {
            order.push(pick_next(&mut list, &mut scores, i).to_uci());
        }
        let at = |uci: &str| order.iter().position(|m| m == uci).unwrap_or_else(|| panic!("{uci} missing"));
        assert_eq!(at("g1f1"), 0);
        // Queen promotions, then captures: pawn takes queen before knight
        // takes queen before queen takes pawn.
        assert!(at("b7b8q") < at("d4e5"));
        assert!(at("d4e5") < at("g4e5"));
        assert!(at("g4e5") < at("d2f4"));
        // Killers in their order, then the quiet moves by history.
        assert!(at("d2f4") < at("g4h6"));
        assert!(at("g4h6") < at("d2c3"));
        assert!(at("d2c3") < at("d2d3"));
        assert!(at("d2d3") < at("g4f2"));
        // Under-promotions come last.
        assert!(at("b7b8n") > at("g4f2"));
        assert!(at("b7b8r") > at("g4f2"));
        assert_eq!(order.len(), total);

        // Without history and with one killer slot the second killer and the
        // history move are ordinary quiet moves in generation order.
        let mut list2 = MoveList::new();
        generate_legal(&pos, &mut list2);
        let mut plain = [0i32; MAX_MOVES];
        score_moves(&pos, &list2, &mut plain, Move::NULL, [killer, killer2], 1, None);
        let k2 = list2.iter().position(|&m| m == killer2).unwrap();
        let qg = list2.iter().position(|&m| m == quiet_good).unwrap();
        assert_eq!(plain[k2], 0);
        assert_eq!(plain[qg], 0);
    }

    #[test]
    fn pick_next_is_stable() {
        let pos = Position::startpos();
        let mut list = MoveList::new();
        generate_legal(&pos, &mut list);
        let original: Vec<Move> = list.iter().copied().collect();
        let mut scores = [0i32; MAX_MOVES];
        scores[7] = 5;
        scores[3] = 5;
        scores[11] = 9;
        let mut got = Vec::new();
        for i in 0..list.len() {
            got.push(pick_next(&mut list, &mut scores, i));
        }
        let mut expect = vec![original[11], original[3], original[7]];
        for (i, &m) in original.iter().enumerate() {
            if ![11, 3, 7].contains(&i) {
                expect.push(m);
            }
        }
        assert_eq!(got, expect);
    }
}
