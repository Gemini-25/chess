//! The mating rules of the endgame knowledge must actually deliver mate.
//!
//! A small search (`support/minisearch.rs`) plays the stronger side with a
//! fixed number of nodes per move against a defender that always searches
//! with the full evaluation and the same budget. A position counts as
//! converted when the attacker mates before the fifty-move rule (or a
//! repetition) ends the game.
//!
//! For queen and rook the "reliable budget" is determined: the smallest
//! budget of a doubling ladder from which every test position is converted
//! at that budget and at every larger one. With the rule switched on this
//! budget must be small; with the rule switched off (everything else
//! identical) it must be at least four times as large, or not exist.
//! Bishop and knight is judged by a count over random positions (see the
//! test).
//!
//! `cargo test --release --test eval_mating -- --ignored --nocapture`
//! prints every single result and a survey of random bishop-and-knight
//! positions (it takes a few minutes).

#[path = "support/minisearch.rs"]
mod minisearch;

use cec_engine::eval::{EvalParams, Rule};
use cec_engine::position::{Position, Status};
use cec_engine::rng::SplitMix64;

use minisearch::{MiniSearch, MATE_BOUND};

/// Node budgets per move that are tried, smallest first.
const LADDER: [u64; 7] = [100, 200, 400, 800, 1_600, 3_200, 6_400];

/// Plays `fen` with `attacker` (the side to move in `fen`) against a
/// defender with the full evaluation. Returns the number of plies until
/// mate and the nodes the attacker used, or `None` if the attacker did not
/// mate before the game was drawn.
fn convert(attacker: &EvalParams, fen: &str, nodes: u64) -> Option<(u32, u64)> {
    convert_against(attacker, &EvalParams::full(), fen, nodes)
}

/// The same with an explicit evaluation for the defender.
fn convert_against(
    attacker: &EvalParams,
    defender: &EvalParams,
    fen: &str,
    nodes: u64,
) -> Option<(u32, u64)> {
    let mut pos = Position::from_fen(fen).unwrap();
    let strong = pos.side_to_move();
    let mut a = MiniSearch::new(attacker.clone(), 16);
    let mut d = MiniSearch::new(defender.clone(), 16);
    let mut used = 0u64;
    let mut plies = 0u32;
    loop {
        match pos.status() {
            Status::Ongoing => {}
            Status::Checkmate => {
                return if pos.side_to_move() != strong { Some((plies, used)) } else { None };
            }
            _ => return None,
        }
        let attacking = pos.side_to_move() == strong;
        let engine = if attacking { &mut a } else { &mut d };
        let found = engine.search(&mut pos, nodes, 64);
        if attacking {
            used += found.nodes;
        }
        let m = found.best?;
        pos.make_move(m);
        plies += 1;
        if plies > 220 {
            return None;
        }
    }
}

/// One line of the ladder: budget, positions converted, attacker nodes
/// spent on the converted positions, longest mate in plies.
struct Row {
    nodes: u64,
    converted: usize,
    spent: u64,
    longest: u32,
}

fn ladder(attacker: &EvalParams, fens: &[&str]) -> Vec<Row> {
    LADDER
        .iter()
        .map(|&nodes| {
            let mut row = Row { nodes, converted: 0, spent: 0, longest: 0 };
            for fen in fens {
                if let Some((plies, used)) = convert(attacker, fen, nodes) {
                    row.converted += 1;
                    row.spent += used;
                    row.longest = row.longest.max(plies);
                }
            }
            row
        })
        .collect()
}

/// The smallest budget from which every position is converted at that
/// budget and at every larger budget of the ladder.
fn reliable_from(rows: &[Row], positions: usize) -> Option<u64> {
    let mut reliable = None;
    for row in rows.iter().rev() {
        if row.converted == positions {
            reliable = Some(row.nodes);
        } else {
            break;
        }
    }
    reliable
}

fn without(rule: Rule) -> EvalParams {
    let full = EvalParams::full();
    let mask = full.endgame_rules() & !rule.bit();
    full.with_endgame_rules(mask)
}

