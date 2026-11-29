//! Tests of the plan features (`eval::plan`): the plan chosen in
//! hand-made positions, colour symmetry, the plan term and `fits`.

use super::*;
use crate::eval::{evaluate, evaluate_with, EvalParams, EVAL_LIMIT};
use crate::family::planner::state::choose;
use crate::rng::SplitMix64;

use crate::eval::tests::mirror::mirror_fen;

fn pos(fen: &str) -> Position {
    Position::from_fen(fen).unwrap_or_else(|e| panic!("bad FEN {fen}: {e}"))
}

/// The plan a noiseless player without a current plan chooses.
fn chosen(fen: &str) -> Option<(PlanId, Target)> {
    let p = pos(fen);
    choose(&analyse(&p, p.side_to_move()).suit, None, None, |_| 0)
}

fn sq(name: &str) -> Square {
    crate::types::parse_square(name).unwrap()
}

/// Opposite castling, White's pieces aimed at the king on g8, g- and
/// h-pawns on the fourth rank.
const ATTACK: &str = "r1b2rk1/pp1nqppp/2p1p3/3pP1NQ/3P2PP/2PB4/PP3P2/2KR3R w - - 0 15";
/// Black's isolated d-pawn, no rooks.
const IQP: &str = "3q2k1/pp3ppp/2n1bn2/3p4/8/2N1BN2/PP3PPP/3Q2K1 w - - 0 15";
/// White is a knight up.
const PIECE_UP: &str = "4k3/pp3ppp/2n5/8/3N4/2N5/PP3PPP/4K3 w - - 0 30";
/// Three open files and four rooks.
const FILES_OPEN: &str = "r4rk1/pp3ppp/2n1b3/8/8/2N1B3/PP3PPP/R4RK1 w - - 0 15";
/// d5 is a hole of Black's that the knight on c3 reaches.
const OUTPOST: &str = "3q2k1/pp2bppp/5n2/4p3/4P3/2N5/PP2BPPP/3Q2K1 w - - 0 12";
/// White's king under fire from queen and bishop, material down.
const UNDER_FIRE: &str = "6k1/ppp2ppp/8/8/3n1q2/6Pb/PPP2P1P/3Q2K1 w - - 0 25";
/// Pawn levers in the centre.
const LEVER: &str = "r1bqkb1r/pp3ppp/2n1pn2/2pp4/3P4/2P1PN2/PP1N1PPP/R1BQKB1R w KQkq - 0 6";

const SAMPLE: [&str; 12] = [
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
    "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9",
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "2r3k1/pp3ppp/2n1b3/3p4/3P4/2PB1N2/P4PPP/R5K1 b - - 4 20",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "r2q1rk1/pP1p2pp/Q4n2/bbp1p3/Np6/1B3NBn/pPPP1PPP/R3K2R b KQ - 0 1",
    "4rrk1/pp1n3p/3q2pQ/2p1pb2/2PP4/2P3N1/P2B2PP/4RRK1 b - - 7 19",
    ATTACK,
    OUTPOST,
    UNDER_FIRE,
];

/// Positions from random games started at the sample positions.
fn random_positions(count: usize, seed: u64) -> Vec<Position> {
    let mut rng = SplitMix64::new(seed);
    let mut out = Vec::with_capacity(count);
    while out.len() < count {
        let mut p = pos(SAMPLE[rng.below(SAMPLE.len() as u64) as usize]);
        for _ in 0..rng.below(40) {
            let moves = p.legal_moves();
            if moves.is_empty() {
                break;
            }
            p.make_move(moves.as_slice()[rng.below(moves.len() as u64) as usize]);
        }
        out.push(p);
    }
    out
}

#[test]
fn names_and_targets() {
    for p in PlanId::ALL {
        assert_eq!(PlanId::from_name(p.name()), Some(p));
        assert_eq!(PlanId::ALL[p.index()], p);
    }
    assert_eq!(plan_name(None), "none");
    assert_eq!(Target::Square(sq("g8")).text(), "sq:g8");
    assert_eq!(Target::File(4).text(), "file:e");
    assert_eq!(Target::QueenWing.text(), "wing:q");
    assert_eq!(Target::None.text(), "-");
    assert_eq!(Target::Square(sq("d6")).flipped(), Target::Square(sq("d3")));
}

