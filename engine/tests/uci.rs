//! In-process tests of the UCI layer: protocol, league extensions, options,
//! node-budget clock, determinism and robustness against bad input.

use std::sync::Arc;

use cec_engine::family::{
    Family, Score, SearchMonitor, SearchRequest, SearchResult,
};
use cec_engine::rng::SplitMix64;
use cec_engine::types::Move;
use cec_engine::uci::{CaptureBuffer, Engine, Flow, Shared};
use cec_engine::Position;

struct Session {
    engine: Engine,
    out: CaptureBuffer,
    shared: Arc<Shared>,
    seq: u64,
    /// When set, every `go`/`perft` is followed by a `stop` that was read
    /// before the command started (as if both lines arrived in one write).
    stop_at_once: bool,
}

impl Session {
    fn new() -> Session {
        let out = CaptureBuffer::new();
        let shared = Arc::new(Shared::new());
        let engine = Engine::new(Box::new(out.clone()), Arc::clone(&shared));
        Session {
            engine,
            out,
            shared,
            seq: 0,
            stop_at_once: false,
        }
    }

    /// Sends one line and returns the output lines it produced. Does what
    /// the stdin reader does for `go`/`perft` lines: registers them, so that
    /// a `stop` can be addressed to them.
    fn send(&mut self, line: &str) -> Vec<String> {
        self.seq += 1;
        if matches!(cec_engine::uci::command_word(line), Some("go") | Some("perft")) {
            self.shared.note_job(self.seq);
            if self.stop_at_once {
                self.shared.request_stop();
            }
        }
        let flow = self.engine.handle_line(self.seq, line);
        assert_eq!(flow, Flow::Continue, "unexpected quit for {line:?}");
        self.out.take().lines().map(str::to_string).collect()
    }

    /// Sends one line that must produce exactly one output line.
    fn ask(&mut self, line: &str) -> String {
        let out = self.send(line);
        assert_eq!(out.len(), 1, "expected one line for {line:?}, got {out:?}");
        out[0].clone()
    }
}

/// Value following `key` in a space-separated line.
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

/// Splits the output of a `go` into (last info line, bestmove).
fn go_result(lines: &[String]) -> (String, String) {
    let n = lines.len();
    assert!(n >= 2, "go output too short: {lines:?}");
    let best = &lines[n - 1];
    let info = &lines[n - 2];
    assert!(best.starts_with("bestmove "), "last line is {best:?}");
    assert!(
        info.starts_with("info depth "),
        "the line before bestmove must be the final info line, got {info:?}"
    );
    (info.clone(), best["bestmove ".len()..].to_string())
}

fn nodes_of(info: &str) -> u64 {
    field(info, "nodes").and_then(|v| v.parse().ok()).expect("nodes field")
}

const KIWIPETE: &str = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1";

// ----- protocol ----------------------------------------------------------------

#[test]
fn uci_handshake() {
    let mut s = Session::new();
    let out = s.send("uci");
    let mut expected = vec![
        format!("id name CEC Engine {}", env!("CARGO_PKG_VERSION")),
        "id author Chess Engine Championship project".to_string(),
        "option name Hash type spin default 16 min 1 max 1024".to_string(),
        "option name NodeClock type check default false".to_string(),
        "option name DrawScore type spin default 0 min -10000 max 10000".to_string(),
        "option name Seed type string default 0".to_string(),
        "option name Profile type string default <empty>".to_string(),
        "option name BaseBudget type spin default 20000 min 100 max 100000000".to_string(),
    ];
    // Screening builds (cargo feature `tuning`) only.
    if cfg!(feature = "tuning") {
        expected.push("option name Tune type string default <empty>".to_string());
    }
    expected.push("uciok".to_string());
    assert_eq!(out, expected);
    assert_eq!(s.ask("isready"), "readyok");
    assert!(s.send("ucinewgame").is_empty());
    assert!(s.send("debug on").is_empty());
    assert!(s.send("stop").is_empty());
    assert!(s.send("ponderhit").is_empty());
}

#[test]
fn quit_ends_the_session() {
    let out = CaptureBuffer::new();
    let mut engine = Engine::new(Box::new(out.clone()), Arc::new(Shared::new()));
    assert_eq!(engine.handle_line(1, "isready"), Flow::Continue);
    assert_eq!(engine.handle_line(2, "quit"), Flow::Quit);
    assert_eq!(engine.handle_line(3, "  quit  \r"), Flow::Quit);
}

