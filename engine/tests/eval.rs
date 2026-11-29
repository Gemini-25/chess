//! Randomized tests of the full evaluation: colour-flip symmetry over a few
//! thousand positions from random games, determinism, robustness against
//! extreme positions and parameters (the crate is built with overflow
//! checks, so any overflow would panic), and the evaluation speed.

#[path = "support/mirror.rs"]
mod mirror;

use std::time::Instant;

use cec_engine::eval::{
    eval_trace, evaluate, see, style_affinity, EvalParams, Group, GroupWeights, Personality, Rule,
    ALL_RULES, EVAL_LIMIT,
};
use cec_engine::position::{Position, Status};
use cec_engine::rng::SplitMix64;

use mirror::mirror_fen;

/// Positions from random games. In half of the games captures are
/// preferred, so that the games reach endgames with few pieces (where the
/// endgame rules fire) instead of dying in the middlegame.
fn random_positions(games: usize, seed: u64) -> Vec<String> {
    let mut rng = SplitMix64::new(seed);
    let mut fens = Vec::new();
    for game in 0..games {
        let greedy = game % 2 == 1;
        let mut pos = Position::startpos();
        for _ply in 0..220 {
            if pos.status() != Status::Ongoing {
                break;
            }
            let moves = pos.legal_moves();
            let captures: Vec<_> = moves.iter().copied().filter(|m| m.is_capture()).collect();
            let m = if greedy && !captures.is_empty() && rng.below(4) != 0 {
                captures[rng.below(captures.len() as u64) as usize]
            } else {
                moves.as_slice()[rng.below(moves.len() as u64) as usize]
            };
            pos.make_move(m);
            fens.push(pos.to_fen());
        }
    }
    fens
}

fn random_personality(rng: &mut SplitMix64) -> Personality {
    let mut axis = || rng.below(401) as i32 - 200;
    Personality {
        aggression: axis(),
        materialism: axis(),
        structure: axis(),
        trade: axis(),
        contempt: axis(),
        budget_habit: axis(),
    }
}

fn random_params(rng: &mut SplitMix64) -> EvalParams {
    let positional = 1 + rng.below(20) as u8;
    let endgame = 1 + rng.below(20) as u8;
    let personality = random_personality(rng);
    let mut weights = GroupWeights::NEUTRAL;
    for g in Group::ALL {
        weights.set(g, 400 + rng.below(1401) as i32);
    }
    EvalParams::new(positional, endgame, &personality, &weights)
}

fn parameter_sets(seed: u64) -> Vec<EvalParams> {
    let mut rng = SplitMix64::new(seed);
    let mut sets = vec![EvalParams::standard(), EvalParams::full()];
    for _ in 0..8 {
        sets.push(random_params(&mut rng));
    }
    sets
}

#[test]
fn colour_flip_symmetry_over_random_games() {
    let fens = random_positions(60, 20261129);
    assert!(fens.len() >= 4000, "only {} positions", fens.len());
    let sets = parameter_sets(7);
    let mut fired = 0u32;
    let mut nonzero = 0usize;
    for fen in &fens {
        let pos = Position::from_fen(fen).unwrap();
        let flipped = Position::from_fen(&mirror_fen(fen)).unwrap();
        for (i, params) in sets.iter().enumerate() {
            let a = evaluate(&pos, params);
            let b = evaluate(&flipped, params);
            assert_eq!(a, b, "parameter set {i}: {fen} evaluates to {a}, its mirror to {b}");
            assert!(a.abs() <= EVAL_LIMIT);
            if a != 0 {
                nonzero += 1;
            }
        }
        fired |= eval_trace(&pos, &sets[1]).endgame.fired;
    }
    assert!(nonzero > fens.len(), "the evaluation is suspiciously often zero");
    // The random games must have exercised a good part of the endgame rules.
    assert!(fired.count_ones() >= 8, "only rules {fired:#b} fired");
    println!(
        "symmetry: {} positions x {} parameter sets, endgame rules seen: {:#022b}",
        fens.len(),
        sets.len(),
        fired
    );
}

#[test]
fn every_single_rule_is_colour_symmetric_on_random_endgames() {
    // Capture-heavy random games, each rule on its own.
    let fens = random_positions(30, 99);
    let late: Vec<&String> = fens
        .iter()
        .filter(|f| f.split(' ').next().map_or(0, |b| b.chars().filter(|c| c.is_alphabetic()).count()) <= 10)
        .collect();
    assert!(late.len() >= 300, "only {} endgame positions", late.len());
    for rule in Rule::ALL {
        let params = EvalParams::full().with_endgame_rules(rule.bit());
        for fen in &late {
            let a = evaluate(&Position::from_fen(fen).unwrap(), &params);
            let b = evaluate(&Position::from_fen(&mirror_fen(fen)).unwrap(), &params);
            assert_eq!(a, b, "{rule:?}: {fen}");
        }
    }
}

