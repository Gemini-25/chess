//! Development tool: plays a match between two profiles through the family
//! interface, in process (no UCI, no referee, no database), and prints the
//! score and the Elo difference. It exists for quick strength checks while
//! working on a family; league measurements are made with the match runner.
//!
//! ```text
//! cargo run --release --example abmatch -- \
//!     --a '{"family":"alphabeta","abilities":{"vision":20}}' \
//!     --b '{"family":"alphabeta","abilities":{"vision":1}}' \
//!     --games 200 --nodes 20000 --openings ../data/openings-provisional.json
//! ```
//!
//! * `--a`, `--b`: profile as inline JSON or as a path to a JSON file;
//! * `--nodes N`: every move is `go nodes N` (`--nodes-a`, `--nodes-b`: a
//!   different budget for one side);
//! * `--clock B`: node clock instead: base budget `30 x B`, increment
//!   `B / 2` per move (`--mult-a`, `--mult-b`: permille on both, default
//!   1000). `BaseBudget` is `B` (or `--base-budget`);
//! * `--openings FILE`: JSON with `{"openings": [{"fen": ...}, ...]}`; every
//!   opening is played twice with colours swapped (`--skip K`: start with
//!   opening number K, to split a long match into several runs);
//! * `--no-swap`: every opening is played once, A moving first (for
//!   endgame conversion checks); `--print-games` prints every result;
//! * a game ends by the rules, by adjudication (both players see at least
//!   `--resign` centipawns for the same side on 6 plies in a row; or, after
//!   ply 120, both within 10 centipawns of zero on 16 plies in a row) or as
//!   a draw at `--max-plies`.
//!
//! * `--pack-mask L=MASK` (only when built with `--features tuning`):
//!   replaces the feature set of family-pack level L (0..3) by the bit mask
//!   MASK (see `PackFeatures`), so that two feature sets can meet in one
//!   binary, for example `--pack-mask 1=0x3f --pack-mask 2=0x7f` with
//!   `pack_level` 1 and 2 in the two profiles.
//!
//! * `--no-style-choice` (tuning builds only): nobody deviates from its
//!   best move, which isolates the evaluation side of a personality.
//!
//! * `--tune NAME=VALUE` (tuning builds only, repeatable): changes a knob
//!   of `cec_engine::tuning` for both players (a knob of one family does
//!   not touch the others), for example `--tune mcts.mix=300` or
//!   `--tune planner.period[0]=6`; `--tune help` lists the knobs.
//!   `--mcts KEY=VALUE` is short for `--tune mcts.KEY=VALUE`
//!   (`count=rewalk|leafonly`, `reuse=0|1`, `expand=0|1`, `mix=<permille>`,
//!   `cpuct=<n>`, `fpu=<n>`, ...).
//!
//! Everything is deterministic for a given command line; `--threads` only
//! changes how fast the same games are played.

use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use cec_engine::family::{self, EngineOptions, Family, Score, SearchRequest, SilentMonitor};
use cec_engine::json;
use cec_engine::limits::{plan_go_with, GoParams, Limits};
use cec_engine::position::{Position, Status};
use cec_engine::profile::Profile;
use cec_engine::types::Color;

struct Args {
    a: String,
    b: String,
    games: usize,
    nodes: u64,
    nodes_a: Option<u64>,
    nodes_b: Option<u64>,
    skip: usize,
    clock: Option<u64>,
    mult_a: u64,
    mult_b: u64,
    base_budget: Option<u64>,
    openings: String,
    seed: u64,
    threads: usize,
    max_plies: usize,
    resign: i32,
    hash: u32,
    no_swap: bool,
    print_games: bool,
}

