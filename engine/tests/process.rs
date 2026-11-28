//! Tests that drive the real `cec-engine` executable over pipes: line
//! endings, `stop`/`quit`/end-of-input handling and process-level
//! determinism.

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

const TIMEOUT: Duration = Duration::from_secs(20);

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
