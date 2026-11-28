//! UCI front end (shared by every family) plus the league extensions.
//!
//! Threading model: the main thread only reads stdin and forwards complete
//! lines to one worker thread, which owns the `Engine` and executes commands
//! strictly in input order (searches included, so the search itself is
//! single-threaded). Every input line gets a sequence number. `stop`/`quit`
//! are additionally recorded by the reader the moment they are read, and a
//! running search stops when a stop was read AFTER its own `go` line. This is
//! free of races: a `stop` sent before a `go` can never cancel that `go`, and
//! a `stop` sent after it can never be missed.
//!
//! `isready` is normally answered by the worker, in input order, so it can
//! be used as a synchronisation barrier. Only while a `go`/`perft` is pending
//! or running does the reader answer it directly (UCI requires an immediate
//! `readyok` during a search); the busy state ends just before the final
//! line of that command is written.
//!
//! End of input (stdin closed without `quit`): queued commands still run;
//! searches that are bounded by nodes, depth or time run to completion, only
//! unbounded ones (`go infinite`, plain `go`) are stopped. This makes piping
//! a script into the engine deterministic.
//!
//! Extensions (one reply line starting with the keyword, except `d`/`perft`):
//! `d`, `fen`, `legal`, `status`, `san`, `perft N` / `go perft N`, `eval`.

use std::io::{BufRead, Write};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

use crate::eval::evaluate;
use crate::family::{
    self, EngineOptions, Family, Score, SearchInfo, SearchMonitor, SearchRequest, SearchResult,
};
use crate::limits::{limits_from_go, GoParams, MAX_CLOCK_VALUE};
use crate::perft::{divide, MAX_PERFT_DEPTH};
use crate::position::Position;
use crate::profile::Profile;
use crate::san::line_to_san;
use crate::types::Move;

pub const ENGINE_NAME: &str = "CEC Engine";
pub const ENGINE_VERSION: &str = env!("CARGO_PKG_VERSION");
pub const ENGINE_AUTHOR: &str = "Chess Engine Championship project";

/// Longest accepted input line; longer lines are dropped with a note.
pub const MAX_LINE_BYTES: usize = 1 << 20;

/// Stack of the worker thread (searches recurse; Windows' default main
/// thread stack is only 1 MiB).
const WORKER_STACK_BYTES: usize = 64 << 20;

pub const HASH_DEFAULT: i64 = 16;
pub const HASH_MIN: i64 = 1;
pub const HASH_MAX: i64 = 1024;
pub const DRAW_SCORE_MIN: i64 = -10_000;
pub const DRAW_SCORE_MAX: i64 = 10_000;

/// State shared between the stdin reader and the worker thread.
#[derive(Default)]
pub struct Shared {
    /// Sequence number of the latest `stop`/`quit` line read (0 = none).
    stop_seq: AtomicU64,
    /// Sequence number of the last line the worker finished.
    done_seq: AtomicU64,
    /// Set when stdin reached end of file.
    eof: AtomicBool,
}

impl Shared {
    pub fn new() -> Shared {
        Shared::default()
    }

    /// Records a stop request read at input line `seq`.
    pub fn request_stop(&self, seq: u64) {
        self.stop_seq.fetch_max(seq, Ordering::SeqCst);
    }

    pub fn signal_eof(&self) {
        self.eof.store(true, Ordering::SeqCst);
    }

    /// Marks input line `seq` as finished. For `go`/`perft` this is called
    /// BEFORE the final output line (`bestmove`, `Nodes searched`) is
    /// written: whoever reacts to that line with `isready` must get the
    /// answer from the worker, in input order, and not from the reader's
    /// "engine is busy" shortcut.
    pub fn mark_finished(&self, seq: u64) {
        self.done_seq.fetch_max(seq, Ordering::SeqCst);
    }

    /// Sequence number of the last finished input line.
    pub fn finished_seq(&self) -> u64 {
        self.done_seq.load(Ordering::SeqCst)
    }

    /// Was a stop read after input line `seq`?
    pub fn stop_requested_after(&self, seq: u64) -> bool {
        self.stop_seq.load(Ordering::Relaxed) > seq
    }

    pub fn eof(&self) -> bool {
        self.eof.load(Ordering::Relaxed)
    }
}

/// What the caller of `Engine::handle_line` should do next.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Flow {
    Continue,
    Quit,
}