fn parse_args() -> Result<Args, String> {
    let mut args = Args {
        a: r#"{"family":"alphabeta"}"#.to_string(),
        b: r#"{"family":"baseline"}"#.to_string(),
        games: 100,
        nodes: 20_000,
        nodes_a: None,
        nodes_b: None,
        skip: 0,
        clock: None,
        mult_a: 1000,
        mult_b: 1000,
        base_budget: None,
        openings: "../data/openings-provisional.json".to_string(),
        seed: 1,
        threads: 1,
        max_plies: 400,
        resign: 700,
        hash: 16,
        no_swap: false,
        print_games: false,
    };
    let mut it = std::env::args().skip(1);
    while let Some(flag) = it.next() {
        let mut value = || it.next().ok_or_else(|| format!("{flag} needs a value"));
        match flag.as_str() {
            "--a" => args.a = value()?,
            "--b" => args.b = value()?,
            "--games" => args.games = value()?.parse().map_err(|_| "bad --games")?,
            "--nodes" => args.nodes = value()?.parse().map_err(|_| "bad --nodes")?,
            "--nodes-a" => args.nodes_a = Some(value()?.parse().map_err(|_| "bad --nodes-a")?),
            "--nodes-b" => args.nodes_b = Some(value()?.parse().map_err(|_| "bad --nodes-b")?),
            "--skip" => args.skip = value()?.parse().map_err(|_| "bad --skip")?,
            "--clock" => args.clock = Some(value()?.parse().map_err(|_| "bad --clock")?),
            "--mult-a" => args.mult_a = value()?.parse().map_err(|_| "bad --mult-a")?,
            "--mult-b" => args.mult_b = value()?.parse().map_err(|_| "bad --mult-b")?,
            "--base-budget" => {
                args.base_budget = Some(value()?.parse().map_err(|_| "bad --base-budget")?)
            }
            "--openings" => args.openings = value()?,
            "--seed" => args.seed = value()?.parse().map_err(|_| "bad --seed")?,
            "--threads" => args.threads = value()?.parse().map_err(|_| "bad --threads")?,
            "--max-plies" => args.max_plies = value()?.parse().map_err(|_| "bad --max-plies")?,
            "--resign" => args.resign = value()?.parse().map_err(|_| "bad --resign")?,
            "--hash" => args.hash = value()?.parse().map_err(|_| "bad --hash")?,
            "--pack-mask" => set_pack_mask(&value()?)?,
            "--no-style-choice" => set_choice_off()?,
            "--mcts" => set_knob(&format!("mcts.{}", value()?))?,
            "--tune" => set_knob(&value()?)?,
            "--no-swap" => args.no_swap = true,
            "--print-games" => args.print_games = true,
            other => return Err(format!("unknown argument {other}")),
        }
    }
    if !args.no_swap {
        args.games = args.games.max(2) & !1;
    }
    args.threads = args.threads.clamp(1, 2);
    Ok(args)
}

/// `L=MASK`: replaces the feature mask of pack level L (tuning builds only).
#[cfg(feature = "tuning")]
fn set_pack_mask(spec: &str) -> Result<(), String> {
    let (level, mask) = spec.split_once('=').ok_or("--pack-mask wants L=MASK")?;
    let level: u8 = level.parse().map_err(|_| "bad level in --pack-mask")?;
    let mask = match mask.strip_prefix("0x") {
        Some(hex) => u32::from_str_radix(hex, 16),
        None => mask.parse(),
    }
    .map_err(|_| "bad mask in --pack-mask")?;
    cec_engine::family::alphabeta::params::tuning::set_mask(level, mask);
    Ok(())
}

#[cfg(not(feature = "tuning"))]
fn set_pack_mask(_spec: &str) -> Result<(), String> {
    Err("--pack-mask needs a build with --features tuning".to_string())
}

/// Tuning builds only: nobody deviates from its best move (the candidate
/// pass still runs), which isolates the evaluation side of a personality.
#[cfg(feature = "tuning")]
fn set_choice_off() -> Result<(), String> {
    cec_engine::family::alphabeta::params::tuning::set_choice_off(true);
    Ok(())
}

#[cfg(not(feature = "tuning"))]
fn set_choice_off() -> Result<(), String> {
    Err("--no-style-choice needs a build with --features tuning".to_string())
}

/// Tuning builds only: one knob of `cec_engine::tuning` (`help`: print
/// the list and stop).
#[cfg(feature = "tuning")]
fn set_knob(spec: &str) -> Result<(), String> {
    if spec == "help" {
        for line in cec_engine::tuning::help_lines() {
            println!("{line}");
        }
        std::process::exit(0);
    }
    cec_engine::tuning::set(spec)
}

#[cfg(not(feature = "tuning"))]
fn set_knob(_spec: &str) -> Result<(), String> {
    Err("--tune and --mcts need a build with --features tuning".to_string())
}

