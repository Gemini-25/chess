//! How well a root move fits a personality.
//!
//! The search first finds the root moves whose score is within the style
//! window of the best move and then plays the one with the highest
//! `style_affinity`. Four axes take part (the table of the specification):
//!
//! | axis        | a positive value likes ...                              |
//! |-------------|---------------------------------------------------------|
//! | aggression  | checks, new attacks on squares next to the enemy king, moves that give up material |
//! | materialism | moves that keep or win material                         |
//! | structure   | moves that avoid pawn exchanges (and close the position) |
//! | trade       | moves that exchange pieces of equal value               |
//!
//! `contempt` and `budget_habit` do not take part. The axes combine as a
//! weighted sum with the axis values as weights, so a negative axis value
//! likes the opposite. Integers only.

use crate::attacks::{bishop_attacks, king_attacks, knight_attacks, pawn_attacks, rook_attacks};
use crate::bitboard::{bits, Bitboard};
use crate::position::Position;
use crate::types::{Color, Move, PieceType, Square};

use super::masks::popcount;
use super::params::Personality;
use super::see::{see, SEE_VALUE};

/// Points of one move on each axis (roughly -100..=100; 0 = indifferent).
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub struct StyleFeatures {
    pub aggression: i32,
    pub material: i32,
    pub structure: i32,
    pub trade: i32,
}

const CHECK_POINTS: i32 = 50;
const KING_ZONE_POINTS: i32 = 12;
const KING_ZONE_CAP: i32 = 36;
const SACRIFICE_CAP: i32 = 500;
const MATERIAL_CAP: i32 = 500;
const PAWN_EXCHANGE: i32 = -100;
const PAWN_LEVER: i32 = -40;
const PAWN_BYPASS: i32 = 60;
const EQUAL_TRADE: i32 = 100;
const TRADE_OFFER: i32 = 30;
/// Two pieces count as "of equal value" within this margin (so a bishop
/// for a knight is an even trade).
const EQUAL_MARGIN: i32 = 30;

/// Squares attacked by a piece of type `pt` and colour `c` on `sq`.
fn attacks_from(pt: PieceType, c: Color, sq: Square, occ: Bitboard) -> Bitboard {
    match pt {
        PieceType::Pawn => pawn_attacks(c, sq),
        PieceType::Knight => knight_attacks(sq),
        PieceType::Bishop => bishop_attacks(sq, occ),
        PieceType::Rook => rook_attacks(sq, occ),
        PieceType::Queen => bishop_attacks(sq, occ) | rook_attacks(sq, occ),
        PieceType::King => king_attacks(sq),
    }
}

/// The style points of the legal move `m` in `pos`.
pub fn style_features(pos: &Position, m: Move) -> StyleFeatures {
    let mut f = StyleFeatures::default();
    if m.is_null() {
        return f;
    }
    let us = pos.side_to_move();
    let them = us.flip();
    let from = m.from_sq();
    let to = m.to_sq();
    let Some(mover) = pos.piece_type_on(from) else {
        return f;
    };
    let placed = m.promotion().unwrap_or(mover);
    let exchange = see(pos, m);
    let their_pawns = pos.pieces(them, PieceType::Pawn);
    let captured = if m.is_en_passant() {
        Some(PieceType::Pawn)
    } else if m.is_capture() {
        pos.piece_type_on(to)
    } else {
        None
    };

    let mut after = pos.clone();
    after.make_move(m);
    let occ_after = after.occupied();

    // ----- aggression -----------------------------------------------------
    if after.in_check() {
        f.aggression += CHECK_POINTS;
    }
    let their_king = pos.king_square(them);
    let zone = king_attacks(their_king);
    let before = attacks_from(mover, us, from, pos.occupied()) & zone;
    let now = attacks_from(placed, us, to, occ_after) & zone;
    f.aggression += (KING_ZONE_POINTS * popcount(now & !before)).min(KING_ZONE_CAP);
    if exchange < 0 {
        f.aggression += (-exchange).min(SACRIFICE_CAP) / 10;
    }

    // ----- materialism ----------------------------------------------------
    f.material = exchange.clamp(-MATERIAL_CAP, MATERIAL_CAP) / 5;

    // ----- structure ------------------------------------------------------
    if mover == PieceType::Pawn {
        if captured == Some(PieceType::Pawn) {
            f.structure = PAWN_EXCHANGE;
        } else if captured.is_none() && m.promotion().is_none() {
            // Contact between the moved pawn and enemy pawns, before and
            // after: a new contact offers an exchange, leaving one closes
            // the position.
            let contact_before = pawn_attacks(us, from) & their_pawns != 0;
            let contact_after = pawn_attacks(us, to) & their_pawns != 0;
            if contact_after {
                f.structure = PAWN_LEVER;
            } else if contact_before {
                f.structure = PAWN_BYPASS;
            }
        }
    }

    // ----- trade ----------------------------------------------------------
    let value = |pt: PieceType| SEE_VALUE[pt.index()];
    let equal = |a: PieceType, b: PieceType| (value(a) - value(b)).abs() <= EQUAL_MARGIN;
    let is_piece = |pt: PieceType| pt != PieceType::Pawn && pt != PieceType::King;
    match captured {
        Some(victim) if is_piece(victim) && is_piece(mover) && equal(victim, mover) => {
            // A real exchange: the piece is taken back and nothing is won.
            if exchange.abs() <= EQUAL_MARGIN {
                f.trade = EQUAL_TRADE;
            }
        }
        None if is_piece(placed) && exchange >= 0 => {
            // A quiet move that offers an exchange: the moved piece now
            // attacks an enemy piece of the same value that it did not
            // attack before.
            let mut offered = false;
            let old_targets = attacks_from(mover, us, from, pos.occupied());
            let new_targets = attacks_from(placed, us, to, occ_after) & !old_targets;
            for sq in bits(new_targets & pos.color_bb(them)) {
                if let Some(target) = pos.piece_type_on(sq) {
                    if is_piece(target) && equal(target, placed) {
                        offered = true;
                    }
                }
            }
            if offered {
                f.trade = TRADE_OFFER;
            }
        }
        _ => {}
    }
    f
}

