//! Unit tests of the heavy evaluation: the level table, every term on a
//! hand-made position, colour symmetry, and the plain evaluation without
//! heavy terms.

use super::*;
use crate::eval::{evaluate, evaluate_with, trace_with, GroupWeights, Personality};
use crate::rng::SplitMix64;

use crate::eval::tests::mirror::mirror_fen;

fn pos(fen: &str) -> Position {
    Position::from_fen(fen).unwrap_or_else(|e| panic!("bad FEN {fen}: {e}"))
}

/// The full knowledge player (positional 20, endgame 20).
fn full() -> EvalParams {
    EvalParams::knowledge_player(20, 20, &Personality::NEUTRAL, &GroupWeights::NEUTRAL)
}

/// Raw value of one term for (White, Black), all terms on.
fn term(fen: &str, t: HeavyTerm) -> (Score, Score) {
    let h = heavy_tally(&pos(fen), &full(), HeavyKnowledge::ALL);
    (h.total(t, Color::White), h.total(t, Color::Black))
}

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
    "k3r3/8/8/8/8/1b6/2B1N3/3QK3 w - - 0 1",
    "r1b2rk1/2q1b1pp/p2ppn2/1p6/3QP3/1BN1B3/PPP3PP/R4RK1 w - - 0 15",
    "5rk1/1ppb3p/p1pb4/6q1/3P1p1r/2P1R2P/PP1BQ1P1/5RKN w - - 0 1",
];

/// Positions from random games started at the sample positions.
fn random_positions(count: usize, seed: u64) -> Vec<Position> {
    let mut rng = SplitMix64::new(seed);
    let mut out = Vec::with_capacity(count);
    while out.len() < count {
        let mut p = pos(SAMPLE[rng.below(SAMPLE.len() as u64) as usize]);
        let plies = rng.below(40);
        for _ in 0..plies {
            let moves = p.legal_moves();
            if moves.is_empty() {
                break;
            }
            let m = moves.as_slice()[rng.below(moves.len() as u64) as usize];
            p.make_move(m);
        }
        out.push(p);
    }
    out
}

#[test]
fn the_level_table_only_grows() {
    assert_eq!(HeavyKnowledge::for_level(1).count(), 2);
    assert_eq!(HeavyKnowledge::for_level(10).count(), 7);
    assert_eq!(HeavyKnowledge::for_level(20), HeavyKnowledge::ALL);
    assert_eq!(HeavyKnowledge::for_level(0), HeavyKnowledge::for_level(1));
    assert_eq!(HeavyKnowledge::for_level(99), HeavyKnowledge::ALL);
    for level in 1..20u8 {
        let a = HeavyKnowledge::for_level(level).mask();
        let b = HeavyKnowledge::for_level(level + 1).mask();
        assert_eq!(a & b, a, "level {} drops a term", level + 1);
    }
    let names: Vec<&str> = HeavyTerm::ALL.iter().map(|t| t.name()).collect();
    let mut sorted = names.clone();
    sorted.sort_unstable();
    sorted.dedup();
    assert_eq!(sorted.len(), HEAVY_TERMS);
    for (i, t) in HeavyTerm::ALL.iter().enumerate() {
        assert_eq!(t.index(), i);
    }
    // The regular knowledge is four steps up: positional 10 uses step 14
    // (fully refined piece-square tables), 1 uses step 10, 20 stays at 20.
    let k = |p: u8| *EvalParams::knowledge_player(p, 10, &Personality::NEUTRAL, &GroupWeights::NEUTRAL).knowledge();
    assert_eq!(k(10), Knowledge::for_level(14));
    assert_eq!(k(1), Knowledge::for_level(10));
    assert_eq!(k(18), Knowledge::for_level(20));
    assert_eq!(k(20), Knowledge::for_level(20));
    assert!(k(1).needs_attacks(), "every knowledge player has the attack maps");
}

#[test]
fn without_heavy_terms_the_evaluation_is_the_plain_one() {
    let params = [
        EvalParams::standard(),
        EvalParams::full(),
        EvalParams::knowledge_player(10, 10, &Personality::NEUTRAL, &GroupWeights::NEUTRAL),
        EvalParams::new(3, 5, &Personality { aggression: 120, ..Personality::NEUTRAL }, &GroupWeights::NEUTRAL),
    ];
    for (i, p) in random_positions(10_000, 7).iter().enumerate() {
        let params = &params[i % params.len()];
        assert_eq!(evaluate_with(p, params, &HeavyKnowledge::NONE), evaluate(p, params), "{}", p.to_fen());
    }
}