/// In-memory output sink, handy for tests: clones share one buffer.
#[derive(Clone, Default)]
pub struct CaptureBuffer(Arc<Mutex<Vec<u8>>>);

impl CaptureBuffer {
    pub fn new() -> CaptureBuffer {
        CaptureBuffer::default()
    }

    /// Returns everything written so far and empties the buffer.
    pub fn take(&self) -> String {
        let mut guard = match self.0.lock() {
            Ok(g) => g,
            Err(poisoned) => poisoned.into_inner(),
        };
        let bytes = std::mem::take(&mut *guard);
        String::from_utf8_lossy(&bytes).into_owned()
    }
}

impl Write for CaptureBuffer {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        let mut guard = match self.0.lock() {
            Ok(g) => g,
            Err(poisoned) => poisoned.into_inner(),
        };
        guard.extend_from_slice(buf);
        Ok(buf.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// Writes one line and flushes. Output errors (closed pipe) are ignored: the
/// engine then simply runs until its input ends.
fn write_line(out: &mut dyn Write, line: &str) {
    let mut buf = String::with_capacity(line.len() + 1);
    buf.push_str(line);
    buf.push('\n');
    let _ = out.write_all(buf.as_bytes());
    let _ = out.flush();
}

/// Makes arbitrary input safe to echo in an `info string` line.
fn sanitize(s: &str) -> String {
    let mut out: String = s
        .chars()
        .take(80)
        .map(|c| if c.is_ascii_graphic() || c == ' ' { c } else { '?' })
        .collect();
    if s.chars().count() > 80 {
        out.push_str("...");
    }
    out
}

/// Strips surrounding whitespace and a UTF-8 byte order mark (some Windows
/// tools put one at the start of piped input).
fn clean_line(raw: &str) -> &str {
    raw.trim().trim_start_matches('\u{feff}').trim_start()
}

/// The command word of an input line (its first token), if any.
pub fn command_word(raw: &str) -> Option<&str> {
    clean_line(raw).split_whitespace().next()
}

/// Parses a decimal integer (optional sign), saturating at
/// `±MAX_CLOCK_VALUE`. `None` for anything that is not a plain integer.
fn parse_int(s: &str) -> Option<i64> {
    let (negative, digits) = match s.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, s.strip_prefix('+').unwrap_or(s)),
    };
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let mut value: i64 = 0;
    for b in digits.bytes() {
        value = (value * 10 + (b - b'0') as i64).min(MAX_CLOCK_VALUE);
    }
    Some(if negative { -value } else { value })
}

fn panic_text(payload: &(dyn std::any::Any + Send)) -> String {
    if let Some(s) = payload.downcast_ref::<&str>() {
        sanitize(s)
    } else if let Some(s) = payload.downcast_ref::<String>() {
        sanitize(s)
    } else {
        "unknown panic".to_string()
    }
}

fn format_info(depth: u32, score: Score, nodes: u64, elapsed: Duration, pv: &[Move]) -> String {
    let nps = ((nodes as u128) * 1_000_000)
        .checked_div(elapsed.as_micros())
        .unwrap_or(0);
    let mut line = format!(
        "info depth {} score {} nodes {} nps {} time {}",
        depth,
        score.to_uci(),
        nodes,
        nps,
        elapsed.as_millis()
    );
    if !pv.is_empty() {
        line.push_str(" pv");
        for m in pv {
            line.push(' ');
            line.push_str(&m.to_uci());
        }
    }
    line
}

/// Connects a running search to the UCI output and the stop machinery.
struct UciMonitor<'a> {
    out: &'a mut dyn Write,
    shared: &'a Shared,
    seq: u64,
    unbounded: bool,
    start: Instant,
}

impl SearchMonitor for UciMonitor<'_> {
    fn should_stop(&self) -> bool {
        self.shared.stop_requested_after(self.seq) || (self.unbounded && self.shared.eof())
    }

    fn on_info(&mut self, info: &SearchInfo) {
        let line = format_info(info.depth, info.score, info.nodes, self.start.elapsed(), &info.pv);
        write_line(self.out, &line);
    }
}