#[test]
fn hand_made_positions_get_their_plan() {
    let cases: [(&str, PlanId, Target); 7] = [
        (ATTACK, PlanId::KingsideAttack, Target::Square(sq("g8"))),
        (IQP, PlanId::WeakPawn, Target::Square(sq("d5"))),
        (PIECE_UP, PlanId::TradeDown, Target::None),
        (FILES_OPEN, PlanId::OpenFile, Target::File(3)),
        (OUTPOST, PlanId::Outpost, Target::Square(sq("d5"))),
        (UNDER_FIRE, PlanId::Consolidate, Target::Square(sq("g1"))),
        (LEVER, PlanId::CentralBreak, Target::Square(sq("e4"))),
    ];
    for (fen, plan, target) in cases {
        assert_eq!(chosen(fen), Some((plan, target)), "{fen}: {:?}", analyse(&pos(fen), pos(fen).side_to_move()).suit);
        // The same plan for Black in the mirrored position, target flipped.
        assert_eq!(chosen(&mirror_fen(fen)), Some((plan, target.flipped())), "mirror of {fen}");
    }
    // Bare kings: no plan applies.
    assert_eq!(chosen("8/8/4k3/8/8/4K3/8/8 w - - 0 1"), None);
}

#[test]
fn suitability_follows_the_table() {
    let p = pos(ATTACK);
    let a = analyse(&p, Color::White);
    // 40 + 10 x 3 attackers (Ng5, Qh5, Bd3) + 8 x 2 storming pawns, the
    // enemy shelter is still positive, the own king is on the queen side.
    assert_eq!(a.suit[PlanId::KingsideAttack.index()], Some((86, Target::Square(sq("g8")))));
    // The weak pawn: 45 + 10 x 2 attackers (Nc3, Qd1) + 10 (half-open).
    let p = pos(IQP);
    assert_eq!(analyse(&p, Color::White).suit[PlanId::WeakPawn.index()], Some((75, Target::Square(sq("d5")))));
    // A knight up (D = 320, phase 3): 20 + (320 - 100) / 4 + 10 x 13 / 4.
    let p = pos(PIECE_UP);
    let s = analyse(&p, Color::White).suit[PlanId::TradeDown.index()];
    assert_eq!(s, Some((20 + 55 + 32, Target::None)));
    // Black, a knight down, consolidates.
    assert!(analyse(&p, Color::Black).suit[PlanId::Consolidate.index()].is_some());
    assert!(analyse(&p, Color::Black).suit[PlanId::TradeDown.index()].is_none());
}

#[test]
fn analysis_and_terms_are_colour_symmetric() {
    for p in random_positions(400, 7) {
        let fen = p.to_fen();
        let m = pos(&mirror_fen(&fen));
        for us in [Color::White, Color::Black] {
            let a = analyse(&p, us);
            let b = analyse(&m, us.flip());
            for plan in PlanId::ALL {
                let (sa, sb) = (a.suit[plan.index()], b.suit[plan.index()]);
                assert_eq!(sa.map(|(s, t)| (s, t.flipped())), sb, "{fen} {us:?} {}", plan.name());
                if let Some((_, t)) = sa {
                    assert_eq!(progress(&p, us, plan, t), progress(&m, us.flip(), plan, t.flipped()), "{fen}");
                    assert_eq!(a.holds(plan, t).map(Target::flipped), b.holds(plan, t.flipped()));
                }
            }
        }
        // `fits` of every legal move, for every plan the side to move has.
        let us = p.side_to_move();
        let a = analyse(&p, us);
        for plan in PlanId::ALL {
            let Some((_, t)) = a.suit[plan.index()] else {
                continue;
            };
            for &mv in p.legal_moves().iter() {
                let flipped = Move::new(mv.from_sq() ^ 56, mv.to_sq() ^ 56, mv.flag());
                assert_eq!(fits(plan, t, &p, mv), fits(plan, t.flipped(), &m, flipped), "{fen} {}", mv.to_uci());
            }
        }
    }
}