/// How well the legal move `m` in `pos` fits `personality`: higher is a
/// better fit, 0 for a neutral personality or an indifferent move.
pub fn style_affinity(pos: &Position, m: Move, personality: &Personality) -> i32 {
    let p = personality.clamped();
    if p.aggression == 0 && p.materialism == 0 && p.structure == 0 && p.trade == 0 {
        return 0;
    }
    let f = style_features(pos, m);
    (p.aggression * f.aggression
        + p.materialism * f.material
        + p.structure * f.structure
        + p.trade * f.trade)
        / 100
}

#[cfg(test)]
mod tests {
    use super::*;

    fn features(fen: &str, uci: &str) -> StyleFeatures {
        let pos = Position::from_fen(fen).unwrap();
        let m = pos.parse_uci_move(uci).unwrap_or_else(|| panic!("illegal {uci} in {fen}"));
        style_features(&pos, m)
    }

    fn affinity(fen: &str, uci: &str, p: &Personality) -> i32 {
        let pos = Position::from_fen(fen).unwrap();
        let m = pos.parse_uci_move(uci).unwrap();
        style_affinity(&pos, m, p)
    }

    /// Two Knights Defence after 1.e4 e5 2.Nf3 Nc6 3.Bc4 Nf6.
    const ITALIAN: &str = "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4";

    #[test]
    fn aggression_likes_checks_king_zone_attacks_and_sacrifices() {
        // Bxf7+ is a check, attacks squares next to the king and gives up
        // the bishop for a pawn.
        let sac = features(ITALIAN, "c4f7");
        assert!(sac.aggression >= CHECK_POINTS + 20, "{sac:?}");
        assert!(sac.material < 0);
        // A quiet developing move has none of that.
        let quiet = features(ITALIAN, "d2d3");
        assert_eq!(quiet.aggression, 0);
        assert_eq!(quiet.material, 0);
        // Ng5 newly attacks f7 next to the king.
        let ng5 = features(ITALIAN, "f3g5");
        assert_eq!(ng5.aggression, KING_ZONE_POINTS);

        let attacker = Personality { aggression: 200, ..Personality::NEUTRAL };
        let timid = Personality { aggression: -200, ..Personality::NEUTRAL };
        assert!(affinity(ITALIAN, "c4f7", &attacker) > affinity(ITALIAN, "f3g5", &attacker));
        assert!(affinity(ITALIAN, "f3g5", &attacker) > affinity(ITALIAN, "d2d3", &attacker));
        assert!(affinity(ITALIAN, "c4f7", &timid) < affinity(ITALIAN, "d2d3", &timid));
    }

