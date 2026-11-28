//! perft against the six standard Chess Programming Wiki positions.
//!
//! The default run checks every listed depth up to about 5 million nodes;
//! the deeper ones are `#[ignore]` tests:
//!
//!     cargo test --release -- --ignored

use std::time::Instant;

use cec_engine::perft::{divide, perft, perft_abortable};
use cec_engine::Position;

const POSITIONS: [(&str, &[u64]); 6] = [
    (
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        &[20, 400, 8902, 197_281, 4_865_609, 119_060_324],
    ),
    (
        "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
        &[48, 2039, 97_862, 4_085_603, 193_690_690],
    ),
    (
        "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
        &[14, 191, 2812, 43_238, 674_624, 11_030_083],
    ),
    (
        "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
        &[6, 264, 9467, 422_333, 15_833_292],
    ),
    (
        "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
        &[44, 1486, 62_379, 2_103_487, 89_941_194],
    ),
    (
        "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
        &[46, 2079, 89_890, 3_894_594, 164_075_551],
    ),
];

/// Entries above this node count are left to the `#[ignore]` tests.
const DEFAULT_NODE_CAP: u64 = 5_000_000;

fn run(index: usize, depth: usize) -> u64 {
    let (fen, _) = POSITIONS[index];
    let mut pos = Position::from_fen(fen).expect("valid test FEN");
    let before = pos.to_fen();
    let nodes = perft(&mut pos, depth as u32);
    assert_eq!(pos.to_fen(), before, "perft must restore the position");
    nodes
}

fn check(index: usize, depth: usize) {
    let expected = POSITIONS[index].1[depth - 1];
    assert_eq!(
        run(index, depth),
        expected,
        "position {} depth {}",
        index + 1,
        depth
    );
}

#[test]
fn perft_default_depths() {
    let mut checked = 0;
    for (index, (_, counts)) in POSITIONS.iter().enumerate() {
        for (i, &expected) in counts.iter().enumerate() {
            if expected <= DEFAULT_NODE_CAP {
                check(index, i + 1);
                checked += 1;
            }
        }
    }
    // 5 + 4 + 5 + 4 + 4 + 4 entries are at or below the cap.
    assert_eq!(checked, 26);
}

#[test]
fn perft_depth_zero_is_one() {
    for index in 0..POSITIONS.len() {
        assert_eq!(run(index, 0), 1);
    }
}

#[test]
fn divide_sums_to_perft_and_is_sorted() {
    for (fen, counts) in POSITIONS.iter() {
        let mut pos = Position::from_fen(fen).unwrap();
        let rows = divide(&mut pos, 3, &|_| false).expect("not aborted");
        assert_eq!(rows.len() as u64, counts[0]);
        assert_eq!(rows.iter().map(|r| r.1).sum::<u64>(), counts[2]);
        let names: Vec<String> = rows.iter().map(|r| r.0.to_uci()).collect();
        let mut sorted = names.clone();
        sorted.sort();
        assert_eq!(names, sorted);
    }
}

#[test]
fn abortable_perft() {
    let mut pos = Position::startpos();
    let mut counted = 0;
    assert_eq!(perft_abortable(&mut pos, 4, &mut counted, &|_| false), Some(197_281));
    assert_eq!(counted, 197_281);
    assert_eq!(perft_abortable(&mut pos, 4, &mut 0, &|_| true), None);
    // The position is restored even after an abort.
    assert_eq!(pos.to_fen(), cec_engine::START_FEN);
    assert!(divide(&mut pos, 5, &|_| true).is_none());
    assert_eq!(pos.to_fen(), cec_engine::START_FEN);
}

#[test]
fn abortable_perft_reports_its_progress() {
    // The callback sees the leaf nodes counted so far, never decreasing and
    // never more than the total, and the sequence is the same on every run:
    // a bound on that number therefore cuts a perft deterministically.
    let trace = |limit: u64| -> (Option<u64>, Vec<u64>) {
        let seen = std::cell::RefCell::new(Vec::new());
        let mut pos = Position::startpos();
        let total = divide(&mut pos, 5, &|counted| {
            seen.borrow_mut().push(counted);
            counted >= limit
        })
        .map(|rows| rows.iter().map(|r| r.1).sum());
        assert_eq!(pos.to_fen(), cec_engine::START_FEN);
        (total, seen.into_inner())
    };
    let (total, seen) = trace(u64::MAX);
    assert_eq!(total, Some(4_865_609));
    assert!(seen.windows(2).all(|w| w[0] <= w[1]));
    assert!(seen.iter().all(|&c| c <= 4_865_609));
    assert!(seen.len() > 400, "polled {} times", seen.len());

    let (total, cut) = trace(1_000_000);
    assert_eq!(total, None);
    // Aborted at the first poll at or above the limit, and reproducibly so.
    let last = *cut.last().unwrap();
    assert!(last >= 1_000_000 && cut[..cut.len() - 1].iter().all(|&c| c < 1_000_000));
    assert_eq!(cut, seen[..cut.len()]);
    assert_eq!(trace(1_000_000).1, cut);
    // A limit the perft never reaches does not abort it.
    assert_eq!(trace(4_865_609 + 1).0, Some(4_865_609));
}

#[test]
#[ignore = "deep perft (119M nodes); run with --ignored"]
fn perft_deep_position_1_depth_6() {
    let start = Instant::now();
    check(0, 6);
    let secs = start.elapsed().as_secs_f64();
    // Milestone 1 requirement: under 5 seconds single-threaded in release mode.
    if !cfg!(debug_assertions) {
        assert!(secs < 5.0, "startpos perft 6 took {secs:.2}s (limit 5s)");
    }
}

#[test]
#[ignore = "deep perft (194M nodes); run with --ignored"]
fn perft_deep_position_2_depth_5() {
    check(1, 5);
}

#[test]
#[ignore = "deep perft (11M nodes); run with --ignored"]
fn perft_deep_position_3_depth_6() {
    check(2, 6);
}

#[test]
#[ignore = "deep perft (16M nodes); run with --ignored"]
fn perft_deep_position_4_depth_5() {
    check(3, 5);
}

#[test]
#[ignore = "deep perft (90M nodes); run with --ignored"]
fn perft_deep_position_5_depth_5() {
    check(4, 5);
}

#[test]
#[ignore = "deep perft (164M nodes); run with --ignored"]
fn perft_deep_position_6_depth_5() {
    check(5, 5);
}
