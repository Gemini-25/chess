//! Development tool: plays a match between two evaluation parameter sets
//! with the small test search (`tests/support/minisearch.rs`), a fixed
//! number of nodes per move and colour-swapped openings, and prints the
//! score and the Elo difference.
//!
//! This is not league play (no profiles, no referee, no budgets): it only
//! compares evaluations under an identical, deliberately plain search.
//!
//! ```text
//! cargo run --release --example evalmatch -- --a 20,20 --b 10,10 --games 200 --nodes 3000
//! ```
//!
//! A parameter set is `positional,endgame[,key=value ...]` with the keys
//! `aggr`, `mat`, `struct` (personality axes in hundredths), `w.<group>`
//! (group multiplier in permille), `k.<term>` (one switch of `Knowledge`,
//! overriding the level table) and `rules` (bit mask of endgame rules), for
//! example `10,10,aggr=200,w.mobility=1200` or `20,20,k.space=0`.
//!
//! Everything is deterministic for a given command line (`--threads` only
//! changes how fast the same games are played).

#[path = "../tests/support/minisearch.rs"]
mod minisearch;

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use cec_engine::eval::{EvalParams, Group, GroupWeights, Knowledge, Personality};
use cec_engine::position::{Position, Status};
use cec_engine::rng::SplitMix64;

use minisearch::{play_game, MiniSearch, Outcome};

fn parse_params(spec: &str) -> Result<EvalParams, String> {
    let mut parts = spec.split(',');
    let positional: u8 = parts
        .next()
        .and_then(|s| s.trim().parse().ok())
        .ok_or_else(|| format!("bad positional level in '{spec}'"))?;
    let endgame: u8 = parts
        .next()
        .and_then(|s| s.trim().parse().ok())
        .ok_or_else(|| format!("bad endgame level in '{spec}'"))?;
    let mut personality = Personality::NEUTRAL;
    let mut weights = GroupWeights::NEUTRAL;
    let mut know = Knowledge::for_level(positional);
    let mut rules: Option<u32> = None;
    for part in parts {
        let (key, value) = part.split_once('=').ok_or_else(|| format!("expected key=value, got '{part}'"))?;
        let value: i32 = value.trim().parse().map_err(|_| format!("bad number in '{part}'"))?;
        let level = value.clamp(0, 9) as u8;
        match key.trim() {
            "aggr" => personality.aggression = value,
            "mat" => personality.materialism = value,
            "struct" => personality.structure = value,
            "rules" => rules = Some(value as u32),
            "k.pst" => know.pst = level,
            "k.bishop_pair" => know.bishop_pair = value != 0,
            "k.tempo" => know.tempo = value != 0,
            "k.passed" => know.passed = level,
            "k.mobility" => know.mobility = level,
            "k.shelter" => know.shelter = level,
            "k.pawns" => know.pawns = level,
            "k.rooks" => know.rooks = level,
            "k.attack" => know.attack = level,
            "k.threats" => know.threats = level,
            "k.minors" => know.minors = level,
            "k.space" => know.space = value != 0,
            "k.imbalance" => know.imbalance = value != 0,
            other => match other.strip_prefix("w.").and_then(Group::from_name) {
                Some(g) => weights.set(g, value),
                None => return Err(format!("unknown key '{other}'")),
            },
        }
    }
    let mut params = EvalParams::new(positional, endgame, &personality, &weights).with_knowledge(know);
    if let Some(mask) = rules {
        params = params.with_endgame_rules(mask);
    }
    Ok(params)
}

/// Balanced openings: `plies` random legal moves from the start position,
/// kept when a short search with the full evaluation sees less than half a
/// pawn of advantage. Deterministic for a given seed.
fn make_openings(count: usize, plies: u32, seed: u64) -> Vec<Position> {
    let mut rng = SplitMix64::new(seed);
    let mut judge = MiniSearch::new(EvalParams::full(), 16);
    let mut out: Vec<Position> = Vec::with_capacity(count);
    let mut keys: Vec<u64> = Vec::with_capacity(count);
    while out.len() < count {
        let mut pos = Position::startpos();
        let mut ok = true;
        for _ in 0..plies {
            let moves = pos.legal_moves();
            if moves.is_empty() {
                ok = false;
                break;
            }
            let m = moves.as_slice()[rng.below(moves.len() as u64) as usize];
            pos.make_move(m);
        }
        if !ok || pos.status() != Status::Ongoing || pos.in_check() || keys.contains(&pos.key()) {
            continue;
        }
        judge.clear();
        let found = judge.search(&mut pos, 4000, 64);
        if found.score.abs() > 50 {
            continue;
        }
        // Start the game from a clean object (no history from the random
        // moves is needed for the rules).
        let Ok(clean) = Position::from_fen(&pos.to_fen()) else {
            continue;
        };
        keys.push(pos.key());
        out.push(clean);
    }
    out
}

struct Args {
    a: String,
    b: String,
    games: usize,
    nodes: u64,
    nodes_b: Option<u64>,
    seed: u64,
    threads: usize,
    max_plies: u32,
}