#[test]
fn the_plan_term_is_capped_and_added_after_the_rules() {
    let params = EvalParams::new(10, 10, &crate::eval::Personality::NEUTRAL, &crate::eval::GroupWeights::NEUTRAL);
    for p in random_positions(300, 11) {
        let plain = evaluate(&p, &params);
        for colour in [Color::White, Color::Black] {
            assert_eq!(evaluate_with(&p, &params, &PlanEval::none(colour)), plain);
            let a = analyse(&p, colour);
            for plan in PlanId::ALL {
                let Some((_, t)) = a.suit[plan.index()] else {
                    continue;
                };
                let v = progress(&p, colour, plan, t);
                assert!(v.abs() <= PLAN_TERM_CAP);
                let pe = PlanEval { plan: Some((plan, t)), colour, permille: PLAN_EVAL_PERMILLE, opp: None };
                let with = evaluate_with(&p, &params, &pe);
                // Side to move's view: the planner's term with its sign.
                let sign = if p.side_to_move() == colour { 1 } else { -1 };
                if plain.abs() < PLAN_DECIDED_CP - PLAN_TERM_CAP {
                    assert_eq!(with, plain + sign * v, "{} {}", p.to_fen(), plan.name());
                }
                assert!(with.abs() <= EVAL_LIMIT);
                // The opponent's term counts against the planner.
                let opp = PlanEval { plan: None, colour: colour.flip(), permille: 1000, opp: Some((plan, t, 500)) };
                if plain.abs() < PLAN_DECIDED_CP - PLAN_TERM_CAP {
                    assert_eq!(evaluate_with(&p, &params, &opp), plain + sign * (v * 500 / 1000));
                }
            }
        }
    }
    // A decided position gets no plan term.
    let p = pos("4k3/8/8/8/8/8/8/QQQ1K3 w - - 0 1");
    let pe = PlanEval {
        plan: Some((PlanId::TradeDown, Target::None)),
        colour: Color::White,
        permille: PLAN_EVAL_PERMILLE,
        opp: None,
    };
    assert_eq!(evaluate_with(&p, &params, &pe), evaluate(&p, &params));
}

fn fit(fen: &str, plan: PlanId, target: Target, uci: &str) -> bool {
    let p = pos(fen);
    let m = p.parse_uci_move(uci).unwrap_or_else(|| panic!("{uci} illegal in {fen}"));
    fits(plan, target, &p, m)
}

#[test]
fn moves_that_fit_each_plan() {
    let k = (PlanId::KingsideAttack, Target::Square(sq("g8")));
    assert!(fit(ATTACK, k.0, k.1, "f2f4"), "pawn storm");
    assert!(fit(ATTACK, k.0, k.1, "d1g1"), "rook to the g-file");
    assert!(fit(ATTACK, k.0, k.1, "g5h7"), "takes a shield pawn");
    assert!(!fit(ATTACK, k.0, k.1, "a2a3"));
    assert!(!fit(ATTACK, k.0, k.1, "c1b1"));

    let w = (PlanId::WeakPawn, Target::Square(sq("d5")));
    assert!(fit(IQP, w.0, w.1, "c3d5"), "takes the target");
    assert!(fit(IQP, w.0, w.1, "f3d4"), "blockades it");
    assert!(!fit(IQP, w.0, w.1, "d1b3"), "the queen attacked it already");
    assert!(!fit(IQP, w.0, w.1, "a2a3"));

    let t = (PlanId::TradeDown, Target::None);
    assert!(fit(PIECE_UP, t.0, t.1, "d4c6"), "knight for knight");
    assert!(!fit(PIECE_UP, t.0, t.1, "a2a3"));
    assert!(!fit(PIECE_UP, t.0, t.1, "d4b5"));
    // A quiet move that offers an exchange of equal pieces (bishop for
    // knight counts as equal).
    let quiet = "4k3/pp3ppp/2n5/8/8/2N5/PP1B1PPP/4K3 w - - 0 30";
    for uci in ["d2f4", "c3b5", "c3d5"] {
        assert!(!fit(quiet, t.0, t.1, uci), "{uci} offers no exchange");
    }
    assert!(fit("4k3/pp3ppp/2n5/8/8/2N5/PPB2PPP/4K3 w - - 0 30", t.0, t.1, "c2a4"));

    let f = (PlanId::OpenFile, Target::File(3));
    assert!(fit(FILES_OPEN, f.0, f.1, "a1d1"));
    assert!(!fit(FILES_OPEN, f.0, f.1, "f1e1"));
    assert!(!fit(FILES_OPEN, f.0, f.1, "a1c1"));

    let o = (PlanId::Outpost, Target::Square(sq("d5")));
    assert!(fit(OUTPOST, o.0, o.1, "c3d5"));
    assert!(!fit(OUTPOST, o.0, o.1, "c3b5"), "not closer");
    assert!(!fit(OUTPOST, o.0, o.1, "d1d4"));
    assert!(fit("3q2k1/pp2bppp/5n2/4p3/4P3/8/PP2BPPP/1N1Q2K1 w - - 0 12", o.0, o.1, "b1c3"), "closer");

    let c = (PlanId::Consolidate, Target::Square(sq("g1")));
    assert!(fit(UNDER_FIRE, c.0, c.1, "g3f4"), "takes an attacker");
    assert!(!fit(UNDER_FIRE, c.0, c.1, "a2a3"));

    let b = (PlanId::CentralBreak, Target::Square(sq("e4")));
    assert!(fit(LEVER, b.0, b.1, "d4c5"), "pawn takes pawn");
    assert!(fit(LEVER, b.0, b.1, "c3c4"), "lever");
    assert!(!fit(LEVER, b.0, b.1, "a2a3"));

    let q = (PlanId::QueensideAdvance, Target::QueenWing);
    assert!(fit(OUTPOST, q.0, q.1, "a2a4"));
    assert!(!fit(OUTPOST, q.0, q.1, "g2g3"));
}

