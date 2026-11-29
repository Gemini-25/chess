//! Rules tests: FEN round trips, SAN, draw detection, castling, en passant
//! and Zobrist consistency. Expected values were produced with python-chess
//! 1.11.2 (a development-time oracle only).

use cec_engine::rng::SplitMix64;
use cec_engine::san::{line_to_san, move_to_san};
use cec_engine::{Position, Status, START_FEN};

fn pos(fen: &str) -> Position {
    Position::from_fen(fen).unwrap_or_else(|e| panic!("FEN {fen:?} rejected: {e}"))
}

fn play(p: &mut Position, moves: &str) {
    for text in moves.split_whitespace() {
        let m = p
            .parse_uci_move(text)
            .unwrap_or_else(|| panic!("{text} is not legal in {}", p.to_fen()));
        p.make_move(m);
    }
}

fn legal_names(p: &Position) -> Vec<String> {
    let mut names: Vec<String> = p.legal_moves().iter().map(|m| m.to_uci()).collect();
    names.sort();
    names
}

fn has_move(p: &Position, uci: &str) -> bool {
    legal_names(p).iter().any(|m| m == uci)
}

const PERFT_FENS: [&str; 6] = [
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
    "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
];

// ----- FEN ----------------------------------------------------------------

#[test]
fn fen_round_trips_unchanged() {
    let fens = [
        PERFT_FENS[0],
        PERFT_FENS[1],
        PERFT_FENS[2],
        PERFT_FENS[3],
        PERFT_FENS[4],
        PERFT_FENS[5],
        "rnbqkbnr/ppp1pppp/8/8/3pP3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 2",
        "rnbqkbnr/pp1ppppp/8/2pP4/8/8/PPP1PPPP/RNBQKBNR w KQkq c6 0 3",
        "4k3/8/8/2pP4/8/8/8/4K2B w - c6 0 2",
        "2r3k1/8/8/2pP4/8/8/8/2K5 w - c6 0 1",
        "8/8/8/1k1pP3/8/8/8/4K2B w - d6 0 1",
        "4k3/8/8/8/3pP3/8/8/4K2b b - e3 0 1",
        "k7/8/8/8/3pP3/8/8/3KR2r b - e3 0 1",
        "8/8/8/2k5/3Pp3/8/8/4K3 b - d3 0 1",
        "8/8/8/8/3Pp1k1/8/8/4K2B b - d3 0 1",
        "8/8/4k3/8/8/3RK3/8/8 w - - 99 80",
        "r3k2r/8/8/8/8/8/8/R3K2R b Kq - 12 345",
        "7k/5Q2/6K1/8/8/8/8/8 b - - 120 90",
    ];
    for fen in fens {
        assert_eq!(pos(fen).to_fen(), fen);
    }
    assert_eq!(Position::startpos().to_fen(), START_FEN);
}