#[test]
fn evaluation_is_deterministic_and_stateless() {
    let fens = random_positions(12, 4242);
    let sets = parameter_sets(11);
    // First pass.
    let first: Vec<Vec<i32>> = fens
        .iter()
        .map(|fen| {
            let pos = Position::from_fen(fen).unwrap();
            sets.iter().map(|p| evaluate(&pos, p)).collect()
        })
        .collect();
    // Second pass in reverse order, with freshly built parameters: nothing
    // may depend on what was evaluated before.
    let again = parameter_sets(11);
    for (fen, want) in fens.iter().zip(first.iter()).rev() {
        let pos = Position::from_fen(fen).unwrap();
        for (i, p) in again.iter().enumerate().rev() {
            assert_eq!(evaluate(&pos, p), want[i], "{fen}");
            assert_eq!(evaluate(&pos, &p.clone()), want[i]);
            assert_eq!(eval_trace(&pos, p).side_to_move, want[i]);
        }
    }
}

#[test]
fn evaluation_does_not_depend_on_the_move_history() {
    // The same position reached by moves and set up from its FEN.
    let mut rng = SplitMix64::new(5);
    let sets = parameter_sets(3);
    for _game in 0..10 {
        let mut pos = Position::startpos();
        for _ply in 0..120 {
            if pos.status() != Status::Ongoing {
                break;
            }
            let moves = pos.legal_moves();
            pos.make_move(moves.as_slice()[rng.below(moves.len() as u64) as usize]);
            let fresh = Position::from_fen(&pos.to_fen()).unwrap();
            for p in &sets {
                assert_eq!(evaluate(&pos, p), evaluate(&fresh, p), "{}", pos.to_fen());
            }
        }
    }
}

#[test]
fn extreme_positions_and_parameters_do_not_overflow() {
    // Overflow checks are on in every profile of this crate, so reaching the
    // end of this test means that nothing overflowed.
    let extreme_fens = [
        // Eight queens against a bare king (the king is in check and to move).
        "k7/8/8/8/8/8/Q7/QQQQQQQK b - - 0 1",
        "K7/8/8/8/8/8/q7/qqqqqqqk w - - 0 1",
        // Ten rooks, ten knights, ten bishops.
        "RRRRRRRR/RR6/8/8/8/8/8/K6k b - - 0 1",
        "NNNNNNNN/NN6/8/8/8/8/8/K6k b - - 0 1",
        "BBBBBBBB/BB6/8/8/8/8/8/K6k b - - 0 1",
        // Pawns in every stage of advance.
        "4k3/PPP3PP/8/8/8/8/ppp3pp/4K3 w - - 0 1",
        "4k3/8/PPPPPPPP/8/8/pppppppp/8/4K3 b - - 0 1",
        "4k3/pppppppp/8/8/8/8/PPPPPPPP/4K3 w - - 99 200",
        "4k3/8/8/pPpPpPpP/PpPpPpPp/8/8/4K3 w - - 0 1",
        // Bare kings, with and without a hundred quiet half-moves.
        "k7/8/8/8/8/8/8/7K w - - 100 300",
        "K7/8/8/8/8/8/8/7k b - - 0 1",
        "7k/8/8/8/8/8/8/KQ6 w - - 0 1",
        // Everything attacks the king.
        "6k1/5ppp/8/8/8/8/QQQ2PPP/RRR3K1 w - - 0 1",
        "r1b1k1nr/pppp1ppp/8/2b1p3/2B1P3/8/PPPP1qPP/RNBQK1NR w KQkq - 0 1",
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    ];
    let mut rng = SplitMix64::new(77);
    let mut sets = Vec::new();
    for positional in [1u8, 7, 10, 14, 20] {
        for endgame in [1u8, 10, 20] {
            for axis in [-200, 0, 200] {
                let personality = Personality {
                    aggression: axis,
                    materialism: -axis,
                    structure: axis,
                    ..Personality::NEUTRAL
                };
                let mut weights = GroupWeights::NEUTRAL;
                for g in Group::ALL {
                    weights.set(g, if axis == 0 { 1000 } else { 4000 });
                }
                sets.push(EvalParams::new(positional, endgame, &personality, &weights));
            }
        }
    }
    for _ in 0..10 {
        sets.push(random_params(&mut rng));
    }
    let mut fens: Vec<String> = extreme_fens.iter().map(|s| s.to_string()).collect();
    fens.extend(random_positions(6, 31));
    for fen in &fens {
        let pos = Position::from_fen(fen).unwrap_or_else(|e| panic!("{fen}: {e}"));
        for params in &sets {
            let v = evaluate(&pos, params);
            assert!(v.abs() <= EVAL_LIMIT, "{fen}: {v}");
            let t = eval_trace(&pos, params);
            assert_eq!(t.side_to_move, v);
        }
        // Every rule on its own and all together.
        for mask in Rule::ALL.iter().map(|r| r.bit()).chain([ALL_RULES]) {
            let v = evaluate(&pos, &EvalParams::full().with_endgame_rules(mask));
            assert!(v.abs() <= EVAL_LIMIT);
        }
        // The move-level helpers must cope with the same positions.
        let personality = Personality { aggression: 200, materialism: -200, structure: 200, trade: -200, ..Personality::NEUTRAL };
        for &m in pos.legal_moves().iter() {
            let s = see(&pos, m);
            assert!(s.abs() <= 30_000);
            let a = style_affinity(&pos, m, &personality);
            assert!(a.abs() <= 5_000);
        }
    }
}