#[test]
fn holds_follows_the_target() {
    // The weak pawn is taken: the plan no longer holds.
    let p = pos(IQP);
    let a = analyse(&p, Color::White);
    assert_eq!(a.holds(PlanId::WeakPawn, Target::Square(sq("d5"))), Some(Target::Square(sq("d5"))));
    let mut after = p.clone();
    for uci in ["c3d5", "f6d5"] {
        let m = after.parse_uci_move(uci).unwrap();
        after.make_move(m);
    }
    let a = analyse(&after, Color::White);
    assert_eq!(a.holds(PlanId::WeakPawn, Target::Square(sq("d5"))), None);
    // The king-side attack follows the king.
    let p = pos("r1b2r1k/pp1nqppp/2p1p3/3pP1NQ/3P2PP/2PB4/PP3P2/2KR3R w - - 0 15");
    let a = analyse(&p, Color::White);
    assert_eq!(a.holds(PlanId::KingsideAttack, Target::Square(sq("g8"))), Some(Target::Square(sq("h8"))));
    // An outpost the knight has reached still holds (the knight keeps it);
    // a square the enemy can attack with a pawn does not.
    let p = pos("3q2k1/pp2bppp/5n2/3Np3/4P3/8/PP2BPPP/3Q2K1 b - - 1 12");
    let a = analyse(&p, Color::White);
    assert_eq!(a.holds(PlanId::Outpost, Target::Square(sq("d5"))), Some(Target::Square(sq("d5"))));
    let p = pos("3q2k1/pp3ppp/4bn2/3Np3/4P3/8/PP2BPPP/3Q2K1 b - - 1 12");
    assert_eq!(analyse(&p, Color::White).holds(PlanId::Outpost, Target::Square(sq("d5"))), Some(Target::Square(sq("d5"))));
    let p = pos("3q2k1/pp2b1pp/4pn2/3Np3/4P3/8/PP2BPPP/3Q2K1 b - - 1 12");
    assert_eq!(analyse(&p, Color::White).holds(PlanId::Outpost, Target::Square(sq("d5"))), None);
    // A mismatched target never holds.
    assert_eq!(a.holds(PlanId::OpenFile, Target::Square(sq("d5"))), None);
}

#[test]
fn knight_distance_and_phase() {
    assert_eq!(knight_distance(sq("a1"), sq("a1")), 0);
    assert_eq!(knight_distance(sq("b1"), sq("c3")), 1);
    assert_eq!(knight_distance(sq("b1"), sq("d5")), 2);
    assert_eq!(knight_distance(sq("a1"), sq("h8")), 6);
    assert_eq!(knight_distance(sq("a1"), sq("b2")), 4);
    for a in 0..64u8 {
        for b in 0..64u8 {
            assert_eq!(knight_distance(a, b), knight_distance(b, a));
        }
    }
    assert_eq!(phase(&Position::startpos()), 24);
    assert_eq!(phase(&pos(PIECE_UP)), 3);
    assert_eq!(ranks_from(Color::White, 3), !0u64 << 24);
    assert_eq!(ranks_from(Color::Black, 3), !0u64 >> 24);
}

