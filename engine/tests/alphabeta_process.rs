//! Tests that drive the real `cec-engine` executable with the "alphabeta"
//! family over pipes: profiles as files and inline JSON, exact node caps,
//! reproducibility under load, referee purity across processes, the opening
//! book report, the family pack, profile fuzzing and the tactical suite.

use std::io::{Read, Write};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;

use cec_engine::rng::SplitMix64;

/// Feeds `script` to a fresh engine process and returns its output lines.
/// The process must end by itself with exit code 0.
fn run_script(script: &str) -> Vec<String> {
    let mut child = Command::new(env!("CARGO_BIN_EXE_cec-engine"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .expect("engine binary starts");
    let mut stdin = child.stdin.take().expect("stdin pipe");
    let mut stdout = child.stdout.take().expect("stdout pipe");
    let input = script.to_string();
    let writer = thread::spawn(move || {
        let _ = stdin.write_all(input.as_bytes());
        // Dropping stdin closes the pipe: end of input.
    });
    let mut text = String::new();
    stdout.read_to_string(&mut text).expect("engine output is UTF-8");
    writer.join().expect("writer thread");
    let status = child.wait().expect("engine exits");
    assert!(status.success(), "engine exit status {status:?}");
    text.lines().map(str::to_string).collect()
}

fn field<'a>(line: &'a str, key: &str) -> Option<&'a str> {
    let mut it = line.split_whitespace();
    while let Some(tok) = it.next() {
        if tok == key {
            return it.next();
        }
    }
    None
}

/// Removes the wall-clock dependent fields (`time`, `nps`) of info lines.
fn strip_volatile(lines: &[String]) -> Vec<String> {
    lines
        .iter()
        .map(|line| {
            let toks: Vec<&str> = line.split_whitespace().collect();
            let mut kept = Vec::new();
            let mut i = 0;
            while i < toks.len() {
                if toks[0] == "info" && (toks[i] == "time" || toks[i] == "nps") {
                    i += 2;
                    continue;
                }
                kept.push(toks[i]);
                i += 1;
            }
            kept.join(" ")
        })
        .collect()
}

/// One search of a transcript: the lines up to and including `bestmove`.
struct Search {
    lines: Vec<String>,
}

impl Search {
    fn best(&self) -> &str {
        self.lines.last().and_then(|l| l.strip_prefix("bestmove ")).expect("bestmove line")
    }

    fn info(&self) -> &str {
        let n = self.lines.len();
        assert!(n >= 2 && self.lines[n - 2].starts_with("info depth "), "{:?}", self.lines);
        &self.lines[n - 2]
    }

    fn nodes(&self) -> u64 {
        field(self.info(), "nodes").and_then(|v| v.parse().ok()).expect("nodes field")
    }

    fn has(&self, line: &str) -> bool {
        self.lines.iter().any(|l| l == line)
    }
}

/// Splits engine output into searches (everything else is dropped unless it
/// belongs to a search).
fn searches(lines: &[String]) -> Vec<Search> {
    let mut out = Vec::new();
    let mut current = Vec::new();
    for line in lines {
        assert!(!line.contains("internal error"), "{line}");
        current.push(line.clone());
        if line.starts_with("bestmove ") {
            out.push(Search { lines: std::mem::take(&mut current) });
        }
    }
    out
}

const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";
const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
const GAME: &str = "e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7 h2h3 h7h6 f1e1 f8e8 d2f1 c8e6 b3c2 d6d5";

const STANDARD: &str = r#"{"family": "alphabeta", "abilities": {"opening": 1}}"#;
const REFEREE: &str = r#"{"family": "alphabeta", "referee": true}"#;
const PERFECT: &str = r#"{"family": "alphabeta", "abilities": {"calc": 20, "vision": 20, "focus": 20, "mental": 20, "opening": 1, "endgame": 20, "positional": 20, "memory": 20}}"#;
/// Positions of the tactical suite the standard profile must solve.
const STANDARD_MUST_SOLVE: usize = 34;
/// Positions the perfect profile must solve with pack level 1, 2 and 3
/// (it solved 40, 38 and 38 when the pack was written).
const PACK_MUST_SOLVE: [usize; 3] = [38, 35, 35];