#[test]
fn the_heavy_evaluation_is_colour_symmetric() {
    let mut fens: Vec<String> = SAMPLE.iter().map(|s| s.to_string()).collect();
    fens.extend(random_positions(600, 11).iter().map(|p| p.to_fen()));
    let personality = Personality { aggression: 170, materialism: -90, structure: 60, ..Personality::NEUTRAL };
    for level in [1u8, 6, 10, 15, 20] {
        let params = EvalParams::knowledge_player(level, 14, &personality, &GroupWeights::NEUTRAL);
        let heavy = HeavyKnowledge::for_level(level);
        for fen in &fens {
            let m = mirror_fen(fen);
            for player in [Color::White, Color::Black] {
                let here = params.clone().for_player(player);
                let there = params.clone().for_player(player.flip());
                assert_eq!(
                    evaluate_with(&pos(fen), &here, &heavy),
                    evaluate_with(&pos(&m), &there, &heavy),
                    "level {level}: {fen} / {m}"
                );
            }
            // Every term on its own, too (raw values, colours swapped).
            let a = heavy_tally(&pos(fen), &params, HeavyKnowledge::ALL);
            let b = heavy_tally(&pos(&m), &params, HeavyKnowledge::ALL);
            for t in HeavyTerm::ALL {
                assert_eq!(a.total(t, Color::White), b.total(t, Color::Black), "{} {fen}", t.name());
            }
        }
    }
}

#[test]
fn the_trace_matches_the_evaluation() {
    let params = full().for_player(Color::White);
    for fen in SAMPLE {
        let p = pos(fen);
        let t = trace_with(&p, &params, &HeavyKnowledge::ALL);
        assert_eq!(t.side_to_move, evaluate_with(&p, &params, &HeavyKnowledge::ALL), "{fen}");
        // The heavy terms are part of the group values.
        let plain = trace_with(&p, &params, &HeavyKnowledge::NONE);
        let h = heavy_tally(&p, &params, HeavyKnowledge::ALL);
        for c in [Color::White, Color::Black] {
            let ci = c.index();
            let mut added = [Score::ZERO; 12];
            for term in HeavyTerm::ALL {
                added[term.group().index()] += h.term[term.index()][ci];
            }
            added[Group::Minors.index()] += h.hole_minors[ci];
            for g in Group::ALL {
                let (with, without) = if c == Color::White {
                    (t.groups[g.index()].white, plain.groups[g.index()].white)
                } else {
                    (t.groups[g.index()].black, plain.groups[g.index()].black)
                };
                assert_eq!(with, without + added[g.index()], "{fen} {g:?}");
            }
        }
        let lines = trace_lines(&p, &params, HeavyKnowledge::for_level(10));
        assert_eq!(lines.len(), 7);
        assert!(lines[0].starts_with("heavy pawn_islands white "), "{lines:?}");
    }
}

#[test]
fn pawn_islands() {
    // White: a, c, e-f, h = four islands; Black: one.
    let (w, b) = term("4k3/ppp5/8/8/8/8/P1P1PP1P/4K3 w - - 0 1", HeavyTerm::PawnIslands);
    assert_eq!((w, b), (s(-24, -36), Score::ZERO));
}

#[test]
fn king_tropism() {
    // Queen e5 (distance 3 to g8): 4 x 3; knight f5 (distance 3): 4 x 2.
    let (w, b) = term("6k1/8/8/4QN2/8/8/8/K7 w - - 0 1", HeavyTerm::KingTropism);
    assert_eq!((w, b), (s(20, 0), Score::ZERO));
}

#[test]
fn rook_coordination() {
    // Rooks a1 and d1 see each other; rook d1 and queen d3 on the open
    // d-file.
    let (w, b) = term("6k1/pp4pp/8/8/8/3Q4/PP4PP/R2R2K1 w - - 0 1", HeavyTerm::RookCoordination);
    assert_eq!((w, b), (s(18, 10), Score::ZERO));
    // A pawn on the d-file closes it.
    let (w, _) = term("6k1/pp1p2pp/8/8/8/3Q4/PP4PP/R2R2K1 w - - 0 1", HeavyTerm::RookCoordination);
    assert_eq!(w, s(8, 4));
}

#[test]
fn loose_pieces() {
    // Knight a4 is not defended, bishop e3 is (pawn f2).
    let (w, b) = term("4k3/8/8/8/N7/4B3/5P2/4K3 w - - 0 1", HeavyTerm::LoosePieces);
    assert_eq!((w, b), (s(-6, -4), Score::ZERO));
}