#[test]
fn fen_is_normalised_like_python_chess() {
    // (input, python-chess board.fen())
    let cases = [
        // En-passant square without a legal capture is not printed.
        (
            "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1",
            "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
        ),
        // Capture would expose the king along the rank (two pawns leave it).
        ("8/8/8/K2pP2r/8/8/8/7k w - d6 0 1", "8/8/8/K2pP2r/8/8/8/7k w - - 0 1"),
        ("8/8/8/8/k2Pp2Q/8/8/3K4 b - d3 0 1", "8/8/8/8/k2Pp2Q/8/8/3K4 b - - 0 1"),
        ("8/8/8/8/R2pP2k/8/8/4K3 b - e3 0 1", "8/8/8/8/R2pP2k/8/8/4K3 b - - 0 1"),
        (
            "8/8/3p4/KPp4r/1R3p1k/8/4P1P1/8 w - c6 0 2",
            "8/8/3p4/KPp4r/1R3p1k/8/4P1P1/8 w - - 0 2",
        ),
        // Impossible en-passant squares are dropped.
        (
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq e6 0 1",
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        ),
        (
            "rnbqkbnr/pppp1ppp/8/4p3/8/8/PPPPPPPP/RNBQKBNR w KQkq e3 0 1",
            "rnbqkbnr/pppp1ppp/8/4p3/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        ),
        // Castling rights without king/rook on the home squares are dropped.
        ("r3k2r/8/8/8/8/8/8/4K2R w KQkq - 0 1", "r3k2r/8/8/8/8/8/8/4K2R w Kkq - 0 1"),
        ("4k3/8/8/8/8/8/8/R3K2R w KQkq - 3 9", "4k3/8/8/8/8/8/8/R3K2R w KQ - 3 9"),
        // Tolerant field count: 4 and 5 fields.
        (
            "rnbqkbnr/pp1ppppp/8/2pP4/8/8/PPP1PPPP/RNBQKBNR w KQkq c6",
            "rnbqkbnr/pp1ppppp/8/2pP4/8/8/PPP1PPPP/RNBQKBNR w KQkq c6 0 1",
        ),
        (
            "rnbqkbnr/pp1ppppp/8/2pP4/8/8/PPP1PPPP/RNBQKBNR w KQkq - 7",
            "rnbqkbnr/pp1ppppp/8/2pP4/8/8/PPP1PPPP/RNBQKBNR w KQkq - 7 1",
        ),
        // Extra whitespace, fullmove 0.
        (
            "  8/8/4k3/8/8/4K3/8/8   w  -  -  3  0 ",
            "8/8/4k3/8/8/4K3/8/8 w - - 3 1",
        ),
    ];
    for (input, expected) in cases {
        assert_eq!(pos(input).to_fen(), expected, "input {input:?}");
    }
}

#[test]
fn bad_fens_are_rejected() {
    let bad = [
        "",
        "8/8/8/8/8/8/8/8 w - - 0 1",                                    // no kings
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR",                   // 1 field
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq",            // 3 fields
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1 extra", // 7 fields
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP w KQkq - 0 1",               // 7 ranks
        "rnbqkbnr/pppppppp/9/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",      // bad digit
        "rnbqkbnr/pppppppp/7/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",      // short rank
        "rnbqkbnr/ppppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",     // long rank
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNX w KQkq - 0 1",      // bad piece
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR x KQkq - 0 1",      // bad side
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQxq - 0 1",      // bad castling
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq z9 0 1",     // bad ep
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - -1 1",     // bad clock
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 x",      // bad move no.
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKKNR w KQkq - 0 1",      // two kings
        "P3k3/8/8/8/8/8/8/4K3 w - - 0 1",                                // pawn on rank 8
        "4k3/8/8/8/8/8/8/p3K3 w - - 0 1",                                // pawn on rank 1
        "4k3/4Q3/8/8/8/8/8/4K3 w - - 0 1",                               // opponent in check
        "4k3/8/8/8/1b1pP3/8/3K4/8 b - e3 0 1",                           // opponent in check
        "8/8/8/8/8/8/8/Kk6 w - - 0 1",                                   // adjacent kings
        "QQQQQQQQ/QQQQQQQQ/Q7/8/8/8/8/K6k w - - 0 1",                    // 18 white pieces
        "4k3/8/8/8/8/PPPPPPPP/P7/4K3 w - - 0 1",                         // 9 pawns
    ];
    for fen in bad {
        assert!(Position::from_fen(fen).is_err(), "should reject {fen:?}");
    }
}

#[test]
fn huge_counters_are_clamped_not_fatal() {
    let p = pos("8/8/4k3/8/8/3RK3/8/8 w - - 99999999999999999999 99999999999999999999");
    assert_eq!(p.halfmove_clock(), 100_000);
    assert_eq!(p.fullmove_number(), 100_000);
    assert_eq!(p.status(), Status::Draw50Move);
}

// ----- SAN ----------------------------------------------------------------

#[test]
fn san_matches_python_chess() {
    // (fen, uci move, python-chess SAN)
    let cases = [
        ("1k6/8/8/8/4Q2Q/8/8/K6Q w - - 0 1", "h4e1", "Qh4e1"),
        ("1k6/8/8/8/4Q2Q/8/8/K6Q w - - 0 1", "h1e1", "Q1e1"),
        ("1k6/8/8/8/4Q2Q/8/8/K6Q w - - 0 1", "e4e1", "Qee1"),
        ("r1bqkbnr/pppppppp/2n5/8/8/5N2/PPPPPPPP/RNBQKB1R w KQkq - 2 2", "b1c3", "Nc3"),
        ("4k3/8/8/8/8/5N2/8/1N2K3 w - - 0 1", "b1d2", "Nbd2"),
        ("4k3/8/8/8/8/5N2/8/1N2K3 w - - 0 1", "f3d2", "Nfd2"),
        ("4k3/8/8/R7/8/8/8/R3K3 w - - 0 1", "a1a3", "R1a3"),
        ("4k3/8/8/R7/8/8/8/R3K3 w - - 0 1", "a5a3", "R5a3"),
        ("4k3/8/8/8/8/8/8/R3K2R w - - 0 1", "a1d1", "Rd1"),
        ("4k3/8/8/8/8/8/8/R3K2R w - - 0 1", "h1f1", "Rf1"),
        // The c3 knight is pinned, so no disambiguation is needed.
        ("4k3/8/8/8/1b6/2N3N1/8/4K3 w - - 0 1", "g3e4", "Ne4"),
        ("4k3/8/8/8/8/2N3N1/8/4K3 w - - 0 1", "g3e4", "Nge4"),
        ("rnbqkbnr/ppp1pppp/8/3pP3/8/8/PPPP1PPP/RNBQKBNR w KQkq d6 0 3", "e5d6", "exd6"),
        ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "e1g1", "O-O"),
        ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "e1c1", "O-O-O"),
        ("r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1", "e8c8", "O-O-O"),
        ("5k2/8/8/8/8/8/8/4K2R w K - 0 1", "e1g1", "O-O+"),
        ("3k4/8/8/8/8/8/8/R3K3 w Q - 0 1", "e1c1", "O-O-O+"),
        ("8/8/8/8/8/8/R7/R3K1k1 w Q - 0 1", "e1c1", "O-O-O#"),
        ("7k/4P3/8/8/8/8/8/4K3 w - - 0 1", "e7e8q", "e8=Q+"),
        ("7k/4P3/8/8/8/8/8/4K3 w - - 0 1", "e7e8n", "e8=N"),
        ("3r3k/4P3/8/8/8/8/8/4K3 w - - 0 1", "e7d8r", "exd8=R+"),
        ("r6k/1P4pp/8/8/8/8/8/4K3 w - - 0 1", "b7a8q", "bxa8=Q#"),
        ("6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1", "a1a8", "Ra8#"),
        ("rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq - 0 2", "d8h4", "Qh4#"),
        ("4k3/8/8/8/8/8/3p4/5K2 b - - 0 1", "d2d1q", "d1=Q+"),
        ("8/8/8/8/8/5k2/4p3/6K1 b - - 0 1", "e2e1b", "e1=B"),
        ("k7/8/8/8/8/8/8/1K1R3R w - - 0 1", "d1e1", "Rde1"),
        ("k7/8/8/8/8/8/8/1K1R3R w - - 0 1", "h1e1", "Rhe1"),
        ("3k4/8/8/8/2B1B3/8/2B5/3K4 w - - 0 1", "c4d5", "Bcd5"),
        ("3k4/8/8/8/2B1B3/8/2B5/3K4 w - - 0 1", "e4d5", "Bed5"),
        ("3k4/8/8/8/2B1B3/8/2B5/3K4 w - - 0 1", "c2d3", "B2d3"),
        ("3k4/8/8/8/2B1B3/8/2B5/3K4 w - - 0 1", "c4d3", "Bc4d3"),
        ("3k4/8/8/8/2B1B3/8/2B5/3K4 w - - 0 1", "e4d3", "Bed3"),
    ];
    for (fen, uci, expected) in cases {
        let mut p = pos(fen);
        let m = p
            .parse_uci_move(uci)
            .unwrap_or_else(|| panic!("{uci} not legal in {fen}"));
        assert_eq!(move_to_san(&mut p, m), expected, "{fen} {uci}");
        assert_eq!(p.to_fen(), pos(fen).to_fen(), "SAN must restore the position");
    }
}