fn load_openings(path: &str) -> Result<Vec<String>, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("cannot read {path}: {e}"))?;
    let doc = json::parse(&text).map_err(|e| format!("{path}: {e}"))?;
    let list = doc
        .get("openings")
        .and_then(|v| v.as_array())
        .ok_or_else(|| format!("{path}: no \"openings\" array"))?;
    let mut out = Vec::new();
    for item in list {
        if let Some(fen) = item.get("fen").and_then(|v| v.as_str()) {
            if Position::from_fen(fen).is_ok() {
                out.push(fen.to_string());
            }
        }
    }
    if out.is_empty() {
        return Err(format!("{path}: no usable opening"));
    }
    Ok(out)
}

struct Player {
    profile: Profile,
    family: Box<dyn Family>,
    /// Fixed budget per move (without the node clock).
    nodes: u64,
    /// Node clock: remaining budget and increment.
    remaining: i64,
    increment: i64,
    nodes_used: u64,
    moves: u64,
}

impl Player {
    fn new(profile: &Profile, nodes: u64) -> Result<Player, String> {
        let family = family::create(&profile.family)
            .ok_or_else(|| format!("unknown family {}", profile.family))?;
        Ok(Player {
            profile: profile.clone(),
            family,
            nodes,
            remaining: 0,
            increment: 0,
            nodes_used: 0,
            moves: 0,
        })
    }
}

/// Result of one game from White's point of view: 2 win, 1 draw, 0 loss.
fn play_game(
    white: &mut Player,
    black: &mut Player,
    fen: &str,
    options: &EngineOptions,
    args: &Args,
    budgets: Option<[(i64, i64); 2]>,
) -> (u8, usize) {
    let mut pos = match Position::from_fen(fen) {
        Ok(p) => p,
        Err(_) => return (1, 0),
    };
    white.family.new_game();
    black.family.new_game();
    if let Some(b) = budgets {
        (white.remaining, white.increment) = b[0];
        (black.remaining, black.increment) = b[1];
    }
    // White-view scores of the last moves of each side.
    let mut decisive_run = 0usize;
    let mut quiet_run = 0usize;
    let mut last_white_view = [0i32; 2];
    let mut plies = 0usize;
    loop {
        match pos.status() {
            Status::Ongoing => {}
            Status::Checkmate => {
                return (if pos.side_to_move() == Color::White { 0 } else { 2 }, plies);
            }
            _ => return (1, plies),
        }
        if plies >= args.max_plies {
            return (1, plies);
        }
        let side = pos.side_to_move();
        let player = if side == Color::White { &mut *white } else { &mut *black };
        let limits = match budgets {
            None => Limits::nodes(player.nodes),
            Some(_) => {
                let go = GoParams {
                    wtime: Some(player.remaining),
                    btime: Some(player.remaining),
                    winc: Some(player.increment),
                    binc: Some(player.increment),
                    ..GoParams::default()
                };
                let family = &player.family;
                let profile = &player.profile;
                let allowance = |r: i64, i: i64| family.node_allowance(profile, r, i);
                plan_go_with(&go, side, true, &allowance).limits
            }
        };
        let request =
            SearchRequest { position: &pos, limits: &limits, profile: &player.profile, options };
        let result = player.family.search(&request, &mut SilentMonitor);
        let Some(best) = result.best_move else {
            return (1, plies);
        };
        if budgets.is_some() {
            player.remaining = player.remaining - result.nodes as i64 + player.increment;
        }
        player.nodes_used += result.nodes;
        player.moves += 1;
        let own = match result.score {
            Score::Cp(v) => v,
            Score::Mate(n) if n > 0 => 30_000,
            Score::Mate(_) => -30_000,
        };
        let white_view = if side == Color::White { own } else { -own };
        last_white_view[side.index()] = white_view;
        pos.make_move(best);
        plies += 1;

        let (w, b) = (last_white_view[0], last_white_view[1]);
        if plies >= 2 && ((w >= args.resign && b >= args.resign) || (w <= -args.resign && b <= -args.resign)) {
            decisive_run += 1;
            if decisive_run >= 6 {
                return (if w > 0 { 2 } else { 0 }, plies);
            }
        } else {
            decisive_run = 0;
        }
        if plies >= 120 && w.abs() <= 10 && b.abs() <= 10 {
            quiet_run += 1;
            if quiet_run >= 16 {
                return (1, plies);
            }
        } else {
            quiet_run = 0;
        }
    }
}