#[test]
fn profiles_as_file_and_inline_with_exact_node_caps() {
    let path = std::env::temp_dir().join(format!("cec-ab-process-{}.json", std::process::id()));
    std::fs::write(&path, STANDARD).unwrap();
    let limits = [0u64, 1, 2, 7, 64, 500, 1023, 1024, 1025, 5000, 25_000];
    let mut outputs = Vec::new();
    for spec in [path.display().to_string(), STANDARD.to_string()] {
        let mut script = format!("setoption name Profile value {spec}\n");
        for fen in [KIWIPETE, MIDDLEGAME] {
            script.push_str(&format!("position fen {fen}\n"));
            for n in limits {
                script.push_str(&format!("ucinewgame\ngo nodes {n}\n"));
            }
        }
        script.push_str("quit\n");
        let lines = run_script(&script);
        let found = searches(&lines);
        assert_eq!(found.len(), 2 * limits.len());
        for (i, search) in found.iter().enumerate() {
            let n = limits[i % limits.len()];
            assert_eq!(search.nodes(), n, "search {i}");
            assert!(search.has("info string family=alphabeta"));
            assert!(search.has("info string stop=nodes"));
            for line in search.lines.iter().filter(|l| l.starts_with("info depth")) {
                assert!(field(line, "nodes").unwrap().parse::<u64>().unwrap() <= n);
            }
            assert!(search.best().len() >= 4);
        }
        outputs.push(strip_volatile(&lines));
    }
    let _ = std::fs::remove_file(&path);
    // The file and the inline profile are the same player.
    assert_eq!(outputs[0], outputs[1]);
}

/// A node-clock game fragment: both colours, book moves, ordinary moves,
/// low budgets (mental drop), a noisy profile.
fn clock_script(seed: u64) -> String {
    let mut script = String::new();
    script.push_str("setoption name NodeClock value true\n");
    script.push_str("setoption name BaseBudget value 1500\n");
    script.push_str(
        "setoption name Profile value {\"family\": \"alphabeta\", \"abilities\": {\"opening\": 6, \"focus\": 4, \"mental\": 4, \"vision\": 6, \"memory\": 8}, \"personality\": {\"contempt\": 120, \"budget_habit\": -80}}\n",
    );
    script.push_str(&format!("setoption name Seed value {seed}\nucinewgame\nisready\n"));
    let moves: Vec<&str> = GAME.split(' ').collect();
    let mut remaining = [45_000i64, 45_000i64];
    for ply in 0..moves.len() {
        let list = moves[..ply].join(" ");
        let sep = if ply == 0 { "" } else { " moves " };
        script.push_str(&format!("position startpos{sep}{list}\n"));
        script.push_str(&format!(
            "go wtime {} btime {} winc 750 binc 750\n",
            remaining[0], remaining[1]
        ));
        // A made-up but fixed clock history that ends in budget pressure.
        remaining[ply % 2] = (remaining[ply % 2] * 3 / 4).max(900);
    }
    script.push_str("quit\n");
    script
}

#[test]
fn node_clock_games_do_not_depend_on_the_wall_clock() {
    let script = clock_script(4711);
    let quiet = run_script(&script);
    let found = searches(&quiet);
    assert_eq!(found.len(), GAME.split(' ').count());
    // The fragment really covers what it is meant to cover.
    assert!(found.iter().any(|s| s.lines.iter().any(|l| l.starts_with("info string book=1 "))));
    assert!(found.iter().any(|s| s.has("info string tilt=budget")));
    assert!(found.iter().any(|s| s.nodes() > 1000));
    assert!(found.iter().all(|s| !s.has("info string stop=time")));

    // The same script while every core is busy: slower, but not different.
    let stop = Arc::new(AtomicBool::new(false));
    let burners: Vec<_> = (0..4)
        .map(|_| {
            let stop = Arc::clone(&stop);
            thread::spawn(move || {
                let mut x = 1u64;
                while !stop.load(Ordering::Relaxed) {
                    for _ in 0..10_000 {
                        x = x.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                    }
                    std::hint::black_box(x);
                }
            })
        })
        .collect();
    let loaded = run_script(&script);
    stop.store(true, Ordering::Relaxed);
    for b in burners {
        let _ = b.join();
    }
    assert_eq!(strip_volatile(&quiet), strip_volatile(&loaded));
    // And once more without load, in a third process.
    assert_eq!(strip_volatile(&quiet), strip_volatile(&run_script(&script)));
    // Another seed is another game.
    assert_ne!(strip_volatile(&quiet), strip_volatile(&run_script(&clock_script(4712))));
}