#[test]
fn san_of_a_whole_game() {
    let mut p = Position::startpos();
    let ucis = "e2e4 e7e5 g1f3 b8c6 f1c4 g8f6 f3g5 d7d5 e4d5 c6a5 c4b5 c7c6 d5c6 b7c6 d1f3";
    let mut q = p.clone();
    play(&mut q, ucis);
    let moves = q.history_moves();
    let sans = line_to_san(&mut p, &moves);
    assert_eq!(
        sans.join(" "),
        "e4 e5 Nf3 Nc6 Bc4 Nf6 Ng5 d5 exd5 Na5 Bb5+ c6 dxc6 bxc6 Qf3"
    );
    assert_eq!(p.to_fen(), START_FEN);

    // Scholar's mate.
    let mut q = Position::startpos();
    play(&mut q, "e2e4 e7e5 d1h5 b8c6 f1c4 g8f6 h5f7");
    let sans = line_to_san(&mut Position::startpos(), &q.history_moves());
    assert_eq!(sans.join(" "), "e4 e5 Qh5 Nc6 Bc4 Nf6 Qxf7#");
    assert_eq!(q.status(), Status::Checkmate);
}

// ----- game status ----------------------------------------------------------

#[test]
fn status_matches_python_chess() {
    let cases = [
        ("8/8/4k3/8/8/4K3/8/8 w - - 0 1", "draw_insufficient"),
        ("8/8/4k3/8/8/3NK3/8/8 w - - 0 1", "draw_insufficient"),
        ("8/8/4k3/8/8/3BK3/8/8 b - - 0 1", "draw_insufficient"),
        // Bishops on the same square colour, one per side.
        ("8/5b2/4k3/8/8/3BK3/8/8 w - - 0 1", "draw_insufficient"),
        // Bishops on opposite colours.
        ("8/4b3/4k3/8/8/3BK3/8/8 w - - 0 1", "ongoing"),
        ("5b2/4b3/4k3/8/8/3BK3/2B5/1B6 w - - 0 1", "ongoing"),
        ("8/8/4k3/8/8/2NNK3/8/8 w - - 0 1", "ongoing"),
        ("8/8/4k1n1/8/8/3NK3/8/8 w - - 0 1", "ongoing"),
        ("8/8/4k3/8/8/2BNK3/8/8 w - - 0 1", "ongoing"),
        ("8/8/4k3/8/8/3PK3/8/8 w - - 0 1", "ongoing"),
        ("8/8/4k3/8/8/3RK3/8/8 w - - 0 1", "ongoing"),
        ("8/8/4k3/8/8/3QK3/8/8 w - - 0 1", "ongoing"),
        ("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1", "stalemate"),
        // Stalemate beats insufficient material.
        ("k7/8/1K1B4/8/8/8/8/8 b - - 0 1", "stalemate"),
        ("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1", "checkmate"),
        // Checkmate beats the 50-move rule.
        ("7k/6Q1/6K1/8/8/8/8/8 b - - 100 80", "checkmate"),
        ("8/8/4k3/8/8/3RK3/8/8 w - - 100 80", "draw_50move"),
        ("8/8/4k3/8/8/3RK3/8/8 w - - 99 80", "ongoing"),
        // Insufficient material beats the 50-move rule.
        ("8/8/4k3/8/8/3BK3/8/8 w - - 100 80", "draw_insufficient"),
        ("R6k/6pp/8/8/8/8/8/4K3 b - - 0 1", "checkmate"),
        ("7k/5Q2/6K1/8/8/8/8/8 b - - 120 90", "stalemate"),
        (START_FEN, "ongoing"),
    ];
    for (fen, expected) in cases {
        assert_eq!(pos(fen).status().as_str(), expected, "{fen}");
    }
}