/// The UCI engine: options, profile, family and the current game.
pub struct Engine {
    out: Box<dyn Write + Send>,
    shared: Arc<Shared>,
    options: EngineOptions,
    profile: Profile,
    family: Box<dyn Family>,
    /// Base position of the last `position` command.
    base: Position,
    /// Moves applied to `base` by the last `position` command.
    moves: Vec<Move>,
    /// `base` after `moves` (carries the history for repetition detection).
    pos: Position,
    /// True while a `go` has been accepted but its `bestmove` not yet sent.
    awaiting_bestmove: bool,
}

impl Engine {
    pub fn new(out: Box<dyn Write + Send>, shared: Arc<Shared>) -> Engine {
        let profile = Profile::default();
        let base = Position::startpos();
        Engine {
            out,
            shared,
            options: EngineOptions::default(),
            family: Box::new(family::baseline::Baseline::new()),
            profile,
            pos: base.clone(),
            base,
            moves: Vec::new(),
            awaiting_bestmove: false,
        }
    }

    pub fn options(&self) -> &EngineOptions {
        &self.options
    }

    pub fn profile(&self) -> &Profile {
        &self.profile
    }

    pub fn position(&self) -> &Position {
        &self.pos
    }

    /// Name of the active family.
    pub fn family_name(&self) -> &'static str {
        self.family.name()
    }

    /// Replaces the active family object (tests inject instrumented or
    /// deliberately broken families through this).
    pub fn set_family(&mut self, family: Box<dyn Family>) {
        self.family = family;
    }

    fn say(&mut self, line: &str) {
        write_line(&mut *self.out, line);
    }

    /// Executes one input line. `seq` is the line's sequence number (strictly
    /// increasing). Never panics: an internal panic is reported as
    /// `info string internal error ...` and the engine keeps running.
    pub fn handle_line(&mut self, seq: u64, line: &str) -> Flow {
        match catch_unwind(AssertUnwindSafe(|| self.dispatch(seq, line))) {
            Ok(flow) => flow,
            Err(payload) => {
                let text = panic_text(payload.as_ref());
                self.say(&format!("info string internal error: {text}"));
                if catch_unwind(AssertUnwindSafe(|| self.recover())).is_err() {
                    self.say("info string internal error: recovery failed");
                }
                if self.awaiting_bestmove {
                    // The panic hit a `go` outside the family's search: the
                    // client still waits for a move, so give it a legal one.
                    self.awaiting_bestmove = false;
                    let pos = &self.pos;
                    let fallback = catch_unwind(AssertUnwindSafe(|| {
                        pos.legal_moves().as_slice().first().map(|m| m.to_uci())
                    }))
                    .unwrap_or(None);
                    self.shared.mark_finished(seq);
                    self.say(&format!(
                        "bestmove {}",
                        fallback.unwrap_or_else(|| "0000".to_string())
                    ));
                }
                Flow::Continue
            }
        }
    }

    /// Rebuilds the state that a panic may have left half-updated.
    fn recover(&mut self) {
        self.family = family::create(&self.profile.family)
            .unwrap_or_else(|| Box::new(family::baseline::Baseline::new()));
        let mut pos = self.base.clone();
        let mut kept = Vec::with_capacity(self.moves.len());
        for &m in &self.moves {
            if !pos.legal_moves().contains(m) {
                break;
            }
            pos.make_move(m);
            kept.push(m);
        }
        self.moves = kept;
        self.pos = pos;
    }

    fn dispatch(&mut self, seq: u64, raw: &str) -> Flow {
        let line = clean_line(raw);
        let (cmd, rest) = match line.split_once(char::is_whitespace) {
            Some((c, r)) => (c, r.trim()),
            None => (line, ""),
        };
        match cmd {
            "" => {}
            "uci" => self.cmd_uci(),
            "isready" => self.say("readyok"),
            "ucinewgame" => self.family.new_game(),
            "setoption" => self.cmd_setoption(rest),
            "position" => self.cmd_position(rest),
            "go" => self.cmd_go(seq, rest),
            // `stop` is acted upon by the reader; nothing to do when idle.
            "stop" => {}
            "quit" => return Flow::Quit,
            // Accepted for protocol compatibility; no effect.
            "debug" | "ponderhit" | "register" => {}
            "d" => self.cmd_display(),
            "fen" => {
                let fen = self.pos.to_fen();
                self.say(&format!("fen {fen}"));
            }
            "legal" => self.cmd_legal(),
            "status" => {
                let status = self.pos.status();
                self.say(&format!("status {}", status.as_str()));
            }
            "san" => self.cmd_san(),
            "perft" => self.cmd_perft(seq, rest),
            "eval" => {
                let value = evaluate(&self.pos);
                self.say(&format!("eval {value}"));
            }
            _ => self.say(&format!("info string unknown command: {}", sanitize(line))),
        }
        Flow::Continue
    }

    fn cmd_uci(&mut self) {
        let lines = [
            format!("id name {ENGINE_NAME} {ENGINE_VERSION}"),
            format!("id author {ENGINE_AUTHOR}"),
            format!(
                "option name Hash type spin default {HASH_DEFAULT} min {HASH_MIN} max {HASH_MAX}"
            ),
            "option name NodeClock type check default false".to_string(),
            format!(
                "option name DrawScore type spin default 0 min {DRAW_SCORE_MIN} max {DRAW_SCORE_MAX}"
            ),
            "option name Seed type string default 0".to_string(),
            "option name Profile type string default <empty>".to_string(),
            "uciok".to_string(),
        ];
        for line in lines {
            self.say(&line);
        }
    }

    fn cmd_setoption(&mut self, rest: &str) {
        // setoption name <id> [value <x>]; the value is the raw rest of the
        // line so that inline JSON keeps its spacing.
        let tokens: Vec<(usize, &str)> = rest
            .split_whitespace()
            .map(|t| (t.as_ptr() as usize - rest.as_ptr() as usize, t))
            .collect();
        if tokens.first().map(|t| t.1) != Some("name") {
            self.say("info string setoption: expected 'name'");
            return;
        }
        let value_idx = tokens.iter().position(|t| t.1 == "value");
        let name_end = value_idx.unwrap_or(tokens.len());
        let name = tokens
            .get(1..name_end)
            .unwrap_or(&[])
            .iter()
            .map(|t| t.1)
            .collect::<Vec<&str>>()
            .join(" ");
        let value = match value_idx.and_then(|i| tokens.get(i)) {
            Some(&(offset, tok)) => rest.get(offset + tok.len()..).unwrap_or("").trim(),
            None => "",
        };

        match name.to_ascii_lowercase().as_str() {
            "hash" => match parse_int(value) {
                Some(v) => {
                    let clamped = v.clamp(HASH_MIN, HASH_MAX);
                    if clamped != v {
                        self.say(&format!("info string Hash clamped to {clamped}"));
                    }
                    self.options.hash_mb = clamped as u32;
                }
                None => {
                    self.say("info string setoption Hash: invalid value");
                    return;
                }
            },
            "nodeclock" => match value.to_ascii_lowercase().as_str() {
                "true" => self.options.node_clock = true,
                "false" => self.options.node_clock = false,
                _ => {
                    self.say("info string setoption NodeClock: expected true or false");
                    return;
                }
            },
            "drawscore" => match parse_int(value) {
                Some(v) => {
                    let clamped = v.clamp(DRAW_SCORE_MIN, DRAW_SCORE_MAX);
                    if clamped != v {
                        self.say(&format!("info string DrawScore clamped to {clamped}"));
                    }
                    self.options.draw_score = clamped as i32;
                }
                None => {
                    self.say("info string setoption DrawScore: invalid value");
                    return;
                }
            },
            "seed" => {
                let ok = !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit());
                match (ok, value.parse::<u64>()) {
                    (true, Ok(v)) => self.options.seed = v,
                    _ => {
                        self.say("info string setoption Seed: expected an unsigned 64-bit decimal");
                        return;
                    }
                }
            }
            "profile" => match Profile::load(value) {
                Ok(profile) => match family::create(&profile.family) {
                    Some(fam) => {
                        self.family = fam;
                        self.profile = profile;
                    }
                    None => {
                        let msg = format!(
                            "info string profile error: unknown family '{}' (available: {})",
                            sanitize(&profile.family),
                            family::FAMILY_NAMES.join(", ")
                        );
                        self.say(&msg);
                        return;
                    }
                },
                Err(e) => {
                    self.say(&format!("info string profile error: {}", sanitize(&e)));
                    return;
                }
            },
            _ => {
                self.say(&format!("info string unknown option: {}", sanitize(&name)));
                return;
            }
        }
        // Any accepted option change resets the family so that results never
        // depend on what was searched under the old settings.
        self.family.new_game();
    }

    fn cmd_position(&mut self, rest: &str) {
        let tokens: Vec<&str> = rest.split_whitespace().collect();
        let moves_idx = tokens.iter().position(|&t| t == "moves");
        let head = tokens.get(..moves_idx.unwrap_or(tokens.len())).unwrap_or(&[]);
        let base = match head.first() {
            Some(&"startpos") => {
                if let Some(extra) = head.get(1) {
                    self.say(&format!(
                        "info string position: ignored unexpected token {}",
                        sanitize(extra)
                    ));
                }
                Position::startpos()
            }
            Some(&"fen") => {
                let fen = head.get(1..).unwrap_or(&[]).join(" ");
                match Position::from_fen(&fen) {
                    Ok(p) => p,
                    Err(e) => {
                        self.say(&format!("info string invalid fen: {e}"));
                        return;
                    }
                }
            }
            _ => {
                self.say("info string position: expected 'startpos' or 'fen'");
                return;
            }
        };

        let mut pos = base.clone();
        let mut moves = Vec::new();
        if let Some(i) = moves_idx {
            for tok in tokens.get(i + 1..).unwrap_or(&[]) {
                match pos.parse_uci_move(tok) {
                    Some(m) => {
                        pos.make_move(m);
                        moves.push(m);
                    }
                    None => {
                        self.say(&format!("info string illegal move {}", sanitize(tok)));
                        break;
                    }
                }
            }
        }
        self.base = base;
        self.moves = moves;
        self.pos = pos;
    }

    fn cmd_display(&mut self) {
        let text = format!(
            "{}\nfen {}\nkey {:016x}",
            self.pos.diagram(),
            self.pos.to_fen(),
            self.pos.key()
        );
        self.say(&text);
    }

    fn cmd_legal(&mut self) {
        let mut names: Vec<String> = self.pos.legal_moves().iter().map(|m| m.to_uci()).collect();
        names.sort();
        let mut line = String::from("legal");
        for n in &names {
            line.push(' ');
            line.push_str(n);
        }
        self.say(&line);
    }

    fn cmd_san(&mut self) {
        let mut base = self.base.clone();
        let sans = line_to_san(&mut base, &self.moves);
        let mut line = String::from("san");
        for s in &sans {
            line.push(' ');
            line.push_str(s);
        }
        self.say(&line);
    }

    fn cmd_perft(&mut self, seq: u64, rest: &str) {
        match rest.split_whitespace().next().and_then(parse_int) {
            Some(depth) if depth >= 0 => self.run_perft(seq, depth),
            _ => {
                self.shared.mark_finished(seq);
                self.say("info string perft: expected a non-negative depth");
            }
        }
    }

    fn run_perft(&mut self, seq: u64, depth: i64) {
        let depth = if depth > MAX_PERFT_DEPTH as i64 {
            self.say(&format!("info string perft depth capped at {MAX_PERFT_DEPTH}"));
            MAX_PERFT_DEPTH
        } else {
            depth.max(0) as u32
        };
        let mut pos = self.pos.clone();
        let shared = Arc::clone(&self.shared);
        let abort = move || shared.stop_requested_after(seq);
        let outcome = divide(&mut pos, depth, &abort);
        self.shared.mark_finished(seq);
        match outcome {
            Some(rows) => {
                let mut total: u64 = if depth == 0 { 1 } else { 0 };
                let mut text = String::new();
                for (m, n) in &rows {
                    total += n;
                    text.push_str(&format!("{}: {}\n", m.to_uci(), n));
                }
                text.push_str(&format!("\nNodes searched: {total}"));
                self.say(&text);
            }
            None => self.say("info string perft aborted"),
        }
    }

    /// Parses the arguments of `go`. `Err` carries the note for a command
    /// that must be ignored; `Ok` may carry notes about skipped tokens.
    fn parse_go(rest: &str) -> Result<(GoParams, Vec<String>), String> {
        let tokens: Vec<&str> = rest.split_whitespace().collect();
        let mut go = GoParams::default();
        let mut notes = Vec::new();
        let mut i = 0;
        while i < tokens.len() {
            let tok = tokens[i];
            match tok {
                "infinite" => go.infinite = true,
                // Pondering is not offered; the token alone is harmless.
                "ponder" => {}
                "wtime" | "btime" | "winc" | "binc" | "movestogo" | "depth" | "nodes"
                | "movetime" | "perft" | "mate" => {
                    let value = match tokens.get(i + 1).and_then(|v| parse_int(v)) {
                        Some(v) => v,
                        None => {
                            return Err(format!(
                                "go: missing or invalid value for {tok}; command ignored"
                            ))
                        }
                    };
                    i += 1;
                    match tok {
                        "wtime" => go.wtime = Some(value),
                        "btime" => go.btime = Some(value),
                        "winc" => go.winc = Some(value),
                        "binc" => go.binc = Some(value),
                        "movestogo" => go.movestogo = Some(value),
                        "depth" => go.depth = Some(value),
                        "nodes" => go.nodes = Some(value),
                        "movetime" => go.movetime = Some(value),
                        "perft" => go.perft = Some(value),
                        _ => notes.push("go: 'mate' is not supported; ignored".to_string()),
                    }
                }
                "searchmoves" => {
                    notes.push("go: 'searchmoves' is not supported; ignored".to_string());
                    // Skip the move list that follows.
                    while tokens
                        .get(i + 1)
                        .map(|t| t.len() >= 4 && crate::types::parse_square(t.get(0..2).unwrap_or("")).is_some())
                        .unwrap_or(false)
                    {
                        i += 1;
                    }
                }
                _ => notes.push(format!("go: ignored token {}", sanitize(tok))),
            }
            i += 1;
        }
        Ok((go, notes))
    }

    fn cmd_go(&mut self, seq: u64, rest: &str) {
        let (go, notes) = match Engine::parse_go(rest) {
            Ok(parsed) => parsed,
            Err(note) => {
                self.shared.mark_finished(seq);
                self.say(&format!("info string {note}"));
                return;
            }
        };
        for note in &notes {
            self.say(&format!("info string {note}"));
        }
        if let Some(depth) = go.perft {
            if depth < 0 {
                self.shared.mark_finished(seq);
                self.say("info string perft: expected a non-negative depth");
            } else {
                self.run_perft(seq, depth);
            }
            return;
        }

        self.awaiting_bestmove = true;
        let limits = limits_from_go(&go, self.pos.side_to_move(), self.options.node_clock);
        if self.options.node_clock && go.movetime.is_some() {
            self.say("info string go: movetime is ignored while NodeClock is on");
        }
        let unbounded = limits.is_unbounded(go.depth.is_some());
        let legal = self.pos.legal_moves();
        let start = Instant::now();

        let outcome = {
            let mut monitor = UciMonitor {
                out: &mut *self.out,
                shared: &self.shared,
                seq,
                unbounded,
                start,
            };
            let request = SearchRequest {
                position: &self.pos,
                limits: &limits,
                profile: &self.profile,
                options: &self.options,
            };
            let family = &mut self.family;
            catch_unwind(AssertUnwindSafe(|| family.search(&request, &mut monitor)))
        };
        let elapsed = start.elapsed();

        let result: SearchResult = match outcome {
            Ok(result) => result,
            Err(payload) => {
                // A panic inside a family is a bug; degrade to a legal move
                // instead of dying in the middle of a game.
                let text = panic_text(payload.as_ref());
                self.say(&format!("info string internal error during search: {text}"));
                self.recover();
                let fallback = legal.as_slice().first().map(|m| m.to_uci());
                self.shared.mark_finished(seq);
                self.awaiting_bestmove = false;
                self.say(&format!(
                    "bestmove {}",
                    fallback.unwrap_or_else(|| "0000".to_string())
                ));
                return;
            }
        };

        let mut best = result.best_move.filter(|m| legal.contains(*m));
        if best.is_none() && !legal.is_empty() {
            self.say("info string internal error: family returned no legal move; using fallback");
            best = legal.as_slice().first().copied();
        }
        if let Some(cap) = limits.node_limit {
            if result.nodes > cap {
                self.say(&format!(
                    "info string internal error: node limit exceeded ({} > {})",
                    result.nodes, cap
                ));
            }
        }
        for (key, value) in &result.extras {
            self.say(&format!("info string {}={}", sanitize(key), sanitize(value)));
        }
        // The last info line before bestmove carries the exact node total.
        let summary = format_info(result.depth, result.score, result.nodes, elapsed, &result.pv);
        self.say(&summary);

        if limits.infinite {
            // UCI: in infinite mode the move is only sent after `stop`.
            while !(self.shared.stop_requested_after(seq) || self.shared.eof()) {
                std::thread::sleep(Duration::from_millis(1));
            }
        }
        let text = best.map(|m| m.to_uci()).unwrap_or_else(|| "0000".to_string());
        self.shared.mark_finished(seq);
        self.awaiting_bestmove = false;
        self.say(&format!("bestmove {text}"));
    }
}