#[test]
fn crlf_and_extra_whitespace_are_tolerated() {
    let mut s = Session::new();
    assert_eq!(s.ask("isready\r"), "readyok");
    assert_eq!(s.ask("  \t isready \t \r"), "readyok");
    assert!(s.send("position   startpos   moves   e2e4  \t e7e5\r").is_empty());
    assert_eq!(
        s.ask("fen\r"),
        "fen rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    );
    assert!(s.send("").is_empty());
    assert!(s.send("\r").is_empty());
    assert!(s.send("   ").is_empty());
    // A UTF-8 byte order mark in front of the first command is ignored.
    assert_eq!(s.ask("\u{feff}isready\r"), "readyok");
}

// ----- extensions ----------------------------------------------------------------

#[test]
fn extension_replies() {
    let mut s = Session::new();
    assert_eq!(
        s.ask("fen"),
        "fen rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    );
    assert_eq!(
        s.ask("legal"),
        "legal a2a3 a2a4 b1a3 b1c3 b2b3 b2b4 c2c3 c2c4 d2d3 d2d4 e2e3 e2e4 f2f3 f2f4 g1f3 g1h3 \
         g2g3 g2g4 h2h3 h2h4"
    );
    assert_eq!(s.ask("status"), "status ongoing");
    assert_eq!(s.ask("san"), "san");
    assert_eq!(s.ask("eval"), "eval 0");

    s.send("position startpos moves e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5c6 d7c6 e1g1");
    assert_eq!(s.ask("san"), "san e4 e5 Nf3 Nc6 Bb5 a6 Bxc6 dxc6 O-O");
    assert_eq!(
        s.ask("fen"),
        "fen r1bqkbnr/1pp2ppp/p1p5/4p3/4P3/5N2/PPPP1PPP/RNBQ1RK1 b kq - 1 5"
    );

    // Fool's mate: no legal moves, status checkmate.
    s.send("position startpos moves f2f3 e7e5 g2g4 d8h4");
    assert_eq!(s.ask("legal"), "legal");
    assert_eq!(s.ask("status"), "status checkmate");
    assert_eq!(s.ask("san"), "san f3 e5 g4 Qh4#");

    // SAN is relative to the base position of the `position` command.
    s.send("position fen 7k/4P3/8/8/8/8/8/4K3 w - - 0 1 moves e7e8q h8h7");
    assert_eq!(s.ask("san"), "san e8=Q+ Kh7");
    assert_eq!(s.ask("status"), "status ongoing");
    // The static evaluation is from the side to move's point of view.
    let eval: i32 = s.ask("eval")["eval ".len()..].parse().unwrap();
    assert!(eval > 800);
    s.send("position fen 7k/4P3/8/8/8/8/8/4K3 w - - 0 1 moves e7e8q");
    let eval: i32 = s.ask("eval")["eval ".len()..].parse().unwrap();
    assert!(eval < -800);
}

#[test]
fn status_uses_the_move_history() {
    let mut s = Session::new();
    s.send("position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1");
    assert_eq!(s.ask("status"), "status ongoing");
    s.send("position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1 f6g8");
    assert_eq!(s.ask("status"), "status draw_repetition");
    // The same position given as a bare FEN has no history.
    s.send("position fen rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 8 5");
    assert_eq!(s.ask("status"), "status ongoing");

    s.send("position fen 8/8/4k3/8/8/3RK3/8/8 w - - 99 80 moves d3d4");
    assert_eq!(s.ask("status"), "status draw_50move");
    s.send("position fen 8/8/4k3/8/8/3BK3/8/8 w - - 0 1");
    assert_eq!(s.ask("status"), "status draw_insufficient");
    s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    assert_eq!(s.ask("status"), "status stalemate");
}

#[test]
fn display_command() {
    let mut s = Session::new();
    let out = s.send("d");
    assert_eq!(out.len(), 20);
    assert_eq!(out[1], " | r | n | b | q | k | b | n | r | 8");
    assert_eq!(out[15], " | R | N | B | Q | K | B | N | R | 1");
    assert_eq!(out[17], "   a   b   c   d   e   f   g   h");
    assert_eq!(
        out[18],
        "fen rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    );
    let key = out[19].strip_prefix("key ").expect("key line");
    assert_eq!(key.len(), 16);
    assert_eq!(
        u64::from_str_radix(key, 16).unwrap(),
        Position::startpos().key()
    );
}

#[test]
fn perft_command() {
    let mut s = Session::new();
    let out = s.send("perft 3");
    assert_eq!(out.len(), 22);
    assert_eq!(out[0], "a2a3: 380");
    assert_eq!(out[19], "h2h4: 420");
    assert_eq!(out[20], "");
    assert_eq!(out[21], "Nodes searched: 8902");
    let mut sorted = out[..20].to_vec();
    sorted.sort();
    assert_eq!(sorted, out[..20].to_vec());

    let again = s.send("go perft 3");
    assert_eq!(again, out);

    s.send(&format!("position fen {KIWIPETE}"));
    let out = s.send("perft 2");
    assert_eq!(out.last().map(String::as_str), Some("Nodes searched: 2039"));
    assert_eq!(out.len(), 48 + 2);

    assert_eq!(s.send("perft 0"), vec!["".to_string(), "Nodes searched: 1".to_string()]);
    assert_eq!(s.ask("perft"), "info string perft: expected a non-negative depth");
    assert_eq!(s.ask("perft x"), "info string perft: expected a non-negative depth");
    assert_eq!(s.ask("perft -1"), "info string perft: expected a non-negative depth");
    assert_eq!(s.ask("go perft -4"), "info string perft: expected a non-negative depth");
}

// ----- position ----------------------------------------------------------------

#[test]
fn illegal_move_stops_the_move_list() {
    let mut s = Session::new();
    let out = s.send("position startpos moves e2e4 e7e5 e4e5 g1f3");
    assert_eq!(out, vec!["info string illegal move e4e5".to_string()]);
    // The moves before the illegal one were applied, the rest was dropped.
    assert_eq!(
        s.ask("fen"),
        "fen rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    );
    assert_eq!(s.ask("san"), "san e4 e5");
    assert_eq!(s.ask("isready"), "readyok");

    for bad in ["zzzz", "e2", "0000", "e2e4q", "\u{1F600}", "e7e5"] {
        let out = s.send(&format!("position startpos moves {bad}"));
        assert_eq!(out.len(), 1, "{bad}");
        assert!(out[0].starts_with("info string illegal move "), "{out:?}");
        assert_eq!(
            s.ask("fen"),
            "fen rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
        );
    }
}

#[test]
fn bad_position_commands_keep_the_old_position() {
    let mut s = Session::new();
    s.send("position startpos moves d2d4");
    let fen = s.ask("fen");
    for bad in [
        "position",
        "position fen",
        "position fen 8/8/8/8/8/8/8/8 w - - 0 1",
        "position fen rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq",
        "position fen not a fen at all really",
        "position moves e2e4",
        "position startfen",
        "position fen 4k3/4Q3/8/8/8/8/8/4K3 w - - 0 1",
    ] {
        let out = s.send(bad);
        assert_eq!(out.len(), 1, "{bad}: {out:?}");
        assert!(out[0].starts_with("info string "), "{bad}: {out:?}");
        assert_eq!(s.ask("fen"), fen, "{bad}");
    }
    // 4-field FEN with moves.
    assert!(s
        .send("position fen rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - moves e2e4")
        .is_empty());
    assert_eq!(
        s.ask("fen"),
        "fen rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    );
}

// ----- options ----------------------------------------------------------------

#[test]
fn setoption_values() {
    let mut s = Session::new();
    assert!(s.send("setoption name Hash value 64").is_empty());
    assert_eq!(s.engine.options().hash_mb, 64);
    assert_eq!(s.ask("setoption name Hash value 5000"), "info string Hash clamped to 1024");
    assert_eq!(s.engine.options().hash_mb, 1024);
    assert_eq!(s.ask("setoption name hash value 0"), "info string Hash clamped to 1");
    assert_eq!(s.engine.options().hash_mb, 1);
    assert_eq!(s.ask("setoption name Hash value big"), "info string setoption Hash: invalid value");
    assert_eq!(s.ask("setoption name Hash"), "info string setoption Hash: invalid value");
    assert_eq!(s.engine.options().hash_mb, 1);

    assert!(s.send("setoption name NodeClock value true").is_empty());
    assert!(s.engine.options().node_clock);
    assert!(s.send("setoption name nodeclock value FALSE").is_empty());
    assert!(!s.engine.options().node_clock);
    assert!(s.ask("setoption name NodeClock value maybe").starts_with("info string "));

    assert!(s.send("setoption name DrawScore value -25").is_empty());
    assert_eq!(s.engine.options().draw_score, -25);
    assert_eq!(
        s.ask("setoption name DrawScore value 99999"),
        "info string DrawScore clamped to 10000"
    );
    assert_eq!(s.engine.options().draw_score, 10_000);

    assert!(s.send("setoption name Seed value 18446744073709551615").is_empty());
    assert_eq!(s.engine.options().seed, u64::MAX);
    for bad in ["18446744073709551616", "-1", "abc", "", "1 2", "+5"] {
        let out = s.send(&format!("setoption name Seed value {bad}"));
        assert_eq!(out.len(), 1, "{bad}");
        assert!(out[0].starts_with("info string setoption Seed"), "{out:?}");
        assert_eq!(s.engine.options().seed, u64::MAX);
    }
    assert!(s.send("setoption name Seed value 42").is_empty());
    assert_eq!(s.engine.options().seed, 42);

    assert_eq!(s.ask("setoption name Nonsense value 1"), "info string unknown option: Nonsense");
    assert_eq!(s.ask("setoption"), "info string setoption: expected 'name'");
    assert_eq!(s.ask("setoption Hash 3"), "info string setoption: expected 'name'");
    assert_eq!(s.ask("isready"), "readyok");
}

#[test]
fn profile_option() {
    let mut s = Session::new();
    assert_eq!(s.engine.profile().family, "baseline");
    assert!(s
        .send(r#"setoption name Profile value {"family": "baseline", "note": "a value with  spaces", "n": 3}"#)
        .is_empty());
    assert_eq!(s.engine.profile().int(&["n"], 0), 3);
    assert_eq!(s.engine.profile().string(&["note"], ""), "a value with  spaces");
    assert_eq!(s.engine.family_name(), "baseline");

    // Unknown family and broken JSON are reported; the old profile stays.
    let out = s.ask(r#"setoption name Profile value {"family": "no-such-family"}"#);
    assert!(out.starts_with("info string profile error: unknown family 'no-such-family'"), "{out}");
    let out = s.ask(r#"setoption name Profile value {"family": "#);
    assert!(out.starts_with("info string profile error: "), "{out}");
    let out = s.ask("setoption name Profile value /no/such/dir/profile.json");
    assert!(out.starts_with("info string profile error: "), "{out}");
    assert_eq!(s.engine.profile().int(&["n"], 0), 3);

    // A profile file.
    let path = std::env::temp_dir().join(format!("cec-uci-test-{}.json", std::process::id()));
    std::fs::write(&path, r#"{"family": "baseline", "n": 9}"#).unwrap();
    assert!(s
        .send(&format!("setoption name Profile value {}", path.display()))
        .is_empty());
    assert_eq!(s.engine.profile().int(&["n"], 0), 9);
    let _ = std::fs::remove_file(&path);

    // Empty value resets to the default profile.
    assert!(s.send("setoption name Profile value <empty>").is_empty());
    assert_eq!(s.engine.profile().int(&["n"], 0), 0);
    assert!(s.send("setoption name Profile").is_empty());
}

// ----- go: node budget ----------------------------------------------------------

#[test]
fn go_nodes_is_an_exact_hard_cap() {
    let mut s = Session::new();
    for fen in [cec_engine::START_FEN, KIWIPETE] {
        s.send(&format!("position fen {fen}"));
        let legal = s.ask("legal");
        for n in [0u64, 1, 2, 3, 5, 10, 47, 100, 1000, 1023, 1024, 1025, 4096, 30_000] {
            let out = s.send(&format!("go nodes {n}"));
            let (info, best) = go_result(&out);
            // These positions have huge trees: the whole budget is used, and
            // never a single node more.
            assert_eq!(nodes_of(&info), n, "go nodes {n} on {fen}");
            assert!(legal.split(' ').any(|m| m == best), "illegal bestmove {best}");
            for line in &out {
                if line.starts_with("info depth") {
                    assert!(nodes_of(line) <= n);
                }
            }
        }
    }
}

#[test]
fn go_nodes_on_small_trees_stays_below_the_cap() {
    let mut s = Session::new();
    // K v K: every line is an immediate draw, the tree is tiny.
    s.send("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1");
    let out = s.send("go nodes 100000");
    let (info, best) = go_result(&out);
    assert!(nodes_of(&info) <= 100_000);
    assert!(nodes_of(&info) > 0);
    assert_eq!(best.len(), 4);
    assert!(out.iter().any(|l| l == "info string stop=depth"));
}

#[test]
fn last_info_line_carries_the_total() {
    let mut s = Session::new();
    let out = s.send("go nodes 5000");
    let (info, _) = go_result(&out);
    assert_eq!(nodes_of(&info), 5000);
    // Extras come as `info string key=value` before the final info line.
    assert!(out.iter().any(|l| l == "info string family=baseline"));
    assert!(out.iter().any(|l| l == "info string stop=nodes"));
    let q = out
        .iter()
        .find_map(|l| l.strip_prefix("info string qnodes="))
        .expect("qnodes extra");
    assert!(q.parse::<u64>().unwrap() <= 5000);
    // Every info line has the mandatory fields.
    for line in out.iter().filter(|l| l.starts_with("info depth")) {
        for key in ["depth", "score", "nodes", "nps", "time", "pv"] {
            assert!(field(line, key).is_some(), "{key} missing in {line}");
        }
    }
}

#[test]
fn node_clock_allocates_a_hard_node_allowance() {
    let mut s = Session::new();
    s.send("setoption name NodeClock value true");
    // White: 3000/30 + 40*3/4 = 130 nodes.
    let out = s.send("go wtime 3000 btime 6000 winc 40 binc 0");
    assert_eq!(nodes_of(&go_result(&out).0), 130);
    // Black: 6000/30 + 0 = 200 nodes.
    s.send("position startpos moves e2e4");
    let out = s.send("go wtime 3000 btime 6000 winc 40 binc 0");
    assert_eq!(nodes_of(&go_result(&out).0), 200);
    // Clamped to [1, remaining].
    let out = s.send("go wtime 3000 btime 20 winc 0 binc 0");
    assert_eq!(nodes_of(&go_result(&out).0), 1);
    let out = s.send("go wtime 3000 btime 50 winc 0 binc 1000");
    assert_eq!(nodes_of(&go_result(&out).0), 50);
    // Nothing left: answer without searching, still a legal move.
    let out = s.send("go wtime 3000 btime 0 winc 0 binc 0");
    let (info, best) = go_result(&out);
    assert_eq!(nodes_of(&info), 0);
    assert!(s.ask("legal").split(' ').any(|m| m == best));
    // `go nodes` still applies and the smaller cap wins.
    let out = s.send("go nodes 77 wtime 3000 btime 6000");
    assert_eq!(nodes_of(&go_result(&out).0), 77);
    let out = s.send("go nodes 5000 wtime 3000 btime 6000");
    assert_eq!(nodes_of(&go_result(&out).0), 200);
    // movetime is a wall-clock quantity: ignored (with a note) in this mode.
    let out = s.send("go btime 6000 movetime 1");
    assert!(out.iter().any(|l| l.contains("movetime is ignored")));
    assert_eq!(nodes_of(&go_result(&out).0), 200);

    // With the node clock off the same command is a wall-clock search.
    s.send("setoption name NodeClock value false");
    let out = s.send("go wtime 40 btime 40");
    let (_, best) = go_result(&out);
    assert_eq!(best.len(), 4);
    assert!(out.iter().any(|l| l == "info string stop=time"));
}

#[test]
fn searches_are_deterministic() {
    let script: Vec<String> = vec![
        "setoption name Seed value 7".to_string(),
        "position startpos".to_string(),
        "go nodes 20000".to_string(),
        "position startpos moves e2e4 c7c5 g1f3 d7d6 d2d4 c5d4 f3d4 g8f6 b1c3 a7a6".to_string(),
        "go nodes 30000".to_string(),
        format!("position fen {KIWIPETE}"),
        "go nodes 25000".to_string(),
        "go depth 4".to_string(),
        "setoption name NodeClock value true".to_string(),
        "go wtime 300000 btime 300000 winc 2000 binc 2000".to_string(),
        "setoption name DrawScore value -30".to_string(),
        "position fen 8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1".to_string(),
        "go nodes 15000".to_string(),
    ];
    let run = |s: &mut Session| -> Vec<String> {
        let mut all = Vec::new();
        for line in &script {
            all.extend(s.send(line));
        }
        strip_volatile(&all)
    };
    let mut a = Session::new();
    let first = run(&mut a);
    let mut b = Session::new();
    let second = run(&mut b);
    assert_eq!(first, second, "two fresh engines disagree");
    assert!(first.iter().filter(|l| l.starts_with("bestmove ")).count() == 6);

    // The same `go` twice in one engine, with and without ucinewgame.
    let mut s = Session::new();
    s.send(&format!("position fen {KIWIPETE}"));
    let one = strip_volatile(&s.send("go nodes 40000"));
    let two = strip_volatile(&s.send("go nodes 40000"));
    s.send("ucinewgame");
    let three = strip_volatile(&s.send("go nodes 40000"));
    assert_eq!(one, two);
    assert_eq!(one, three);
    // A smaller budget gives a prefix-consistent search: same first lines.
    let small = strip_volatile(&s.send("go nodes 3000"));
    let shared: Vec<&String> = small.iter().filter(|l| l.starts_with("info depth")).collect();
    for line in &shared[..shared.len() - 1] {
        assert!(one.contains(line), "{line} missing from the larger search");
    }
}

#[test]
fn go_depth_stops_at_that_depth() {
    let mut s = Session::new();
    let out = s.send("go depth 3");
    let (info, _) = go_result(&out);
    assert_eq!(field(&info, "depth"), Some("3"));
    let depths: Vec<&str> = out
        .iter()
        .filter(|l| l.starts_with("info depth"))
        .filter_map(|l| field(l, "depth"))
        .collect();
    assert_eq!(depths, vec!["1", "2", "3", "3"]);
    assert!(out.iter().any(|l| l == "info string stop=depth"));
    // The PV of a depth-3 search from the start position has three moves.
    let pv_start = info.find(" pv ").expect("pv");
    assert_eq!(info[pv_start + 4..].split(' ').count(), 3);
}

#[test]
fn go_with_bad_arguments() {
    let mut s = Session::new();
    for bad in ["go nodes", "go nodes abc", "go depth x", "go wtime", "go movetime 1e3", "go depth 2 nodes"] {
        let out = s.send(bad);
        assert_eq!(out.len(), 1, "{bad}: {out:?}");
        assert!(out[0].starts_with("info string go: missing or invalid value"), "{out:?}");
    }
    // Unknown tokens are skipped with a note; the search still runs.
    let out = s.send("go nodes 50 banana");
    assert!(out.iter().any(|l| l == "info string go: ignored token banana"));
    assert_eq!(nodes_of(&go_result(&out).0), 50);
    let out = s.send("go searchmoves e2e4 d2d4 nodes 50");
    assert!(out.iter().any(|l| l.contains("searchmoves")));
    assert_eq!(nodes_of(&go_result(&out).0), 50);
    // Absurd numbers are clamped, not fatal.
    let out = s.send("go depth 99999999999999999999999999 nodes 200");
    assert_eq!(nodes_of(&go_result(&out).0), 200);
    let out = s.send("go nodes -5");
    assert_eq!(nodes_of(&go_result(&out).0), 0);
    let out = s.send("go depth -5 nodes 100000");
    assert_eq!(field(&go_result(&out).0, "depth"), Some("1"));
}

#[test]
fn league_families_honour_searchmoves() {
    let mut s = Session::new();
    let players = [
        r#"{"family": "alphabeta", "abilities": {"opening": 1}}"#,
        // Book moves and the referee are restricted as well.
        r#"{"family": "alphabeta", "abilities": {"opening": 20}}"#,
        r#"{"family": "alphabeta", "referee": true, "talent": {"pack_level": 3}}"#,
    ];
    for profile in players {
        assert!(s.send(&format!("setoption name Profile value {profile}")).is_empty());
        s.send("position startpos moves e2e4 e7e5");
        let out = s.send("go nodes 3000 searchmoves a2a3 h2h3");
        let (info, best) = go_result(&out);
        assert!(["a2a3", "h2h3"].contains(&best.as_str()), "{profile}: {out:?}");
        assert!(field(&info, "pv").is_some());
        assert!(!out.iter().any(|l| l.contains("not supported")), "{out:?}");
        // Moves that are not legal here are reported and left out.
        let out = s.send("go nodes 500 searchmoves e2e4 b1c3 e1e2");
        assert!(out.iter().any(|l| l == "info string go: searchmoves e2e4 is not legal; ignored"));
        assert!(!out.iter().any(|l| l.contains("searchmoves b1c3")));
        let (_, best) = go_result(&out);
        assert!(["b1c3", "e1e2"].contains(&best.as_str()), "{profile}: {out:?}");
        // Nothing legal left: the whole position is searched.
        let out = s.send("go nodes 500 searchmoves e2e4 a7a5");
        assert_eq!(out.iter().filter(|l| l.contains("is not legal; ignored")).count(), 2);
        let (info, _) = go_result(&out);
        assert_eq!(nodes_of(&info), if profile.contains("20") { 0 } else { 500 });
    }
    // The same search without searchmoves is unchanged by the option.
    s.send(r#"setoption name Profile value {"family": "alphabeta", "abilities": {"opening": 1}}"#);
    s.send("position startpos moves e2e4 e7e5");
    let plain = strip_volatile(&s.send("go nodes 2000"));
    s.send("ucinewgame");
    let again = strip_volatile(&s.send("go nodes 2000"));
    assert_eq!(plain, again);
}

#[test]
fn quiescence_stays_finite_with_many_pawns_about_to_promote() {
    // Regression: with all four promotions and no depth bound in the
    // quiescence search, `go depth 1` here did not finish within hundreds of
    // millions of nodes, and a node budget was spent inside the first root
    // move (answer: the unsearched fallback move at "depth 0").
    let cases = [
        ("8/PPPPPPPP/8/2k5/8/2K5/pppppppp/8 w - - 0 1", "8q"),
        ("8/PPPPPPPP/8/2k5/8/2K5/pppppppp/8 b - - 0 1", "1q"),
        ("N3N2N/1PP2PP1/8/k7/4K3/3Q4/ppp1qppp/3q4 w - - 2 21", ""),
    ];
    let mut s = Session::new();
    for (fen, best_suffix) in cases {
        s.send(&format!("position fen {fen}"));
        for depth in 1..=2 {
            // The node cap only keeps a regression from hanging the test.
            let out = s.send(&format!("go depth {depth} nodes 400000"));
            let (info, best) = go_result(&out);
            assert_eq!(field(&info, "depth"), Some(&*depth.to_string()), "{fen}: {info}");
            assert!(nodes_of(&info) < 100_000, "{fen} depth {depth}: {info}");
            assert!(out.iter().any(|l| l == "info string stop=depth"), "{fen}: {out:?}");
            assert!(best.ends_with(best_suffix), "{fen}: bestmove {best}");
        }
        // The node budget of a league move is enough for a real search.
        let out = s.send("go nodes 200000");
        let (info, _) = go_result(&out);
        let depth: u32 = field(&info, "depth").unwrap().parse().unwrap();
        assert!(depth >= 2, "{fen}: {info}");
    }
}

// ----- go: scores ----------------------------------------------------------------

#[test]
fn mate_scores() {
    let mut s = Session::new();
    // Mate in one.
    s.send("position fen 6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1");
    let out = s.send("go depth 2");
    let (info, best) = go_result(&out);
    assert_eq!(best, "a1a8");
    assert!(info.contains(" score mate 1 "), "{info}");

    // The side to move is mated in one whatever it does (Kh7 Qg7#).
    s.send("position fen 7k/8/5K2/6Q1/8/8/8/8 b - - 0 1");
    let out = s.send("go depth 3");
    let (info, best) = go_result(&out);
    assert_eq!(best, "h8h7");
    assert!(info.contains(" score mate -1 "), "{info}");

    // Mate in two (two rooks ladder).
    s.send("position fen 7k/8/8/8/8/8/R7/1R2K3 w - - 0 1");
    let out = s.send("go depth 4");
    let (info, _) = go_result(&out);
    assert!(info.contains(" score mate 2 "), "{info}");

    // `go mate N` is searched as depth 2N and finds that mate.
    let out = s.send("go mate 2");
    let (info, _) = go_result(&out);
    assert!(out.iter().any(|l| l == "info string go: mate 2 is searched as depth 4"));
    assert!(info.starts_with("info depth 4 score mate 2 "), "{info}");

    // Checkmated at the root: no move, mate 0.
    s.send("position fen 7k/6Q1/6K1/8/8/8/8/8 b - - 0 1");
    let out = s.send("go nodes 1000");
    let (info, best) = go_result(&out);
    assert_eq!(best, "0000");
    assert!(info.starts_with("info depth 0 score mate 0 nodes 0 "), "{info}");

    // Stalemate at the root: no move, draw score.
    s.send("position fen 7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    let out = s.send("go depth 5");
    let (info, best) = go_result(&out);
    assert_eq!(best, "0000");
    assert!(info.starts_with("info depth 0 score cp 0 nodes 0 "), "{info}");
}

#[test]
fn draw_score_is_from_the_engines_point_of_view() {
    let mut s = Session::new();
    s.send("setoption name DrawScore value 37");
    for stm in ["w", "b"] {
        // K v K: every continuation is a dead draw.
        s.send(&format!("position fen 8/8/4k3/8/8/4K3/8/8 {stm} - - 0 1"));
        let (info, _) = go_result(&s.send("go depth 3"));
        assert!(info.contains(" score cp 37 "), "{stm}: {info}");
    }
    s.send("setoption name DrawScore value -120");
    s.send("position fen 8/8/4k3/8/8/4K3/8/8 b - - 0 1");
    let (info, _) = go_result(&s.send("go depth 2"));
    assert!(info.contains(" score cp -120 "), "{info}");
}

#[test]
fn search_knows_repetition_and_fifty_move_draws() {
    let mut s = Session::new();
    // Black can repeat the start position for the third time with Ng8.
    let history = "position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1";
    s.send("setoption name DrawScore value 5000");
    s.send(history);
    let (info, best) = go_result(&s.send("go depth 1"));
    assert_eq!(best, "f6g8");
    assert!(info.contains(" score cp 5000 "), "{info}");
    // An engine that hates draws avoids exactly that move.
    s.send("setoption name DrawScore value -5000");
    s.send(history);
    let (_, best) = go_result(&s.send("go depth 1"));
    assert_ne!(best, "f6g8");
    // Without the history the same position is nothing special.
    s.send("setoption name DrawScore value 5000");
    s.send("position fen rnbqkb1r/pppppppp/5n2/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 7 4");
    let (info, _) = go_result(&s.send("go depth 1"));
    assert!(!info.contains(" score cp 5000 "), "{info}");

    // 50-move rule: a rook up, but every quiet move reaches the 100th half
    // move, so the position is worth exactly the draw score.
    s.send("setoption name DrawScore value 0");
    s.send("position fen 8/8/4k3/8/8/3RK3/8/8 w - - 99 80");
    for depth in 1..=3 {
        let (info, _) = go_result(&s.send(&format!("go depth {depth}")));
        assert!(info.contains(" score cp 0 "), "depth {depth}: {info}");
    }
    s.send("position fen 8/8/4k3/8/8/3RK3/8/8 w - - 0 80");
    let (info, _) = go_result(&s.send("go depth 2"));
    let cp: i32 = field(&info, "cp").unwrap().parse().unwrap();
    assert!(cp > 300, "{info}");
    // ... but a mate on the 100th half move still counts.
    s.send("position fen 7k/8/6K1/8/8/8/8/5Q2 w - - 99 80");
    let (info, best) = go_result(&s.send("go depth 2"));
    assert!(info.contains(" score mate 1 "), "{info}");
    assert!(best == "f1f8" || best.starts_with("f1"), "{best}");
}

// ----- stop handling ----------------------------------------------------------------

#[test]
fn stop_semantics_follow_input_order() {
    // A stop read BEFORE the go line must not cancel that search: with no
    // go/perft pending it is addressed to nothing.
    let mut s = Session::new();
    s.shared.request_stop();
    let out = s.send("go nodes 5000");
    assert_eq!(nodes_of(&go_result(&out).0), 5000);
    // ... and neither does a stop that was sent for an earlier search.
    s.stop_at_once = true;
    let out = s.send("go nodes 5000");
    assert!(out.iter().any(|l| l == "info string stop=stop"));
    s.stop_at_once = false;
    s.shared.request_stop();
    let out = s.send("go nodes 5000");
    assert_eq!(nodes_of(&go_result(&out).0), 5000);

    // A stop read AFTER the go line (here: already recorded) ends even an
    // infinite search at once, and bestmove is still a legal move.
    let mut s = Session::new();
    s.stop_at_once = true;
    let out = s.send("go infinite");
    let (info, best) = go_result(&out);
    assert!(nodes_of(&info) < 1024, "{info}");
    assert_eq!(best.len(), 4);
    assert!(out.iter().any(|l| l == "info string stop=stop"));
    // perft is abortable the same way.
    assert_eq!(s.ask("perft 9"), "info string perft aborted");
}

#[test]
fn stop_is_addressed_to_the_latest_search_only() {
    // Input order: go(1) position(2) go(3) stop(4), all read before the
    // worker starts. The stop belongs to line 3; line 1 must run in full.
    let out = CaptureBuffer::new();
    let shared = Arc::new(Shared::new());
    let mut engine = Engine::new(Box::new(out.clone()), Arc::clone(&shared));
    shared.note_job(1);
    shared.note_job(3);
    shared.request_stop();
    assert!(!shared.stop_requested_for(1));
    assert!(shared.stop_requested_for(3));

    engine.handle_line(1, "go nodes 30000");
    let first: Vec<String> = out.take().lines().map(str::to_string).collect();
    assert_eq!(nodes_of(&go_result(&first).0), 30_000, "{first:?}");
    assert!(first.iter().any(|l| l == "info string stop=nodes"));

    engine.handle_line(2, "position startpos moves e2e4");
    engine.handle_line(3, "go infinite");
    let second: Vec<String> = out.take().lines().map(str::to_string).collect();
    assert!(nodes_of(&go_result(&second).0) < 1024, "{second:?}");
    assert!(second.iter().any(|l| l == "info string stop=stop"));

    // Once the stopped command has finished, its stop is forgotten: it
    // cannot leak into a later search, and a stop with nothing pending is
    // addressed to nothing.
    shared.mark_finished(3);
    assert!(!shared.stop_requested_for(3));
    shared.request_stop();
    shared.note_job(4);
    assert!(!shared.stop_requested_for(4));
    engine.handle_line(4, "go nodes 700");
    let third: Vec<String> = out.take().lines().map(str::to_string).collect();
    assert_eq!(nodes_of(&go_result(&third).0), 700);

    // Two searches, each with its own stop, both read in advance.
    shared.note_job(5);
    shared.request_stop();
    shared.note_job(6);
    shared.request_stop();
    shared.request_stop(); // a repeated stop changes nothing
    for seq in [5, 6] {
        engine.handle_line(seq, "go infinite");
        let lines: Vec<String> = out.take().lines().map(str::to_string).collect();
        assert!(nodes_of(&go_result(&lines).0) < 1024, "{lines:?}");
        shared.mark_finished(seq);
    }
    // The same holds for perft.
    shared.note_job(7);
    shared.note_job(8);
    shared.request_stop();
    engine.handle_line(7, "perft 4"); // the position is still 1. e4
    let text = out.take();
    assert!(text.ends_with("Nodes searched: 405385\n"), "{text:?}");
    engine.handle_line(8, "perft 9");
    assert_eq!(out.take(), "info string perft aborted\n");
}

#[test]
fn run_loop_executes_a_piped_script_in_order() {
    // End of input without `quit`: bounded searches run to completion and
    // every command is answered in input order.
    let out = CaptureBuffer::new();
    let script = "isready\r\nposition startpos moves e2e4\r\ngo nodes 700\r\nfen\r\nbogus\r\n";
    let sink = out.clone();
    let code = cec_engine::uci::run(std::io::Cursor::new(script), move || sink.clone());
    assert_eq!(code, 0);
    let lines: Vec<String> = out.take().lines().map(str::to_string).collect();
    assert_eq!(lines[0], "readyok");
    let best = lines.iter().position(|l| l.starts_with("bestmove ")).expect("bestmove");
    assert_eq!(nodes_of(&lines[best - 1]), 700);
    assert_eq!(
        lines[best + 1],
        "fen rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    );
    assert_eq!(lines[best + 2], "info string unknown command: bogus");
    assert_eq!(lines.len(), best + 3);

    // `quit` ends the session; later lines are never executed.
    let out = CaptureBuffer::new();
    let sink = out.clone();
    let code = cec_engine::uci::run(
        std::io::Cursor::new("isready\nquit\nfen\nisready\n"),
        move || sink.clone(),
    );
    assert_eq!(code, 0);
    assert_eq!(out.take(), "readyok\n");
}

/// Output sink that records, for every final line of a `go`/`perft`, which
/// input line the engine had marked as finished at that moment.
#[derive(Clone)]
struct FinishProbe {
    shared: Arc<Shared>,
    seen: Arc<std::sync::Mutex<Vec<(String, u64)>>>,
}

impl std::io::Write for FinishProbe {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        let text = String::from_utf8_lossy(buf);
        for line in text.lines() {
            if line.starts_with("bestmove") || line.starts_with("Nodes searched") {
                self.seen
                    .lock()
                    .unwrap()
                    .push((line.to_string(), self.shared.finished_seq()));
            }
        }
        Ok(buf.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

#[test]
fn busy_state_ends_before_the_final_line_is_written() {
    // The reader answers `isready` itself only while a go/perft is busy. A
    // client that reacts to `bestmove` must therefore already find the
    // command marked as finished, or its `isready` could overtake output.
    let shared = Arc::new(Shared::new());
    let probe = FinishProbe {
        shared: Arc::clone(&shared),
        seen: Arc::new(std::sync::Mutex::new(Vec::new())),
    };
    let mut engine = Engine::new(Box::new(probe.clone()), Arc::clone(&shared));
    engine.handle_line(11, "go nodes 200");
    engine.handle_line(12, "perft 2");
    engine.handle_line(13, "go perft 1");
    engine.set_family(Box::new(PanickingFamily));
    engine.handle_line(14, "go nodes 5");
    let seen = probe.seen.lock().unwrap().clone();
    assert_eq!(seen.len(), 4, "{seen:?}");
    for ((line, finished), seq) in seen.iter().zip(11u64..) {
        assert_eq!(*finished, seq, "{line}");
    }
}

/// An output whose reader has gone away.
struct BrokenPipe;

impl std::io::Write for BrokenPipe {
    fn write(&mut self, _: &[u8]) -> std::io::Result<usize> {
        Err(std::io::Error::from(std::io::ErrorKind::BrokenPipe))
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

#[test]
fn a_lost_output_stops_all_work() {
    // Regression: write errors were ignored, so a search or perft kept
    // running for a reader that no longer existed. (If this regresses, the
    // test does not fail but hangs: none of these commands ends by itself.)
    let shared = Arc::new(Shared::new());
    let mut engine = Engine::new(Box::new(BrokenPipe), Arc::clone(&shared));
    assert!(!shared.output_lost());
    for (seq, line) in [(1, "go infinite"), (2, "perft 12"), (3, "go depth 100")] {
        shared.note_job(seq);
        assert_eq!(engine.handle_line(seq, line), Flow::Continue);
        assert!(shared.output_lost());
    }
    // The run loop gives up after the first command it cannot answer.
    let code = cec_engine::uci::run(
        std::io::Cursor::new("isready\ngo infinite\nperft 12\n"),
        || BrokenPipe,
    );
    assert_eq!(code, 0);
}

#[test]
fn input_end_bounds_are_node_counts() {
    use cec_engine::uci::{
        InputEnd, PERFT_NODES_AFTER_EOF, PERFT_NODES_AFTER_QUIT, SEARCH_NODES_AFTER_INPUT_END,
    };
    // The bounds are part of the reproducible behaviour of piped scripts;
    // the search bound must sit on the baseline's poll grid (1024 nodes).
    assert_eq!(SEARCH_NODES_AFTER_INPUT_END, 1 << 20);
    assert_eq!(SEARCH_NODES_AFTER_INPUT_END % 1024, 0);
    assert_eq!(PERFT_NODES_AFTER_QUIT, 1 << 26);
    // Kiwipete depth 5 (193,690,690), the largest listed perft, must fit.
    assert_eq!(PERFT_NODES_AFTER_EOF, 1 << 28);

    // In-process: the input has ended before the commands run.
    for how in [InputEnd::Eof, InputEnd::Quit] {
        let mut s = Session::new();
        assert_eq!(s.shared.input_end(), InputEnd::Open);
        s.shared.end_input(how);
        s.shared.end_input(InputEnd::Eof); // only the first end counts
        s.shared.end_input(InputEnd::Quit);
        assert_eq!(s.shared.input_end(), how);
        // Within the bound: exactly as with the input still open.
        let out = s.send("go nodes 30000");
        assert_eq!(nodes_of(&go_result(&out).0), 30_000);
        assert!(out.iter().any(|l| l == "info string stop=nodes"));
        let out = s.send("go depth 4");
        assert!(out.iter().any(|l| l == "info string stop=depth"));
        assert!(!out.iter().any(|l| l.contains("input ended")));
        assert_eq!(s.send("perft 4").last().map(String::as_str), Some("Nodes searched: 197281"));
        // Beyond it: cut at the bound, and said so.
        for cmd in ["go infinite", "go depth 100", "go nodes 5000000", "go movetime 3600000"] {
            let out = s.send(cmd);
            assert_eq!(nodes_of(&go_result(&out).0), SEARCH_NODES_AFTER_INPUT_END, "{cmd}");
            assert!(
                out.iter()
                    .any(|l| l == "info string input ended: search limited to 1048576 nodes"),
                "{cmd}: {out:?}"
            );
        }
        let aborted = s.ask("perft 12");
        match how {
            InputEnd::Quit => assert_eq!(
                aborted,
                "info string perft aborted: input ended (limit 67108864 nodes after quit)"
            ),
            _ => assert_eq!(
                aborted,
                "info string perft aborted: input ended (limit 268435456 nodes after the end of input)"
            ),
        }
    }
}

// ----- robustness ----------------------------------------------------------------

#[test]
fn unknown_commands_get_a_note() {
    let mut s = Session::new();
    assert_eq!(s.ask("hello world"), "info string unknown command: hello world");
    assert_eq!(s.ask("UCI"), "info string unknown command: UCI");
    assert_eq!(s.ask("xposition startpos"), "info string unknown command: xposition startpos");
    let out = s.ask("\u{0}\u{1}\u{7f}caf\u{e9} \u{1F600}");
    assert_eq!(out, "info string unknown command: ???caf? ?");
    let long = "x".repeat(5000);
    let out = s.ask(&long);
    assert!(out.len() < 200, "echo must be truncated");
    assert_eq!(s.ask("isready"), "readyok");
}

#[test]
fn fuzzed_input_never_breaks_the_engine() {
    let vocabulary: &[&str] = &[
        "position", "startpos", "fen", "moves", "e2e4", "e7e5", "g1f3", "e1g1", "a7a8q", "0000",
        "go", "nodes", "depth", "wtime", "btime", "winc", "binc", "movestogo", "movetime",
        "infinite", "perft", "ponder", "searchmoves", "mate", "setoption", "name", "value",
        "Hash", "NodeClock", "DrawScore", "Seed", "Profile", "true", "false", "{}",
        "{\"family\":\"baseline\"}", "{\"family\":\"x\"}", "{\"a\":[1,2,{\"b\":null}]}", "[[[[",
        "-1", "0", "1", "2", "3", "64", "99999999999999999999999", "-99999999999999999999999",
        "d", "legal", "status", "san", "eval", "ucinewgame", "isready", "uci", "stop", "debug",
        "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR", "w", "b", "KQkq", "-", "e3", "e6",
        "8/8/8/8/8/8/8/8", "4k3/8/8/8/8/8/8/4K3", "r3k2r/8/8/8/8/8/8/R3K2R",
        "8/8/8/K2pP2r/8/8/8/7k", "d6", "\u{0}", "\u{e9}\u{1F600}", "\t", "\r", "%s%s%n", "../../x",
        "QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/K6k",
    ];
    let mut rng = SplitMix64::new(2026);
    let mut s = Session::new();
    // Every search/perft is stopped immediately, so the fuzz run stays fast
    // even when a random line happens to be `go infinite` or `perft 30`.
    s.stop_at_once = true;
    let mut lines = 0;
    for _ in 0..6000 {
        let n = 1 + rng.below(9) as usize;
        let mut line = String::new();
        for i in 0..n {
            if i > 0 {
                line.push(' ');
            }
            line.push_str(vocabulary[rng.below(vocabulary.len() as u64) as usize]);
        }
        for out in s.send(&line) {
            assert!(
                !out.contains("internal error"),
                "internal error for input {line:?}: {out}"
            );
        }
        lines += 1;
    }
    assert_eq!(lines, 6000);
    assert_eq!(s.ask("isready"), "readyok");
    // The engine still knows the rules.
    s.send("position startpos");
    assert_eq!(s.ask("status"), "status ongoing");
    let out = s.send("perft 2");
    assert_eq!(out.last().map(String::as_str), Some("Nodes searched: 400"));
}

#[test]
fn random_byte_lines_are_harmless() {
    let mut rng = SplitMix64::new(99);
    let mut s = Session::new();
    s.stop_at_once = true;
    for _ in 0..3000 {
        let len = rng.below(120) as usize;
        let bytes: Vec<u8> = (0..len).map(|_| rng.below(256) as u8).collect();
        let line = String::from_utf8_lossy(&bytes).into_owned();
        // Lines containing a newline would be split by the reader; here we
        // only care that nothing panics.
        for out in s.send(&line.replace('\n', " ")) {
            assert!(!out.contains("internal error"), "{out}");
        }
    }
    assert_eq!(s.ask("isready"), "readyok");
}

// ----- misbehaving families ----------------------------------------------------------

struct PanickingFamily;

impl Family for PanickingFamily {
    fn name(&self) -> &'static str {
        "panicking"
    }

    fn new_game(&mut self) {}

    fn search(&mut self, _: &SearchRequest<'_>, _: &mut dyn SearchMonitor) -> SearchResult {
        panic!("deliberate test panic");
    }
}

struct LyingFamily;

impl Family for LyingFamily {
    fn name(&self) -> &'static str {
        "lying"
    }

    fn new_game(&mut self) {}

    fn search(&mut self, request: &SearchRequest<'_>, _: &mut dyn SearchMonitor) -> SearchResult {
        SearchResult {
            // a1a1 is never legal.
            best_move: Some(Move::new(0, 0, 0)),
            score: Score::Cp(1),
            pv: Vec::new(),
            nodes: request.limits.node_limit.unwrap_or(0) + 5,
            depth: 1,
            extras: vec![("multi\nline".to_string(), "va\rlue".to_string())],
        }
    }
}

#[test]
fn a_panicking_family_degrades_to_a_legal_move() {
    let mut s = Session::new();
    s.engine.set_family(Box::new(PanickingFamily));
    s.send("position startpos moves e2e4");
    let out = s.send("go nodes 100");
    assert_eq!(out.len(), 2, "{out:?}");
    assert_eq!(
        out[0],
        "info string internal error during search: deliberate test panic"
    );
    let best = out[1].strip_prefix("bestmove ").expect("bestmove line");
    assert!(s.ask("legal").split(' ').any(|m| m == best));
    // The engine is alive, kept its position and searches normally again.
    assert_eq!(s.ask("isready"), "readyok");
    assert_eq!(
        s.ask("fen"),
        "fen rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    );
    assert_eq!(s.engine.family_name(), "baseline");
    let out = s.send("go nodes 100");
    assert_eq!(nodes_of(&go_result(&out).0), 100);
}

#[test]
fn a_lying_family_is_caught() {
    let mut s = Session::new();
    s.engine.set_family(Box::new(LyingFamily));
    let out = s.send("go nodes 100");
    let (_, best) = go_result(&out);
    assert!(s.ask("legal").split(' ').any(|m| m == best), "{best}");
    assert!(out
        .iter()
        .any(|l| l == "info string internal error: family returned no legal move; using fallback"));
    assert!(out
        .iter()
        .any(|l| l == "info string internal error: node limit exceeded (105 > 100)"));
    // Extras cannot smuggle line breaks into the protocol stream.
    assert!(out.iter().any(|l| l == "info string multi?line=va?lue"));
}