#[test]
fn many_same_coloured_bishops_are_insufficient() {
    // Five bishops, all on dark squares, spread over both sides.
    let p = pos("8/8/3bk3/8/8/2B1K3/1B6/B1B5 w - - 0 1");
    assert!(p.is_insufficient_material());
    assert_eq!(p.status(), Status::DrawInsufficient);
    // One light-squared bishop makes mate possible.
    let p = pos("8/8/3bk3/8/8/2B1K3/1B6/BB6 w - - 0 1");
    assert!(!p.is_insufficient_material());
}

#[test]
fn fifty_move_rule_counts_and_resets() {
    let mut p = pos("8/8/4k3/8/8/3RK3/8/8 w - - 98 80");
    assert_eq!(p.status(), Status::Ongoing);
    play(&mut p, "d3d4");
    assert_eq!(p.halfmove_clock(), 99);
    assert_eq!(p.status(), Status::Ongoing);
    play(&mut p, "e6e7");
    assert_eq!(p.halfmove_clock(), 100);
    assert_eq!(p.status(), Status::Draw50Move);
    play(&mut p, "d4d5");
    assert_eq!(p.status(), Status::Draw50Move);

    // A pawn move resets the counter.
    let mut p = pos("8/8/4k3/8/8/3R1K2/4P3/8 w - - 99 80");
    play(&mut p, "e2e4");
    assert_eq!(p.halfmove_clock(), 0);
    assert_eq!(p.status(), Status::Ongoing);

    // A capture resets the counter.
    let mut p = pos("8/8/4k3/3n4/8/3RK3/8/8 w - - 99 80");
    play(&mut p, "d3d5");
    assert_eq!(p.halfmove_clock(), 0);
    assert_eq!(p.status(), Status::Ongoing);

    // Mate delivered by the move that reaches 100 is still mate.
    let mut p = pos("7k/8/6K1/8/8/8/8/5Q2 w - - 99 80");
    play(&mut p, "f1f8");
    assert_eq!(p.halfmove_clock(), 100);
    assert_eq!(p.status(), Status::Checkmate);
}