fn main() {
    let args = match parse_args() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("abmatch: {e}");
            std::process::exit(2);
        }
    };
    let (pa, pb) = match (Profile::load(&args.a), Profile::load(&args.b)) {
        (Ok(a), Ok(b)) => (a, b),
        (Err(e), _) | (_, Err(e)) => {
            eprintln!("abmatch: {e}");
            std::process::exit(2);
        }
    };
    for note in pa.notes.iter().chain(pb.notes.iter()) {
        eprintln!("abmatch: profile note: {note}");
    }
    let openings = match load_openings(&args.openings) {
        Ok(o) => Arc::new(o),
        Err(e) => {
            eprintln!("abmatch: {e}");
            std::process::exit(2);
        }
    };
    let nodes_a = args.nodes_a.unwrap_or(args.nodes);
    let nodes_b = args.nodes_b.unwrap_or(args.nodes);
    if Player::new(&pa, nodes_a).is_err() || Player::new(&pb, nodes_b).is_err() {
        eprintln!("abmatch: unknown family");
        std::process::exit(2);
    }
    let base_budget = args.base_budget.or(args.clock).unwrap_or(family::DEFAULT_BASE_BUDGET);
    let args = Arc::new(args);
    let next = Arc::new(AtomicUsize::new(0));
    let results = Arc::new(Mutex::new(vec![0u8; args.games]));
    let plies_total = Arc::new(AtomicUsize::new(0));
    let stats = Arc::new([AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0)]);

    let mut handles = Vec::new();
    for _ in 0..args.threads {
        let (openings, next, results, plies_total, stats, args) = (
            openings.clone(),
            next.clone(),
            results.clone(),
            plies_total.clone(),
            stats.clone(),
            args.clone(),
        );
        let (pa, pb) = (pa.clone(), pb.clone());
        let builder = std::thread::Builder::new().stack_size(64 << 20);
        let handle = builder.spawn(move || {
            let (Ok(mut a), Ok(mut b)) = (Player::new(&pa, nodes_a), Player::new(&pb, nodes_b)) else {
                return;
            };
            loop {
                let g = next.fetch_add(1, Ordering::SeqCst);
                if g >= args.games {
                    break;
                }
                let fen = if args.no_swap {
                    &openings[(args.skip + g) % openings.len()]
                } else {
                    &openings[(args.skip + g / 2) % openings.len()]
                };
                let options = EngineOptions {
                    hash_mb: args.hash,
                    node_clock: args.clock.is_some(),
                    draw_score: 0,
                    seed: args.seed.wrapping_mul(1_000_003).wrapping_add(g as u64),
                    base_budget,
                };
                let a_is_white = if args.no_swap { fen.split(' ').nth(1) != Some("b") } else { g % 2 == 0 };
                let budget = |mult: u64| {
                    let b = args.clock.unwrap_or(0) as i64;
                    (30 * b * mult as i64 / 1000, b * mult as i64 / 2000)
                };
                let (score, plies) = if a_is_white {
                    let budgets = args.clock.map(|_| [budget(args.mult_a), budget(args.mult_b)]);
                    play_game(&mut a, &mut b, fen, &options, &args, budgets)
                } else {
                    let budgets = args.clock.map(|_| [budget(args.mult_b), budget(args.mult_a)]);
                    let (s, p) = play_game(&mut b, &mut a, fen, &options, &args, budgets);
                    (2 - s, p)
                };
                plies_total.fetch_add(plies, Ordering::SeqCst);
                if args.print_games {
                    println!("game {g}: {} for A after {plies} plies ({fen})", ["loss", "draw", "win"][score as usize]);
                }
                if let Ok(mut r) = results.lock() {
                    r[g] = score;
                }
            }
            stats[0].fetch_add(a.nodes_used, Ordering::SeqCst);
            stats[1].fetch_add(a.moves, Ordering::SeqCst);
            stats[2].fetch_add(b.nodes_used, Ordering::SeqCst);
            stats[3].fetch_add(b.moves, Ordering::SeqCst);
        });
        if let Ok(h) = handle {
            handles.push(h);
        }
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
    let per_move = |nodes: &AtomicU64, moves: &AtomicU64| {
        nodes.load(Ordering::SeqCst) as f64 / (moves.load(Ordering::SeqCst).max(1)) as f64
    };
    println!(
        "games={}  +{} ={} -{}  score={:.1}%  elo={:+.0} [{:+.0}, {:+.0}]  draws={:.0}%  avg plies={:.0}  nodes/move A={:.0} B={:.0}",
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
        per_move(&stats[0], &stats[1]),
        per_move(&stats[2], &stats[3]),
    );
}