/// The node-clock fragment of `clock_script` for an awakened talent with
/// the family pack at `level`, a flaw and a pronounced personality.
fn pack_clock_script(level: u8, seed: u64) -> String {
    clock_script(seed).replace(
        "\"personality\": {\"contempt\": 120, \"budget_habit\": -80}}",
        &format!(
            "\"personality\": {{\"contempt\": 120, \"aggression\": 200}}, \"talent\": {{\"stage\": {level}, \"pack_level\": {level}, \"flaw\": \"glass_mental\"}}}}"
        ),
    )
}

#[test]
fn pack_games_are_the_same_in_every_process() {
    for level in 1..=3u8 {
        let script = pack_clock_script(level, 99);
        assert!(script.contains(&format!("\"pack_level\": {level}")), "the profile was not replaced");
        let first = run_script(&script);
        let found = searches(&first);
        assert_eq!(found.len(), GAME.split(' ').count());
        // Book moves first (an awakened talent knows eight of them), then
        // the player's own searches with the pack and the style choice.
        assert!(found.iter().any(|s| s.lines.iter().any(|l| l.starts_with("info string book=1 "))));
        assert!(found.iter().any(|s| s.nodes() > 500));
        assert!(found.iter().all(|s| s.lines.iter().any(|l| l.starts_with("info string style="))));
        assert!(found.iter().all(|s| !s.has("info string stop=time")));
        let second = run_script(&script);
        assert_eq!(strip_volatile(&first), strip_volatile(&second), "pack level {level}");
        // Another level is another player.
        if level > 1 {
            assert_ne!(
                strip_volatile(&first),
                strip_volatile(&run_script(&pack_clock_script(level - 1, 99)))
            );
        }
    }
}

#[test]
fn referee_is_pure_across_processes() {
    let question = format!("position fen {MIDDLEGAME} moves d1d2 a7a6\ngo nodes 30000\n");
    let fresh = run_script(&format!("setoption name Profile value {REFEREE}\n{question}quit\n"));
    let busy = run_script(&format!(
        "setoption name Seed value 99\nsetoption name Profile value {REFEREE}\n\
         position fen {KIWIPETE}\ngo nodes 20000\n\
         position startpos moves e2e4\ngo nodes 5000\n\
         setoption name Seed value 5\n\
         position fen {MIDDLEGAME} moves d1d2\ngo nodes 10000\n\
         {question}{question}quit\n"
    ));
    let fresh = searches(&fresh);
    let busy = searches(&busy);
    assert_eq!((fresh.len(), busy.len()), (1, 5));
    let expect = strip_volatile(&fresh[0].lines);
    assert_eq!(strip_volatile(&busy[3].lines), expect);
    assert_eq!(strip_volatile(&busy[4].lines), expect);
    assert_eq!(fresh[0].nodes(), 30_000);
}

#[test]
fn book_moves_report_zero_nodes_after_the_book_line() {
    let lines = run_script(
        "setoption name NodeClock value true\nsetoption name BaseBudget value 1000\n\
         setoption name Profile value {\"family\": \"alphabeta\", \"abilities\": {\"opening\": 20}}\n\
         ucinewgame\nposition fen rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4\n\
         go wtime 30000 btime 30000 winc 500 binc 500\n\
         position fen rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4 moves b1c3 e7e6 e2e3 b8d7 f1d3 d5c4 d3c4 b7b5 c4d3 a7a6 e3e4 c6c5 e4e5 c5d4 c3b5 f6g4\n\
         go wtime 30000 btime 30000 winc 500 binc 500\nquit\n",
    );
    let found = searches(&lines);
    assert_eq!(found.len(), 2);
    // First search: a book move.
    let book = &found[0];
    let n = book.lines.len();
    assert_eq!(book.lines[n - 3], "info string book=1 realnodes=8000");
    assert_eq!(book.nodes(), 0);
    assert_eq!(book.lines.iter().filter(|l| l.starts_with("info depth")).count(), 1);
    // Second search: 16 plies later the player is on its own budget
    // (30000 / 30 + 500 = 1500 nodes).
    let own = &found[1];
    assert!(own.lines.iter().all(|l| !l.starts_with("info string book=")));
    assert!(own.nodes() > 0 && own.nodes() <= 1500);
}