#[test]
fn threefold_repetition() {
    let mut p = Position::startpos();
    assert_eq!(p.repetition_count(), 1);
    play(&mut p, "g1f3 g8f6 f3g1 f6g8");
    assert_eq!(p.repetition_count(), 2);
    assert_eq!(p.status(), Status::Ongoing);
    play(&mut p, "g1f3 g8f6 f3g1");
    assert_eq!(p.repetition_count(), 2);
    assert_eq!(p.status(), Status::Ongoing);
    play(&mut p, "f6g8");
    assert_eq!(p.repetition_count(), 3);
    assert_eq!(p.status(), Status::DrawRepetition);
    // Fourth occurrence is still a draw; leaving the cycle is not.
    play(&mut p, "g1f3 g8f6 f3g1 f6g8");
    assert_eq!(p.repetition_count(), 4);
    assert_eq!(p.status(), Status::DrawRepetition);
    play(&mut p, "e2e4");
    assert_eq!(p.repetition_count(), 1);
    assert_eq!(p.status(), Status::Ongoing);
    // Taking moves back restores the counts.
    p.unmake_move();
    assert_eq!(p.repetition_count(), 4);
}

#[test]
fn repetition_needs_identical_castling_rights() {
    let mut p = pos("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1");
    // Same piece placement again, but all castling rights are gone.
    play(&mut p, "e1e2 e8e7 e2e1 e7e8");
    assert_eq!(p.to_fen(), "r3k2r/8/8/8/8/8/8/R3K2R w - - 4 3");
    assert_eq!(p.repetition_count(), 1);
    play(&mut p, "e1e2 e8e7 e2e1 e7e8");
    assert_eq!(p.repetition_count(), 2);
    assert_eq!(p.status(), Status::Ongoing);
    play(&mut p, "e1e2 e8e7 e2e1 e7e8");
    assert_eq!(p.repetition_count(), 3);
    assert_eq!(p.status(), Status::DrawRepetition);
}

#[test]
fn repetition_needs_identical_en_passant_rights() {
    let mut p = pos("4k3/8/8/8/3p4/8/4P3/4K2N w - - 0 1");
    play(&mut p, "e2e4");
    // A legal en-passant capture exists here, so the square is part of the key.
    assert_eq!(p.to_fen(), "4k3/8/8/8/3pP3/8/8/4K2N b - e3 0 1");
    let key_with_ep = p.key();
    play(&mut p, "e8d8 h1g3 d8e8 g3h1");
    assert_eq!(p.to_fen(), "4k3/8/8/8/3pP3/8/8/4K2N b - - 4 3");
    assert_ne!(p.key(), key_with_ep);
    assert_eq!(p.repetition_count(), 1);
    play(&mut p, "e8d8 h1g3 d8e8 g3h1");
    assert_eq!(p.repetition_count(), 2);
    play(&mut p, "e8d8 h1g3 d8e8 g3h1");
    assert_eq!(p.repetition_count(), 3);
    assert_eq!(p.status(), Status::DrawRepetition);
}

