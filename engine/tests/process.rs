//! Tests that drive the real `cec-engine` executable over pipes: line
//! endings, `stop`/`quit`/end-of-input handling and process-level
//! determinism.

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

const TIMEOUT: Duration = Duration::from_secs(60);

struct Proc {
    child: Child,
    stdin: Option<ChildStdin>,
    lines: Receiver<String>,
}

impl Proc {
    fn spawn() -> Proc {
        let mut child = Command::new(env!("CARGO_BIN_EXE_cec-engine"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .expect("engine binary starts");
        let stdin = child.stdin.take();
        let stdout = child.stdout.take().expect("stdout pipe");
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                match line {
                    Ok(l) => {
                        if tx.send(l).is_err() {
                            break;
                        }
                    }
                    Err(_) => break,
                }
            }
        });
        Proc {
            child,
            stdin,
            lines: rx,
        }
    }

    fn write(&mut self, bytes: &[u8]) {
        let stdin = self.stdin.as_mut().expect("stdin still open");
        stdin.write_all(bytes).expect("write to engine");
        stdin.flush().expect("flush");
    }

    fn send(&mut self, line: &str) {
        self.write(format!("{line}\n").as_bytes());
    }

    fn close_stdin(&mut self) {
        self.stdin = None;
    }

    /// Next output line, or `None` on timeout / closed output.
    fn next_line(&mut self, timeout: Duration) -> Option<String> {
        match self.lines.recv_timeout(timeout) {
            Ok(l) => Some(l),
            Err(RecvTimeoutError::Timeout) | Err(RecvTimeoutError::Disconnected) => None,
        }
    }

    /// Reads lines until one satisfies `pred`; returns everything read.
    fn read_until(&mut self, pred: impl Fn(&str) -> bool) -> Vec<String> {
        let deadline = Instant::now() + TIMEOUT;
        let mut out = Vec::new();
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            match self.next_line(left) {
                Some(line) => {
                    let done = pred(&line);
                    out.push(line);
                    if done {
                        return out;
                    }
                }
                None => panic!("engine output ended or timed out; got so far: {out:?}"),
            }
        }
    }

    /// Reads everything until the engine closes its output.
    fn read_to_end(&mut self) -> Vec<String> {
        let deadline = Instant::now() + TIMEOUT;
        let mut out = Vec::new();
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            match self.lines.recv_timeout(left) {
                Ok(l) => out.push(l),
                Err(RecvTimeoutError::Disconnected) => return out,
                Err(RecvTimeoutError::Timeout) => panic!("engine did not finish: {out:?}"),
            }
        }
    }

    fn wait_exit(&mut self) -> ExitStatus {
        let deadline = Instant::now() + TIMEOUT;
        loop {
            if let Some(status) = self.child.try_wait().expect("try_wait") {
                return status;
            }
            if Instant::now() > deadline {
                let _ = self.child.kill();
                panic!("engine did not exit in time");
            }
            thread::sleep(Duration::from_millis(5));
        }
    }
}