#[test]
fn fuzzed_profiles_over_the_process() {
    let mut rng = SplitMix64::new(0xBADC0DE);
    let values = [
        "null", "true", "false", "0", "-1", "21", "200", "-201", "99999999999999999999", "3.5",
        "\"x\"", "\"glass_mental\"", "[]", "{}", "[1, 2]", "{\"stage\": 2}", "1e9",
    ];
    let keys = [
        ("abilities", "vision"),
        ("abilities", "focus"),
        ("abilities", "mental"),
        ("abilities", "memory"),
        ("abilities", "opening"),
        ("abilities", "positional"),
        ("abilities", "endgame"),
        ("personality", "contempt"),
        ("personality", "budget_habit"),
        ("personality", "aggression"),
        ("talent", "stage"),
        ("talent", "pack_level"),
        ("talent", "flaw"),
        ("talent", "style_window_cp"),
        ("eval_weights", "mobility"),
    ];
    let mut script = String::from("setoption name BaseBudget value 100\n");
    let mut goes = 0;
    for round in 0..120 {
        let mut blocks: Vec<(String, Vec<String>)> = Vec::new();
        for _ in 0..rng.below(8) {
            let (block, key) = keys[rng.below(keys.len() as u64) as usize];
            let value = values[rng.below(values.len() as u64) as usize];
            match blocks.iter_mut().find(|(b, _)| b == block) {
                Some((_, members)) => members.push(format!("\"{key}\": {value}")),
                None => blocks.push((block.to_string(), vec![format!("\"{key}\": {value}")])),
            }
        }
        let mut members = vec!["\"family\": \"alphabeta\"".to_string()];
        for (block, inner) in &blocks {
            members.push(format!("\"{block}\": {{{}}}", inner.join(", ")));
        }
        match rng.below(6) {
            0 => members.push(format!("\"abilities\": {}", values[rng.below(values.len() as u64) as usize])),
            1 => members.push(format!("\"referee\": {}", values[rng.below(values.len() as u64) as usize])),
            2 => members.push(format!("\"talent\": {}", values[rng.below(values.len() as u64) as usize])),
            _ => {}
        }
        script.push_str(&format!("setoption name Profile value {{{}}}\n", members.join(", ")));
        let fen = [KIWIPETE, MIDDLEGAME][round % 2];
        script.push_str(&format!("position fen {fen}\ngo nodes {}\n", 50 + rng.below(400)));
        goes += 1;
    }
    script.push_str("quit\n");
    let lines = run_script(&script);
    let found = searches(&lines);
    assert_eq!(found.len(), goes);
    for search in &found {
        assert!(search.best().len() >= 4 && search.best() != "0000");
    }
    // Everything the engine said besides searches is a profile repair note.
    for line in &lines {
        assert!(
            line.starts_with("info ") || line.starts_with("bestmove "),
            "unexpected output line {line:?}"
        );
        assert!(!line.contains("profile error"), "{line}");
    }
}

/// Parses the suite: (FEN, solutions, id).
fn tactical_suite() -> Vec<(String, Vec<String>, String)> {
    let suite = include_str!("data/tactics.epd");
    let mut positions = Vec::new();
    for line in suite.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')) {
        let (fen, rest) = line.split_once(" bm ").expect("bm field");
        let (moves, tail) = rest.split_once(';').expect("end of bm field");
        let id = tail.split("id \"").nth(1).and_then(|t| t.split('"').next()).unwrap_or("?");
        let solutions: Vec<String> = moves.split_whitespace().map(str::to_string).collect();
        positions.push((fen.to_string(), solutions, id.to_string()));
    }
    positions
}