#[test]
fn double_push_without_capturer_does_not_change_the_key() {
    // After 1.e4 no black pawn can capture en passant: same key as the FEN
    // without an en-passant square, and the same position reached later by
    // other means counts as a repetition.
    let mut p = Position::startpos();
    play(&mut p, "e2e4");
    assert_eq!(p.to_fen(), "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1");
    assert_eq!(
        p.key(),
        pos("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1").key()
    );
    play(&mut p, "g8f6 g1f3 f6g8 f3g1");
    assert_eq!(p.repetition_count(), 2);
}

// ----- castling -------------------------------------------------------------

#[test]
fn castling_legality() {
    let p = pos("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1");
    assert!(has_move(&p, "e1g1") && has_move(&p, "e1c1"));
    let p = pos("r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1");
    assert!(has_move(&p, "e8g8") && has_move(&p, "e8c8"));

    // Through check (f1 attacked): only queenside.
    let p = pos("4kr2/8/8/8/8/8/8/R3K2R w KQ - 0 1");
    assert!(!has_move(&p, "e1g1") && has_move(&p, "e1c1"));
    // Into check (g1 attacked).
    let p = pos("4k1r1/8/8/8/8/8/8/R3K2R w KQ - 0 1");
    assert!(!has_move(&p, "e1g1") && has_move(&p, "e1c1"));
    // Out of check.
    let p = pos("4r1k1/8/8/8/8/8/8/R3K2R w KQ - 0 1");
    assert!(!has_move(&p, "e1g1") && !has_move(&p, "e1c1"));
    // d1 attacked: no queenside castling.
    let p = pos("3rk3/8/8/8/8/8/8/R3K2R w KQ - 0 1");
    assert!(has_move(&p, "e1g1") && !has_move(&p, "e1c1"));
    // Only b1 attacked: queenside castling is still legal.
    let p = pos("1r2k3/8/8/8/8/8/8/R3K2R w KQ - 0 1");
    assert!(has_move(&p, "e1c1"));
    // Pieces in between.
    let p = Position::startpos();
    assert!(!has_move(&p, "e1g1") && !has_move(&p, "e1c1"));
    let p = pos("r3k2r/8/8/8/8/8/8/RN2K1NR w KQkq - 0 1");
    assert!(!has_move(&p, "e1g1") && !has_move(&p, "e1c1"));
    // No right, no castling.
    let p = pos("r3k2r/8/8/8/8/8/8/R3K2R w kq - 0 1");
    assert!(!has_move(&p, "e1g1") && !has_move(&p, "e1c1"));
}

#[test]
fn castling_moves_the_rook_and_updates_rights() {
    let mut p = pos("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1");
    play(&mut p, "e1g1");
    assert_eq!(p.to_fen(), "r3k2r/8/8/8/8/8/8/R4RK1 b kq - 1 1");
    play(&mut p, "e8c8");
    assert_eq!(p.to_fen(), "2kr3r/8/8/8/8/8/8/R4RK1 w - - 2 2");
    p.unmake_move();
    p.unmake_move();
    assert_eq!(p.to_fen(), "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1");

    // A rook move loses one right, even if the rook comes back.
    let mut p = pos("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1");
    play(&mut p, "h1g1 h8g8 g1h1 g8h8");
    assert_eq!(p.to_fen(), "r3k2r/8/8/8/8/8/8/R3K2R w Qq - 4 3");
    assert!(!has_move(&p, "e1g1") && has_move(&p, "e1c1"));

    // Capturing a rook on its home square removes the opponent's right.
    let mut p = pos("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1");
    play(&mut p, "a1a8");
    assert_eq!(p.to_fen(), "R3k2r/8/8/8/8/8/8/4K2R b Kk - 0 1");
    let mut p = pos("r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1");
    play(&mut p, "h8h1");
    assert_eq!(p.to_fen(), "r3k3/8/8/8/8/8/8/R3K2r w Qq - 0 2");

    // A king move loses both rights.
    let mut p = pos("r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1");
    play(&mut p, "e8d8");
    assert_eq!(p.to_fen(), "r2k3r/8/8/8/8/8/8/R3K2R w KQ - 1 2");
}