#[test]
fn king_defenders() {
    // Knight f3 and bishop e2 are within two squares of the king; c3 is not.
    let (w, b) = term("4k3/8/8/8/8/2N2N2/4B3/6K1 w - - 0 1", HeavyTerm::KingDefenders);
    assert_eq!((w, b), (s(12, 0), Score::ZERO));
}

#[test]
fn holes() {
    // No pawn on the files next to c-f: all eight camp squares are holes
    // for both sides, and a black knight sits on d4.
    let (w, b) = term("4k3/8/8/8/3n4/8/P6P/4K3 w - - 0 1", HeavyTerm::Holes);
    assert_eq!((w, b), (s(-54, -24), s(-40, -16)));
    // The pawns of the start position defend every camp square.
    let (w, b) = term("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", HeavyTerm::Holes);
    assert_eq!((w, b), (Score::ZERO, Score::ZERO));
}

#[test]
fn central_control() {
    // Knight f3: d4 and e5 (2 x 3); pawn e3: d4 (4).
    let (w, b) = term("4k3/8/8/8/8/4PN2/8/4K3 w - - 0 1", HeavyTerm::CentralControl);
    assert_eq!((w, b), (s(10, 0), Score::ZERO));
}

#[test]
fn bishop_diagonals() {
    // Bishop c3 sees d4 and e5; the pair with four pawns on the board.
    let (w, b) = term("4k3/pp6/8/8/8/2B5/PP6/4KB2 w - - 0 1", HeavyTerm::BishopDiagonals);
    assert_eq!((w, b), (s(20, 16), Score::ZERO));
}

#[test]
fn pins() {
    // Knight e2 pinned to the king by the rook, bishop c2 pinned to the
    // queen by the bishop.
    let fen = "k3r3/8/8/8/8/1b6/2B1N3/3QK3 w - - 0 1";
    let (w, b) = term(fen, HeavyTerm::Pins);
    assert_eq!((w, b), (s(-28, -18), Score::ZERO));
    // The pinned knight has no move left: its mobility is that of zero
    // squares instead of six.
    let k = *full().knowledge();
    let (w, b) = term(fen, HeavyTerm::PinnedMobility);
    let expect = mobility_value(&k, PieceType::Knight, 0) - mobility_value(&k, PieceType::Knight, 6);
    assert_eq!((w, b), (expect, Score::ZERO));
    assert!(expect.mg < 0 && expect.eg < 0);
    // A rook pinned on its file keeps the squares of the file.
    let (w, _) = term("k3r3/8/8/8/8/8/4R3/4K3 w - - 0 1", HeavyTerm::PinnedMobility);
    let full_count = popcount(rook_attacks(12, pos("k3r3/8/8/8/8/8/4R3/4K3 w - - 0 1").occupied()) & !bit(4));
    let expect = mobility_value(&k, PieceType::Rook, 6) - mobility_value(&k, PieceType::Rook, full_count);
    assert_eq!(w, expect);
}

#[test]
fn see_threats() {
    // The black knight on d5 hangs to the pawn: worth half of it while
    // White is to move, an eighth while Black is.
    let (w, b) = term("4k3/8/8/3n4/4P3/8/8/4K3 w - - 0 1", HeavyTerm::SeeThreats);
    assert_eq!((w, b), (Score::ZERO, s(-160, -160)));
    let (w, b) = term("4k3/8/8/3n4/4P3/8/8/4K3 b - - 0 1", HeavyTerm::SeeThreats);
    assert_eq!((w, b), (Score::ZERO, s(-40, -40)));
    // A defended pawn attacked by a rook is no threat.
    let (w, _) = term("4k3/8/8/3r4/8/3P4/2P5/4K3 b - - 0 1", HeavyTerm::SeeThreats);
    assert_eq!(w, Score::ZERO);
}

#[test]
fn safe_pawn_pushes() {
    // e2-e3 is safe, d2-d3 runs into the pawn on e4, e4-e3 into d2.
    let (w, b) = term("4k3/8/8/8/4p3/8/3PP3/4K3 w - - 0 1", HeavyTerm::SafePawnPushes);
    assert_eq!((w, b), (s(2, 3), Score::ZERO));
}

#[test]
fn capture_gain_matches_see_for_the_side_to_move() {
    for p in random_positions(400, 3) {
        for &m in p.legal_moves().iter() {
            if m.is_capture() && !m.is_en_passant() && !m.is_promotion() {
                assert_eq!(capture_gain(&p, m.from_sq(), m.to_sq()), crate::eval::see(&p, m), "{} {}", p.to_fen(), m);
            }
        }
    }
}