fn print_rows(name: &str, label: &str, rows: &[Row], positions: usize) {
    for row in rows {
        println!(
            "{name}, rule {label}, {:>5} nodes per move: {}/{positions} mates, longest {} plies, {} attacker nodes",
            row.nodes, row.converted, row.longest, row.spent
        );
    }
}

/// With the rule: reliable from at most `max_budget` nodes per move.
/// Without the rule: reliable only from four times the budget that the
/// rule needs, or never within the ladder.
fn check(name: &str, rule: Rule, fens: &[&str], max_budget: u64) {
    let on = ladder(&EvalParams::full(), fens);
    let off = ladder(&without(rule), fens);
    print_rows(name, "on ", &on, fens.len());
    print_rows(name, "off", &off, fens.len());
    let with = reliable_from(&on, fens.len());
    let budget = with.unwrap_or_else(|| panic!("{name} is not converted reliably with the rule"));
    assert!(budget <= max_budget, "{name} needs {budget} nodes per move with the rule");
    match reliable_from(&off, fens.len()) {
        None => println!("{name}: reliable from {budget} nodes per move with the rule, never without"),
        Some(budget_off) => {
            println!("{name}: reliable from {budget} nodes per move with the rule, from {budget_off} without");
            assert!(
                budget_off >= 4 * budget,
                "{name}: reliable from {budget} nodes per move with the rule and already from {budget_off} without"
            );
        }
    }
}

const KQK: [&str; 6] = [
    "8/8/8/4k3/8/8/8/1Q2K3 w - - 0 1",
    "8/8/3k4/8/8/8/8/4K2Q w - - 0 1",
    "7K/8/8/3k4/8/8/8/Q7 w - - 0 1",
    "q3k3/8/8/8/3K4/8/8/8 b - - 0 1",
    "1Q6/8/8/8/4k3/8/8/7K w - - 0 1",
    "8/8/8/8/3k4/8/8/K6Q w - - 0 1",
];

const KRK: [&str; 6] = [
    "8/8/8/4k3/8/8/8/R3K3 w - - 0 1",
    "8/8/3k4/8/8/8/8/4K2R w - - 0 1",
    "7K/8/8/3k4/8/8/8/R7 w - - 0 1",
    "r3k3/8/8/8/3K4/8/8/8 b - - 0 1",
    "R7/8/8/8/4k3/8/8/7K w - - 0 1",
    "8/8/8/8/3k4/8/8/K6R w - - 0 1",
];

#[test]
fn queen_mate_needs_the_rule() {
    check("K+Q v K", Rule::MateBareKing, &KQK, 400);
}

#[test]
fn rook_mate_needs_the_rule() {
    check("K+R v K", Rule::MateBareKing, &KRK, 400);
}

/// Bishop and knight is the hard one: the defender has to be driven from
/// the wrong corner to the right one, which takes a manoeuvre of some
/// twenty moves that a shallow search only finds with the rule's guidance,
/// and not always. So this is a count over twenty random positions against
/// a defender of standard endgame knowledge (it avoids the edge, but does
/// not know which corner is safe): with the rule most positions must be
/// converted, and without the rule far fewer even with four times the nodes.
#[test]
fn bishop_and_knight_mate_needs_the_rule() {
    let fens = random_kbnk(20, 7);
    let defender = EvalParams::standard();
    let count = |attacker: &EvalParams, nodes: u64| {
        fens.iter().filter(|fen| convert_against(attacker, &defender, fen, nodes).is_some()).count()
    };
    let with = count(&EvalParams::full(), 3_200);
    let without_rule = count(&without(Rule::BishopKnightMate), 12_800);
    println!(
        "K+B+N v K, 20 random positions: {with} mates with the rule at 3200 nodes per move, \
         {without_rule} without the rule at 12800 nodes per move"
    );
    assert!(with >= 14, "only {with} of 20 positions converted with the rule");
    assert!(
        2 * without_rule <= with,
        "{without_rule} of 20 converted without the rule, {with} with it"
    );
}

#[test]
fn the_search_sees_the_mate_it_is_led_to() {
    // Sanity check of the test search itself: mate in two is found.
    let mut pos = Position::from_fen("k7/8/1K6/8/8/8/8/7R w - - 0 1").unwrap();
    let mut s = MiniSearch::new(EvalParams::full(), 14);
    let found = s.search(&mut pos, 5_000, 16);
    assert!(found.score > MATE_BOUND, "score {}", found.score);
    assert_eq!(found.best.map(|m| m.to_uci()), Some("h1h8".to_string()));
}