// ----- en passant -------------------------------------------------------------

#[test]
fn en_passant_special_cases() {
    // (fen, ep move, legal?)
    let cases = [
        // Pinned along the rank through both pawns.
        ("8/8/8/K2pP2r/8/8/8/7k w - d6 0 1", "e5d6", false),
        ("8/8/8/8/k2Pp2Q/8/8/3K4 b - d3 0 1", "e4d3", false),
        ("8/8/8/8/R2pP2k/8/8/4K3 b - e3 0 1", "d4e3", false),
        ("8/8/3p4/KPp4r/1R3p1k/8/4P1P1/8 w - c6 0 2", "b5c6", false),
        // Ordinary and tricky legal captures.
        ("4k3/8/8/2pP4/8/8/8/4K2B w - c6 0 2", "d5c6", true),
        ("2r3k1/8/8/2pP4/8/8/8/2K5 w - c6 0 1", "d5c6", true),
        ("8/8/8/1k1pP3/8/8/8/4K2B w - d6 0 1", "e5d6", true),
        ("4k3/8/8/8/3pP3/8/8/4K2b b - e3 0 1", "d4e3", true),
        ("k7/8/8/8/3pP3/8/8/3KR2r b - e3 0 1", "d4e3", true),
        // The capture removes the checking pawn.
        ("8/8/8/2k5/3Pp3/8/8/4K3 b - d3 0 1", "e4d3", true),
        ("8/8/8/8/3Pp1k1/8/8/4K2B b - d3 0 1", "e4d3", true),
    ];
    for (fen, mv, legal) in cases {
        let p = pos(fen);
        assert_eq!(has_move(&p, mv), legal, "{fen} {mv}");
        // The FEN shows the square exactly when the capture is legal.
        assert_eq!(p.to_fen().split(' ').nth(3) != Some("-"), legal, "{fen}");
    }
}

#[test]
fn en_passant_capture_and_undo() {
    let mut p = pos("rnbqkbnr/ppp1pppp/8/3pP3/8/8/PPPP1PPP/RNBQKBNR w KQkq d6 0 3");
    let before = p.to_fen();
    let key = p.key();
    play(&mut p, "e5d6");
    assert_eq!(p.to_fen(), "rnbqkbnr/ppp1pppp/3P4/8/8/8/PPPP1PPP/RNBQKBNR b KQkq - 0 3");
    p.unmake_move();
    assert_eq!(p.to_fen(), before);
    assert_eq!(p.key(), key);

    // The right lapses after one move.
    let mut p = pos("rnbqkbnr/ppp1pppp/8/3pP3/8/8/PPPP1PPP/RNBQKBNR w KQkq d6 0 3");
    play(&mut p, "g1f3 g8f6");
    assert!(!has_move(&p, "e5d6"));
}

#[test]
fn promotions_generate_four_moves() {
    let p = pos("3r3k/4P3/8/8/8/8/8/4K3 w - - 0 1");
    let names = legal_names(&p);
    for m in ["e7e8q", "e7e8r", "e7e8b", "e7e8n", "e7d8q", "e7d8r", "e7d8b", "e7d8n"] {
        assert!(names.iter().any(|n| n == m), "{m} missing");
    }
    assert!(p.parse_uci_move("e7e8").is_none());
    assert!(p.parse_uci_move("e7e8k").is_none());
    let mut q = p.clone();
    play(&mut q, "e7d8n");
    assert_eq!(q.to_fen(), "3N3k/8/8/8/8/8/8/4K3 b - - 0 1");
    q.unmake_move();
    assert_eq!(q.to_fen(), p.to_fen());
}

#[test]
fn uci_move_parser_rejects_nonsense() {
    let p = Position::startpos();
    for bad in ["", "e2", "e2e", "e2e5", "e7e5", "e2e4q", "e2e4x", "0000", "a1a1", "é2e4", "e2e4e5", "E2E4", "i2i4"] {
        assert!(p.parse_uci_move(bad).is_none(), "{bad:?}");
    }
    assert!(p.parse_uci_move("e2e4").is_some());
    assert!(p.parse_uci_move("g1f3").is_some());
}