    #[test]
    fn materialism_likes_winning_and_keeping_material() {
        // Nxe5 takes a pawn that the c6 knight defends.
        let fen = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3";
        let grab = features(fen, "f3e5");
        assert_eq!(grab.material, (100 - 320) / 5);
        // A free pawn.
        let free = features("4k3/8/8/4p3/8/5N2/8/4K3 w - - 0 1", "f3e5");
        assert_eq!(free.material, 20);
        let greedy = Personality { materialism: 200, ..Personality::NEUTRAL };
        let generous = Personality { materialism: -200, ..Personality::NEUTRAL };
        assert!(affinity(fen, "f3e5", &greedy) < affinity(fen, "b1c3", &greedy));
        assert!(affinity(fen, "f3e5", &generous) > affinity(fen, "b1c3", &generous));
    }

    #[test]
    fn structure_avoids_pawn_exchanges() {
        // 1.e4 d5: taking is an exchange, pushing past closes the position,
        // d4 keeps the tension it did not create, c4 offers another one.
        let fen = "rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2";
        assert_eq!(features(fen, "e4d5").structure, PAWN_EXCHANGE);
        assert_eq!(features(fen, "e4e5").structure, PAWN_BYPASS);
        assert_eq!(features(fen, "c2c4").structure, PAWN_LEVER);
        assert_eq!(features(fen, "b1c3").structure, 0);
        assert_eq!(features(fen, "a2a3").structure, 0);
        let closed = Personality { structure: 200, ..Personality::NEUTRAL };
        let open = Personality { structure: -200, ..Personality::NEUTRAL };
        assert!(affinity(fen, "e4e5", &closed) > affinity(fen, "b1c3", &closed));
        assert!(affinity(fen, "b1c3", &closed) > affinity(fen, "e4d5", &closed));
        assert!(affinity(fen, "e4d5", &open) > affinity(fen, "e4e5", &open));
        // En passant is a pawn exchange too.
        assert_eq!(
            features("4k3/8/8/2pP4/8/8/8/4K3 w - c6 0 1", "d5c6").structure,
            PAWN_EXCHANGE
        );
    }

    #[test]
    fn trade_likes_equal_exchanges() {
        // Exchange variation of the Ruy Lopez: Bxc6 is bishop for knight.
        let fen = "r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4";
        assert_eq!(features(fen, "b5c6").trade, EQUAL_TRADE);
        assert_eq!(features(fen, "b5a4").trade, 0);
        // Winning a piece for nothing is not an exchange.
        assert_eq!(features("4k3/8/2n5/1B6/8/8/8/4K3 w - - 0 1", "b5c6").trade, 0);
        // Queen takes defended queen.
        assert_eq!(
            features("3qk3/2p5/8/8/8/8/8/3QK3 w - - 0 1", "d1d8").trade,
            EQUAL_TRADE
        );
        // A quiet move that offers a rook exchange on the open file.
        assert_eq!(
            features("3rk3/8/8/8/8/8/8/R3K3 w - - 0 1", "a1d1").trade,
            TRADE_OFFER
        );
        let trader = Personality { trade: 200, ..Personality::NEUTRAL };
        let keeper = Personality { trade: -200, ..Personality::NEUTRAL };
        assert!(affinity(fen, "b5c6", &trader) > affinity(fen, "b5a4", &trader));
        assert!(affinity(fen, "b5c6", &keeper) < affinity(fen, "b5a4", &keeper));
    }

    #[test]
    fn neutral_axes_contribute_nothing() {
        let other = Personality { contempt: 200, budget_habit: -200, ..Personality::NEUTRAL };
        for uci in ["c4f7", "d2d3", "f3g5", "e1g1"] {
            assert_eq!(affinity(ITALIAN, uci, &Personality::NEUTRAL), 0);
            assert_eq!(affinity(ITALIAN, uci, &other), 0);
        }
    }

    #[test]
    fn axes_combine_as_a_weighted_sum() {
        let pos = Position::from_fen(ITALIAN).unwrap();
        let m = pos.parse_uci_move("c4f7").unwrap();
        let f = style_features(&pos, m);
        let p = Personality {
            aggression: 150,
            materialism: -80,
            structure: 40,
            trade: 120,
            ..Personality::NEUTRAL
        };
        let want = (150 * f.aggression - 80 * f.material + 40 * f.structure + 120 * f.trade) / 100;
        assert_eq!(style_affinity(&pos, m, &p), want);
    }
}