enum LineRead {
    Line(String),
    TooLong,
    Eof,
}

/// Reads one line (without the terminator) of at most `max` bytes. Invalid
/// UTF-8 is replaced, over-long lines are consumed and reported as such.
fn read_line_limited<R: BufRead>(input: &mut R, max: usize) -> LineRead {
    let mut buf: Vec<u8> = Vec::new();
    let mut too_long = false;
    let mut saw_any = false;
    loop {
        let (done, used) = {
            let available: &[u8] = match input.fill_buf() {
                Ok(bytes) => bytes,
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(_) => &[],
            };
            if available.is_empty() {
                if saw_any {
                    break;
                }
                return LineRead::Eof;
            }
            saw_any = true;
            let (chunk, done, used) = match available.iter().position(|&b| b == b'\n') {
                Some(i) => (&available[..i], true, i + 1),
                None => (available, false, available.len()),
            };
            if !too_long {
                if buf.len() + chunk.len() > max {
                    too_long = true;
                    buf = Vec::new();
                } else {
                    buf.extend_from_slice(chunk);
                }
            }
            (done, used)
        };
        input.consume(used);
        if done {
            break;
        }
    }
    if too_long {
        LineRead::TooLong
    } else {
        LineRead::Line(String::from_utf8_lossy(&buf).into_owned())
    }
}