// ----- Zobrist ----------------------------------------------------------------

#[test]
fn zobrist_incremental_equals_recomputed_on_random_games() {
    let mut rng = SplitMix64::new(0xC0FFEE);
    let mut positions = 0u64;
    for fen in PERFT_FENS {
        for _game in 0..40 {
            let mut p = pos(fen);
            let root_key = p.key();
            let root_fen = p.to_fen();
            assert_eq!(p.key(), p.compute_key());
            let mut plies = 0;
            while plies < 250 {
                let moves = p.legal_moves();
                if moves.is_empty() {
                    break;
                }
                let m = moves.as_slice()[rng.below(moves.len() as u64) as usize];
                let before_key = p.key();
                let before_fen = p.to_fen();
                p.make_move(m);
                plies += 1;
                positions += 1;
                assert_eq!(p.key(), p.compute_key(), "after {m} from {before_fen}");
                // The key is a function of the FEN-visible state only.
                let reparsed = pos(&p.to_fen());
                assert_eq!(reparsed.key(), p.key(), "FEN {}", p.to_fen());
                assert_eq!(reparsed.to_fen(), p.to_fen());
                // make + unmake is the identity.
                p.unmake_move();
                assert_eq!(p.key(), before_key);
                assert_eq!(p.to_fen(), before_fen);
                p.make_move(m);
            }
            assert_eq!(p.history_len(), plies);
            for _ in 0..plies {
                p.unmake_move();
            }
            assert_eq!(p.key(), root_key);
            assert_eq!(p.to_fen(), root_fen);
        }
    }
    assert!(positions > 20_000, "only {positions} positions visited");
}

#[test]
fn zobrist_transpositions_share_a_key() {
    let mut a = Position::startpos();
    play(&mut a, "g1f3 g8f6 b1c3 b8c6");
    let mut b = Position::startpos();
    play(&mut b, "b1c3 b8c6 g1f3 g8f6");
    assert_eq!(a.key(), b.key());
    assert_eq!(a.to_fen(), b.to_fen());

    // Side to move, castling rights and en-passant rights all matter.
    let w = pos("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1");
    let bl = pos("r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1");
    let fewer = pos("r3k2r/8/8/8/8/8/8/R3K2R w KQk - 0 1");
    assert_ne!(w.key(), bl.key());
    assert_ne!(w.key(), fewer.key());
    let ep = pos("4k3/8/8/8/3pP3/8/8/4K3 b - e3 0 1");
    let no_ep = pos("4k3/8/8/8/3pP3/8/8/4K3 b - - 0 1");
    assert_ne!(ep.key(), no_ep.key());
    // Move counters are not part of the key.
    assert_eq!(
        pos("4k3/8/8/8/8/8/8/4K2R w K - 0 1").key(),
        pos("4k3/8/8/8/8/8/8/4K2R w K - 37 99").key()
    );
}

#[test]
fn null_move_round_trip() {
    let mut p = pos("rnbqkbnr/ppp1pppp/8/8/3pP3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 2");
    let fen = p.to_fen();
    let key = p.key();
    p.make_null_move();
    assert_eq!(p.key(), p.compute_key());
    assert_eq!(p.to_fen(), "rnbqkbnr/ppp1pppp/8/8/3pP3/8/PPPP1PPP/RNBQKBNR w KQkq - 1 3");
    p.unmake_move();
    assert_eq!(p.to_fen(), fen);
    assert_eq!(p.key(), key);
}

#[test]
fn evaluation_is_symmetric() {
    use cec_engine::eval::simple::evaluate;
    assert_eq!(evaluate(&Position::startpos()), 0);
    // Mirrored positions evaluate to the same value for the side to move.
    let w = pos("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3");
    let b = pos("rnbqkb1r/pppp1ppp/5n2/4p3/4P3/2N5/PPPP1PPP/R1BQKBNR b KQkq - 2 3");
    assert_eq!(evaluate(&w), evaluate(&b));
    // A queen up is clearly winning for the side to move.
    assert!(evaluate(&pos("4k3/8/8/8/8/8/8/3QK3 w - - 0 1")) > 800);
    assert!(evaluate(&pos("4k3/8/8/8/8/8/8/3QK3 b - - 0 1")) < -800);
}