/// Random legal K+B+N v K positions with the attacker (White) to move.
fn random_kbnk(count: usize, seed: u64) -> Vec<String> {
    let mut rng = SplitMix64::new(seed);
    let mut out = Vec::new();
    while out.len() < count {
        let mut sq = [0u8; 4];
        for s in sq.iter_mut() {
            *s = rng.below(64) as u8;
        }
        if (0..4).any(|i| (0..i).any(|j| sq[i] == sq[j])) {
            continue;
        }
        let mut board = [' '; 64];
        for (s, c) in sq.iter().zip(['K', 'B', 'N', 'k']) {
            board[*s as usize] = c;
        }
        let mut fen = String::new();
        for rank in (0..8).rev() {
            let mut empty = 0;
            for file in 0..8 {
                let c = board[rank * 8 + file];
                if c == ' ' {
                    empty += 1;
                    continue;
                }
                if empty > 0 {
                    fen.push_str(&empty.to_string());
                    empty = 0;
                }
                fen.push(c);
            }
            if empty > 0 {
                fen.push_str(&empty.to_string());
            }
            if rank > 0 {
                fen.push('/');
            }
        }
        fen.push_str(" w - - 0 1");
        if let Ok(pos) = Position::from_fen(&fen) {
            if pos.status() == Status::Ongoing && !pos.in_check() {
                out.push(fen);
            }
        }
    }
    out
}

/// How often random K+B+N v K positions are converted (for the report).
/// `DEFENDER=standard` lets a defender without the corner knowledge play.
#[test]
#[ignore]
fn kbnk_survey() {
    let fens = random_kbnk(20, 7);
    let defender = if std::env::var("DEFENDER").as_deref() == Ok("standard") {
        EvalParams::standard()
    } else {
        EvalParams::full()
    };
    for (label, params) in [("on ", EvalParams::full()), ("off", without(Rule::BishopKnightMate))] {
        for nodes in [800u64, 3_200, 12_800] {
            let results: Vec<Option<(u32, u64)>> =
                fens.iter().map(|fen| convert_against(&params, &defender, fen, nodes)).collect();
            let won = results.iter().filter(|r| r.is_some()).count();
            let cells: Vec<String> = results
                .iter()
                .map(|r| r.map_or("-".to_string(), |(p, _)| p.to_string()))
                .collect();
            println!(
                "K+B+N v K from random positions, rule {label}, {nodes:>5} nodes per move: {won}/{} mates, plies: {}",
                fens.len(),
                cells.join(" ")
            );
        }
    }
}

/// Plays one conversion and prints every move with score and depth.
/// `FEN=... NODES=... OFF=1 cargo test --release --test eval_mating debug_game -- --ignored --nocapture`
#[test]
#[ignore]
fn debug_game() {
    let fen = std::env::var("FEN").unwrap_or_else(|_| KRK[2].to_string());
    let nodes: u64 = std::env::var("NODES").ok().and_then(|s| s.parse().ok()).unwrap_or(1_600);
    let attacker = if std::env::var("OFF").is_ok() {
        without(Rule::MateBareKing)
    } else {
        EvalParams::full()
    };
    let mut pos = Position::from_fen(&fen).unwrap();
    let strong = pos.side_to_move();
    let mut a = MiniSearch::new(attacker, 16);
    let mut d = MiniSearch::new(EvalParams::full(), 16);
    let mut line = String::new();
    for ply in 0..220 {
        if pos.status() != Status::Ongoing {
            println!("status {:?} after {ply} plies", pos.status());
            break;
        }
        let attacking = pos.side_to_move() == strong;
        let engine = if attacking { &mut a } else { &mut d };
        let found = engine.search(&mut pos, nodes, 64);
        let Some(m) = found.best else { break };
        line.push_str(&format!("{}({}/d{}) ", m.to_uci(), found.score, found.depth));
        pos.make_move(m);
    }
    println!("{line}");
    println!("{}", pos.to_fen());
}