#[test]
fn style_affinity_is_deterministic_and_colour_symmetric() {
    let fens = random_positions(8, 2027);
    let mut rng = SplitMix64::new(13);
    let personalities: Vec<Personality> = (0..4).map(|_| random_personality(&mut rng)).collect();
    for fen in fens.iter().step_by(3) {
        let pos = Position::from_fen(fen).unwrap();
        let flipped = Position::from_fen(&mirror_fen(fen)).unwrap();
        for &m in pos.legal_moves().iter() {
            // The same move on the mirrored board: ranks flipped.
            let uci = m.to_uci();
            let b = uci.as_bytes();
            let flip_rank = |c: u8| (b'1' + (b'8' - c)) as char;
            let mut mirrored = String::new();
            mirrored.push(b[0] as char);
            mirrored.push(flip_rank(b[1]));
            mirrored.push(b[2] as char);
            mirrored.push(flip_rank(b[3]));
            if b.len() > 4 {
                mirrored.push(b[4] as char);
            }
            let mm = flipped.parse_uci_move(&mirrored).unwrap_or_else(|| panic!("{mirrored} in {}", flipped.to_fen()));
            assert_eq!(see(&pos, m), see(&flipped, mm), "{fen} {uci}");
            for p in &personalities {
                let a = style_affinity(&pos, m, p);
                assert_eq!(a, style_affinity(&pos, m, p));
                assert_eq!(a, style_affinity(&flipped, mm, p), "{fen} {uci}");
            }
        }
    }
}

/// Evaluations per second over a fixed set of positions.
fn measure(params: &EvalParams, positions: &[Position]) -> (f64, i64) {
    let mut checksum = 0i64;
    let mut evaluations = 0u64;
    let start = Instant::now();
    loop {
        for pos in positions {
            checksum += evaluate(pos, params) as i64;
        }
        evaluations += positions.len() as u64;
        if start.elapsed().as_millis() >= 400 {
            break;
        }
    }
    (evaluations as f64 / start.elapsed().as_secs_f64(), checksum)
}

#[test]
fn evaluation_speed() {
    let fens = random_positions(40, 123);
    let positions: Vec<Position> =
        fens.iter().step_by(2).map(|f| Position::from_fen(f).unwrap()).collect();
    let level1 = EvalParams::new(1, 1, &Personality::NEUTRAL, &GroupWeights::NEUTRAL);
    let mut report = Vec::new();
    for (name, params) in [
        ("level 1 (material + piece-square)", level1),
        ("standard (10/10)", EvalParams::standard()),
        ("full (20/20)", EvalParams::full()),
    ] {
        // Best of three runs, to be robust against a busy machine.
        let mut best = 0f64;
        for _ in 0..3 {
            let (rate, _) = measure(&params, &positions);
            best = best.max(rate);
        }
        report.push((name, best));
    }
    for (name, rate) in &report {
        println!("evaluation speed, {name}: {:.0} evaluations per second", rate);
    }
    // A generous floor: an optimized build is far above it. Unoptimized
    // test builds are slower and are not held to it.
    if !cfg!(debug_assertions) {
        for (name, rate) in &report {
            assert!(*rate > 150_000.0, "{name}: only {rate:.0} evaluations per second");
        }
    }
}