/// "mate2 7" -> Some(2); "material 3" -> None.
fn mate_length(id: &str) -> Option<u32> {
    id.strip_prefix("mate").and_then(|rest| rest.chars().next()).and_then(|c| c.to_digit(10))
}

/// Lets `profile` search every position of the suite with 100,000 nodes
/// and returns the positions it did not solve. A mate counts as solved only
/// when it is also announced with the right length.
fn unsolved_tactics(profile: &str) -> Vec<String> {
    let positions = tactical_suite();
    let mut script = format!("setoption name Profile value {profile}\n");
    for (fen, _, _) in &positions {
        script.push_str(&format!("ucinewgame\nposition fen {fen}\ngo nodes 100000\n"));
    }
    script.push_str("quit\n");
    let lines = run_script(&script);
    let found = searches(&lines);
    assert_eq!(found.len(), positions.len());
    let mut failures = Vec::new();
    for (search, (fen, solutions, id)) in found.iter().zip(&positions) {
        assert!(search.nodes() <= 100_000);
        if !solutions.iter().any(|m| m == search.best()) {
            failures.push(format!("{id}: played {} instead of {solutions:?} in {fen}", search.best()));
        } else if let Some(n) = mate_length(id) {
            let want = format!("mate {n}");
            let toks: Vec<&str> = search.info().split_whitespace().collect();
            let i = toks.iter().position(|&t| t == "score").expect("score");
            let got = format!("{} {}", toks[i + 1], toks[i + 2]);
            if got != want {
                failures.push(format!("{id}: score {got} instead of {want} in {fen}"));
            }
        }
    }
    failures
}

/// The tactical suite: mates in two and three and simple material wins,
/// chosen and verified with Stockfish (`tools/m2_tactics.py`), never by
/// what this engine plays.
#[test]
fn tactical_suite_is_big_enough() {
    let positions = tactical_suite();
    assert!(positions.len() >= 30, "the suite has only {} positions", positions.len());
    let mates = positions.iter().filter(|p| mate_length(&p.2).is_some()).count();
    assert!(mates >= 10 && positions.len() - mates >= 10);
}

/// The perfect ordinary player (every ability at 20; opening knowledge off
/// so that its own search is tested) finds every key move within 100,000
/// nodes.
#[test]
fn tactical_suite_is_solved_by_the_perfect_profile() {
    let failures = unsolved_tactics(PERFECT);
    assert!(failures.is_empty(), "{} failed:\n{}", failures.len(), failures.join("\n"));
}

/// The family pack prunes, so it may answer a mate in three with a longer
/// mate; it must still solve most of the suite.
#[test]
fn tactical_suite_with_the_family_pack() {
    let total = tactical_suite().len();
    for (level, must_solve) in [(1u8, PACK_MUST_SOLVE[0]), (2, PACK_MUST_SOLVE[1]), (3, PACK_MUST_SOLVE[2])] {
        let profile = PERFECT.replace(
            "\"memory\": 20}",
            &format!("\"memory\": 20}}, \"talent\": {{\"pack_level\": {level}}}"),
        );
        assert!(profile.contains("pack_level"));
        let failures = unsolved_tactics(&profile);
        let solved = total - failures.len();
        assert!(
            solved >= must_solve,
            "pack level {level}: only {solved} of {total} solved:\n{}",
            failures.join("\n")
        );
    }
}

/// The standard player (every ability at 10, opening knowledge off) plays
/// with limited vision and with noise, so it may miss a few key moves: it
/// must solve at least STANDARD_MUST_SOLVE positions of the suite.
#[test]
fn tactical_suite_is_solved_by_the_standard_profile() {
    let total = tactical_suite().len();
    let failures = unsolved_tactics(STANDARD);
    let solved = total - failures.len();
    assert!(
        solved >= STANDARD_MUST_SOLVE,
        "only {solved} of {total} solved:\n{}",
        failures.join("\n")
    );
}