fn parse_args() -> Result<Args, String> {
    let mut args = Args {
        a: "20,20".to_string(),
        b: "10,10".to_string(),
        games: 100,
        nodes: 3000,
        nodes_b: None,
        seed: 2026,
        threads: 1,
        max_plies: 300,
    };
    let mut it = std::env::args().skip(1);
    while let Some(flag) = it.next() {
        let mut value = || it.next().ok_or_else(|| format!("{flag} needs a value"));
        match flag.as_str() {
            "--a" => args.a = value()?,
            "--b" => args.b = value()?,
            "--games" => args.games = value()?.parse().map_err(|_| "bad --games")?,
            "--nodes" => args.nodes = value()?.parse().map_err(|_| "bad --nodes")?,
            "--nodes-b" => args.nodes_b = Some(value()?.parse().map_err(|_| "bad --nodes-b")?),
            "--seed" => args.seed = value()?.parse().map_err(|_| "bad --seed")?,
            "--threads" => args.threads = value()?.parse().map_err(|_| "bad --threads")?,
            "--max-plies" => args.max_plies = value()?.parse().map_err(|_| "bad --max-plies")?,
            other => return Err(format!("unknown argument {other}")),
        }
    }
    args.games = args.games.max(2) & !1;
    args.threads = args.threads.clamp(1, 2);
    Ok(args)
}

fn main() {
    let args = match parse_args() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("evalmatch: {e}");
            std::process::exit(2);
        }
    };
    let (pa, pb) = match (parse_params(&args.a), parse_params(&args.b)) {
        (Ok(a), Ok(b)) => (a, b),
        (Err(e), _) | (_, Err(e)) => {
            eprintln!("evalmatch: {e}");
            std::process::exit(2);
        }
    };
    let nodes_a = args.nodes;
    let nodes_b = args.nodes_b.unwrap_or(args.nodes);
    let openings = Arc::new(make_openings(args.games / 2, 8, args.seed));
    let next = Arc::new(AtomicUsize::new(0));
    // Score of A per game (2 = win, 1 = draw, 0 = loss), indexed by game.
    let results = Arc::new(Mutex::new(vec![0u8; args.games]));
    let plies_total = Arc::new(AtomicUsize::new(0));

    let mut handles = Vec::new();
    for _ in 0..args.threads {
        let (openings, next, results, plies_total) =
            (openings.clone(), next.clone(), results.clone(), plies_total.clone());
        let (pa, pb) = (pa.clone(), pb.clone());
        let (games, max_plies) = (args.games, args.max_plies);
        handles.push(std::thread::spawn(move || {
            let mut ea = MiniSearch::new(pa, 18);
            let mut eb = MiniSearch::new(pb, 18);
            loop {
                let g = next.fetch_add(1, Ordering::SeqCst);
                if g >= games {
                    break;
                }
                let start = &openings[g / 2];
                let a_is_white = g % 2 == 0;
                let record = if a_is_white {
                    play_game(&mut ea, &mut eb, start, [nodes_a, nodes_b], max_plies, true)
                } else {
                    play_game(&mut eb, &mut ea, start, [nodes_b, nodes_a], max_plies, true)
                };
                let score = match (record.outcome, a_is_white) {
                    (Outcome::Draw, _) => 1,
                    (Outcome::WhiteWins, true) | (Outcome::BlackWins, false) => 2,
                    _ => 0,
                };
                plies_total.fetch_add(record.plies as usize, Ordering::SeqCst);
                if let Ok(mut r) = results.lock() {
                    r[g] = score;
                }
            }
        }));
    }
    for h in handles {
        let _ = h.join();
    }

    let results = match results.lock() {
        Ok(r) => r.clone(),
        Err(_) => Vec::new(),
    };
    let n = results.len() as f64;
    let wins = results.iter().filter(|&&r| r == 2).count();
    let draws = results.iter().filter(|&&r| r == 1).count();
    let losses = results.iter().filter(|&&r| r == 0).count();
    let mean = results.iter().map(|&r| r as f64 / 2.0).sum::<f64>() / n;
    // Standard error from colour-swapped pairs (pairs are independent).
    let pairs: Vec<f64> = results.chunks(2).map(|c| (c[0] as f64 + c[1] as f64) / 4.0).collect();
    let pn = pairs.len() as f64;
    let var = pairs.iter().map(|p| (p - mean) * (p - mean)).sum::<f64>() / (pn - 1.0).max(1.0);
    let se = (var / pn).sqrt();
    let elo = |p: f64| {
        let p = p.clamp(0.001, 0.999);
        -400.0 * (1.0 / p - 1.0).log10()
    };
    println!(
        "A={} ({} nodes)  B={} ({} nodes)  games={}  +{} ={} -{}  score={:.1}%  elo={:+.0} [{:+.0}, {:+.0}]  draws={:.0}%  avg plies={:.0}",
        args.a,
        nodes_a,
        args.b,
        nodes_b,
        results.len(),
        wins,
        draws,
        losses,
        100.0 * mean,
        elo(mean),
        elo(mean - 1.96 * se),
        elo(mean + 1.96 * se),
        100.0 * draws as f64 / n,
        plies_total.load(Ordering::SeqCst) as f64 / n,
    );
}