impl Drop for Proc {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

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

fn is_bestmove(line: &str) -> bool {
    line.starts_with("bestmove ")
}

#[test]
fn interactive_session_with_crlf_line_endings() {
    let mut p = Proc::spawn();
    p.write(b"uci\r\n");
    let out = p.read_until(|l| l == "uciok");
    assert!(out[0].starts_with("id name CEC Engine "));
    p.write(b"isready\r\n");
    assert_eq!(p.read_until(|l| l == "readyok").len(), 1);
    p.write(b"position startpos moves e2e4 e7e5\r\nfen\r\n");
    let out = p.read_until(|l| l.starts_with("fen "));
    assert_eq!(
        out,
        vec!["fen rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2".to_string()]
    );
    p.write(b"go nodes 2000\r\n");
    let out = p.read_until(is_bestmove);
    let info = &out[out.len() - 2];
    assert!(info.contains(" nodes 2000 "), "{info}");
    // No carriage returns in the output.
    assert!(out.iter().all(|l| !l.contains('\r')));
    p.write(b"quit\r\n");
    assert!(p.wait_exit().success());
}

#[test]
fn stop_ends_an_infinite_search() {
    let mut p = Proc::spawn();
    p.send("position startpos");
    p.send("go infinite");
    // The search keeps running: no bestmove on its own.
    let quiet_until = Instant::now() + Duration::from_millis(300);
    while Instant::now() < quiet_until {
        if let Some(line) = p.next_line(Duration::from_millis(50)) {
            assert!(!is_bestmove(&line), "bestmove before stop: {line}");
        }
    }
    let sent = Instant::now();
    p.send("stop");
    let out = p.read_until(is_bestmove);
    assert!(sent.elapsed() < Duration::from_secs(5));
    assert!(out.iter().any(|l| l == "info string stop=stop"), "{out:?}");
    // The engine is idle again and usable.
    p.send("isready");
    p.read_until(|l| l == "readyok");
    p.send("go nodes 100");
    let out = p.read_until(is_bestmove);
    assert!(out[out.len() - 2].contains(" nodes 100 "));
    p.send("quit");
    assert!(p.wait_exit().success());
}

#[test]
fn isready_is_answered_during_a_search() {
    let mut p = Proc::spawn();
    p.send("go infinite");
    thread::sleep(Duration::from_millis(100));
    p.send("isready");
    let out = p.read_until(|l| l == "readyok");
    assert!(out.iter().all(|l| !is_bestmove(l)), "{out:?}");
    p.send("stop");
    p.read_until(is_bestmove);
    p.send("quit");
    assert!(p.wait_exit().success());
}

#[test]
fn quit_during_a_search_exits_promptly() {
    let mut p = Proc::spawn();
    p.send("go infinite");
    thread::sleep(Duration::from_millis(100));
    let sent = Instant::now();
    p.send("quit");
    assert!(p.wait_exit().success());
    assert!(sent.elapsed() < Duration::from_secs(5));
}

#[test]
fn go_then_stop_written_at_once_is_not_lost() {
    // Both lines arrive in one write; the stop must still end the search
    // (it was read after the go line), and end of input ends the process.
    let mut p = Proc::spawn();
    p.write(b"go infinite\nstop\n");
    let out = p.read_until(is_bestmove);
    assert!(out.iter().any(|l| l.starts_with("info depth ")));
    p.close_stdin();
    assert!(p.wait_exit().success());
}

#[test]
fn end_of_input_lets_bounded_searches_finish() {
    let mut p = Proc::spawn();
    p.write(b"position startpos\ngo nodes 50000\nfen\ngo depth 3\n");
    p.close_stdin();
    let out = p.read_to_end();
    assert!(p.wait_exit().success());
    let best: Vec<usize> = out
        .iter()
        .enumerate()
        .filter(|(_, l)| is_bestmove(l))
        .map(|(i, _)| i)
        .collect();
    assert_eq!(best.len(), 2, "{out:?}");
    assert!(out[best[0] - 1].contains(" nodes 50000 "), "{out:?}");
    assert!(out[best[0] + 1].starts_with("fen "));
    assert!(out[best[1] - 1].starts_with("info depth 3 "), "{out:?}");
}

#[test]
fn end_of_input_stops_an_unbounded_search() {
    let mut p = Proc::spawn();
    p.write(b"go infinite\n");
    thread::sleep(Duration::from_millis(100));
    p.close_stdin();
    let out = p.read_to_end();
    assert!(p.wait_exit().success());
    assert!(out.last().map(|l| is_bestmove(l)).unwrap_or(false), "{out:?}");
}

/// Runs a whole script (stdin closed afterwards) and returns the output
/// without the wall-clock fields.
fn run_script(script: &[u8]) -> Vec<String> {
    let mut p = Proc::spawn();
    p.write(script);
    p.close_stdin();
    let out = p.read_to_end();
    assert!(p.wait_exit().success());
    strip_volatile(&out)
}

#[test]
fn quit_does_not_throw_away_the_commands_before_it() {
    // Regression: `quit` used to act as `stop`, so a script ending in
    // `quit` printed "perft aborted" and a 0-node bestmove (or, depending
    // on thread timing, the real answer).
    let body = "position startpos\ngo nodes 200000\nperft 5\nstatus\n";
    let with_quit = run_script(format!("{body}quit\nfen\n").as_bytes());
    let info = with_quit
        .iter()
        .rfind(|l| l.starts_with("info depth"))
        .expect("info line");
    assert!(info.starts_with("info depth 5 ") && info.contains(" nodes 200000 "), "{info}");
    assert!(with_quit.iter().any(|l| l == "info string stop=nodes"));
    assert!(with_quit.iter().any(|l| l == "Nodes searched: 4865609"), "{with_quit:?}");
    assert_eq!(with_quit.last().map(String::as_str), Some("status ongoing"));
    // The same script ended by end of file gives the same output, and so
    // does every further run.
    assert_eq!(with_quit, run_script(body.as_bytes()));
    for _ in 0..5 {
        assert_eq!(with_quit, run_script(format!("{body}quit\n").as_bytes()));
    }
}

#[test]
fn after_the_input_has_ended_endless_commands_are_cut_by_node_count() {
    // Regression: after end of file `go depth 60` and `perft 10` ran for
    // ever (nobody can send `stop` any more).
    for tail in ["", "quit\n"] {
        let script = format!("position startpos\ngo depth 60\nfen\n{tail}");
        let out = run_script(script.as_bytes());
        let best = out.iter().position(|l| is_bestmove(l)).expect("bestmove");
        assert!(out[best - 1].contains(" nodes 1048576 "), "{:?}", out[best - 1]);
        assert!(out
            .iter()
            .any(|l| l == "info string input ended: search limited to 1048576 nodes"));
        assert!(out[best + 1].starts_with("fen "));
        // A node count, not a time limit: every run prints the same.
        assert_eq!(out, run_script(script.as_bytes()), "tail {tail:?}");
    }
    // An infinite search is cut the same way; a search within the bound
    // (here by its own node limit) is never touched.
    let out = run_script(b"go infinite\ngo nodes 1048576\ngo nodes 1048577\n");
    let infos: Vec<&String> = out
        .iter()
        .enumerate()
        .filter(|(i, _)| out.get(i + 1).map(|l| is_bestmove(l)).unwrap_or(false))
        .map(|(_, l)| l)
        .collect();
    assert_eq!(infos.len(), 3, "{out:?}");
    assert!(infos.iter().all(|l| l.contains(" nodes 1048576 ")), "{infos:?}");
    let stops: Vec<&String> = out.iter().filter(|l| l.starts_with("info string stop=")).collect();
    assert_eq!(stops, ["info string stop=stop", "info string stop=nodes", "info string stop=stop"]);

    // perft: the bound after a plain end of file lets the deepest listed
    // test depth through (Kiwipete depth 5), the smaller one after `quit`
    // does not; perft 10 is cut either way.
    let kiwi = "position fen r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1\n";
    let out = run_script(format!("{kiwi}perft 5\nposition startpos\nperft 10\n").as_bytes());
    assert!(out.iter().any(|l| l == "Nodes searched: 193690690"), "{:?}", out.last());
    assert_eq!(
        out.last().map(String::as_str),
        Some("info string perft aborted: input ended (limit 268435456 nodes after the end of input)")
    );
    let out = run_script(format!("{kiwi}perft 5\nperft 4\nquit\n").as_bytes());
    assert_eq!(
        out.first().map(String::as_str),
        Some("info string perft aborted: input ended (limit 67108864 nodes after quit)")
    );
    assert_eq!(out.last().map(String::as_str), Some("Nodes searched: 4085603"));
}

#[test]
fn quit_ends_long_bounded_searches_promptly() {
    for cmd in ["go depth 60", "go nodes 100000000000", "go movetime 3600000", "perft 10"] {
        let mut p = Proc::spawn();
        p.send(cmd);
        thread::sleep(Duration::from_millis(50));
        let sent = Instant::now();
        p.send("quit");
        assert!(p.wait_exit().success(), "{cmd}");
        assert!(sent.elapsed() < Duration::from_secs(5), "{cmd}: {:?}", sent.elapsed());
    }
}

#[test]
fn stop_cancels_only_the_search_it_was_sent_for() {
    // Regression: a `stop` cancelled every earlier go/perft still in the
    // queue, so the first search here answered with 0 nodes.
    let mut p = Proc::spawn();
    p.write(
        b"position startpos\ngo nodes 300000\nperft 4\n\
          position startpos moves e2e4\ngo infinite\nstop\n",
    );
    let first = p.read_until(is_bestmove);
    assert!(first[first.len() - 2].contains(" nodes 300000 "), "{first:?}");
    assert!(first.iter().any(|l| l == "info string stop=nodes"));
    let perft = p.read_until(|l| l.starts_with("Nodes searched") || l.contains("aborted"));
    assert_eq!(perft.last().map(String::as_str), Some("Nodes searched: 197281"));
    let second = p.read_until(is_bestmove);
    assert!(second.iter().any(|l| l == "info string stop=stop"), "{second:?}");
    // A stop with nothing running is harmless, and the next search is not
    // affected by the earlier one.
    p.send("stop");
    p.send("go nodes 5000");
    let third = p.read_until(is_bestmove);
    assert!(third[third.len() - 2].contains(" nodes 5000 "), "{third:?}");
    p.send("quit");
    assert!(p.wait_exit().success());
}

#[test]
fn a_go_without_a_usable_limit_answers_by_itself() {
    // Regression: these searched until `stop` (NodeClock: outside any node
    // budget; wall clock: until the flag fell).
    let mut p = Proc::spawn();
    p.send("setoption name NodeClock value true");
    for cmd in ["go movetime 50", "go btime 5000 binc 10", "go", "go winc 10 movestogo 3"] {
        p.send(cmd);
        let out = p.read_until(is_bestmove);
        assert!(
            out.iter().any(|l| l.starts_with("info string go: no node budget")),
            "{cmd}: {out:?}"
        );
        assert!(out[out.len() - 2].contains(" nodes 0 "), "{cmd}: {out:?}");
        assert_eq!(out.last().map(String::len), Some("bestmove e2e4".len()), "{cmd}");
    }
    // Explicit deterministic bounds still work without a clock.
    p.send("go depth 3");
    let out = p.read_until(is_bestmove);
    assert!(out[out.len() - 2].starts_with("info depth 3 "), "{out:?}");
    p.send("go mate 1");
    let out = p.read_until(is_bestmove);
    assert!(out.iter().any(|l| l == "info string go: mate 1 is searched as depth 2"));
    assert!(out[out.len() - 2].starts_with("info depth 2 "), "{out:?}");

    p.send("setoption name NodeClock value false");
    for cmd in ["go btime 1000 binc 10", "go btime 1000 movestogo 10", "go winc 500"] {
        let sent = Instant::now();
        p.send(cmd);
        let out = p.read_until(is_bestmove);
        assert!(sent.elapsed() < Duration::from_secs(5), "{cmd}");
        assert!(
            out.iter().any(|l| l.starts_with("info string go: no clock for the side to move")),
            "{cmd}: {out:?}"
        );
    }
    p.send("go mate 2");
    let out = p.read_until(is_bestmove);
    assert!(out[out.len() - 2].starts_with("info depth 4 "), "{out:?}");
    // A go without any limit stays the UCI "search until stop".
    p.send("go");
    assert!(p.next_line(Duration::from_millis(50)).is_some());
    thread::sleep(Duration::from_millis(100));
    p.send("stop");
    let out = p.read_until(is_bestmove);
    assert!(out.iter().any(|l| l == "info string stop=stop"), "{out:?}");
    p.send("quit");
    assert!(p.wait_exit().success());
}

#[test]
fn a_closed_output_ends_everything() {
    // The reader of our output is gone: nothing may keep running, whatever
    // was asked for, and the process leaves as soon as its input ends.
    for script in [&b"go infinite\n"[..], b"go depth 60\nperft 10\ngo movetime 3600000\n"] {
        let mut child = Command::new(env!("CARGO_BIN_EXE_cec-engine"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .expect("engine binary starts");
        drop(child.stdout.take());
        let mut stdin = child.stdin.take().expect("stdin pipe");
        stdin.write_all(script).expect("write");
        stdin.flush().expect("flush");
        // Long enough for the first failed write to be noticed.
        thread::sleep(Duration::from_millis(300));
        drop(stdin);
        let deadline = Instant::now() + TIMEOUT;
        let status = loop {
            if let Some(status) = child.try_wait().expect("try_wait") {
                break status;
            }
            if Instant::now() > deadline {
                let _ = child.kill();
                panic!("engine kept running without an output");
            }
            thread::sleep(Duration::from_millis(5));
        };
        assert!(status.success());
        let mut err = String::new();
        use std::io::Read;
        child.stderr.take().expect("stderr").read_to_string(&mut err).expect("read");
        assert_eq!(err, "");
    }
}

#[test]
fn two_processes_give_identical_output() {
    let script = b"setoption name NodeClock value true\n\
        setoption name Seed value 123\n\
        position startpos moves d2d4 g8f6 c2c4 e7e6\n\
        go wtime 600000 btime 600000 winc 4000 binc 4000\n\
        position fen r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1\n\
        go nodes 60000\n\
        go depth 4\n\
        d\n\
        perft 3\n";
    let run = || {
        let mut p = Proc::spawn();
        p.write(script);
        p.close_stdin();
        let out = p.read_to_end();
        assert!(p.wait_exit().success());
        strip_volatile(&out)
    };
    let a = run();
    let b = run();
    assert_eq!(a, b);
    assert_eq!(a.iter().filter(|l| is_bestmove(l)).count(), 3);
    // Node clock: 600000/30 + 4000*3/4 = 23000 nodes, exactly.
    assert!(a.iter().any(|l| l.starts_with("info depth") && l.contains(" nodes 23000 ")));
    assert!(a.iter().any(|l| l == "Nodes searched: 97862"));
}

#[test]
fn binary_garbage_and_long_lines_do_not_kill_the_process() {
    let mut p = Proc::spawn();
    // Pseudo-random bytes, including NULs and invalid UTF-8.
    let mut state = 0x1234_5678_9ABC_DEF0u64;
    let mut junk = Vec::with_capacity(200_000);
    for _ in 0..200_000 {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        junk.push((state >> 24) as u8);
    }
    p.write(&junk);
    p.write(b"\n");
    // One line far above the limit, without any newline inside.
    let long = vec![b'x'; 3 * 1024 * 1024];
    p.write(&long);
    p.write(b"\nisready\n");
    let out = p.read_until(|l| l == "readyok");
    assert!(out.iter().any(|l| l == "info string input line too long; ignored"));
    assert!(out.iter().all(|l| !l.contains("internal error")), "internal error reported");
    p.send("position startpos moves e2e4");
    p.send("legal");
    let out = p.read_until(|l| l.starts_with("legal "));
    assert_eq!(out.last().map(|l| l.split(' ').count()), Some(21));
    p.send("quit");
    assert!(p.wait_exit().success());
}

#[test]
fn immediate_end_of_input_exits_cleanly() {
    let mut p = Proc::spawn();
    p.close_stdin();
    assert!(p.read_to_end().is_empty());
    assert!(p.wait_exit().success());
}

/// The screening knobs (`crate::tuning`) exist only in builds with the cargo
/// feature `tuning`; a league build neither lists nor accepts `Tune`, and
/// a screening build without a knob set plays like a league build.
#[test]
fn tune_option_exists_only_in_screening_builds() {
    let search = |tune: &str| {
        let script = format!(
            "setoption name Profile value {{\"family\":\"mcts\",\"abilities\":{{\"opening\":1}}}}\n{tune}\
             position fen r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11\ngo nodes 3000\nquit\n"
        );
        run_script(script.as_bytes()).into_iter().filter(|l| l.starts_with("info") || is_bestmove(l)).collect::<Vec<_>>()
    };
    let listing = run_script(b"uci\nsetoption name Tune value mcts.mix=300\nisready\nquit\n");
    let plain = search("");
    if cfg!(feature = "tuning") {
        assert!(listing.iter().any(|l| l == "option name Tune type string default <empty>"), "{listing:?}");
        assert!(listing.iter().any(|l| l == "info string tune mcts.mix=300"), "{listing:?}");
        // A bad setting is refused as a whole.
        let bad = run_script(b"setoption name Tune value mcts.mix=300 mcts.mix=1\nisready\nquit\n");
        assert!(bad.iter().any(|l| l.starts_with("info string setoption Tune: mcts.mix")), "{bad:?}");
        let mut defaults = search("setoption name Tune value default\n");
        assert_eq!(defaults.remove(0), "info string tune default");
        assert_eq!(defaults, plain);
        let mut tuned = search("setoption name Tune value mcts.cpuct=100000\n");
        assert_eq!(tuned.remove(0), "info string tune mcts.cpuct=100000");
        assert_ne!(tuned, plain, "the knob changes nothing");
        // Later options do not undo the knobs; Tune default undoes them.
        let after = search("setoption name Tune value mcts.cpuct=100000\nsetoption name Hash value 16\n");
        assert_eq!(after[1..], tuned[..]);
    } else {
        assert!(!listing.iter().any(|l| l.contains("Tune type")), "{listing:?}");
        assert!(listing.iter().any(|l| l == "info string unknown option: Tune"), "{listing:?}");
    }
}