/// Runs the engine on any input/output pair until `quit` or end of input.
/// The calling thread reads the input; a worker thread executes commands.
/// `make_out` creates output handles (called once per thread).
pub fn run<R, W, F>(mut input: R, make_out: F) -> i32
where
    R: BufRead,
    W: Write + Send + 'static,
    F: Fn() -> W,
{
    let shared = Arc::new(Shared::new());
    let (tx, rx) = mpsc::channel::<(u64, String)>();
    let worker_shared = Arc::clone(&shared);
    let worker_out = make_out();
    let spawned = std::thread::Builder::new()
        .name("engine".to_string())
        .stack_size(WORKER_STACK_BYTES)
        .spawn(move || {
            let mut engine = Engine::new(Box::new(worker_out), Arc::clone(&worker_shared));
            while let Ok((seq, line)) = rx.recv() {
                let flow = engine.handle_line(seq, &line);
                worker_shared.mark_finished(seq);
                if flow == Flow::Quit {
                    break;
                }
            }
        });
    let worker = match spawned {
        Ok(handle) => handle,
        Err(_) => return 1,
    };

    let mut reader_out = make_out();
    let mut seq = 0u64;
    // Sequence number of the last forwarded line that may run for long.
    let mut busy_seq = 0u64;
    loop {
        match read_line_limited(&mut input, MAX_LINE_BYTES) {
            LineRead::Eof => {
                shared.signal_eof();
                break;
            }
            LineRead::TooLong => {
                write_line(&mut reader_out, "info string input line too long; ignored");
            }
            LineRead::Line(text) => {
                seq += 1;
                match command_word(&text) {
                    Some("stop") => shared.request_stop(seq),
                    Some("quit") => {
                        shared.request_stop(seq);
                        let _ = tx.send((seq, text));
                        break;
                    }
                    // UCI: `isready` must be answered at once even while
                    // the engine is searching.
                    Some("isready") if busy_seq > shared.finished_seq() => {
                        write_line(&mut reader_out, "readyok");
                        continue;
                    }
                    Some("go") | Some("perft") => busy_seq = seq,
                    _ => {}
                }
                if tx.send((seq, text)).is_err() {
                    break;
                }
            }
        }
    }
    drop(tx);
    match worker.join() {
        Ok(()) => 0,
        Err(_) => 1,
    }
}

/// Runs the engine on the process's stdin/stdout. Returns the exit code.
pub fn run_stdio() -> i32 {
    let stdin = std::io::stdin();
    run(stdin.lock(), std::io::stdout)
}
