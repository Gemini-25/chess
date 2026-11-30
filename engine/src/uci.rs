//! UCI front end (shared by every family) plus the league extensions.
//!
//! Threading model: the main thread only reads stdin and forwards complete
//! lines to one worker thread, which owns the `Engine` and executes commands
//! strictly in input order (searches included, so the search itself is
//! single-threaded). Every input line gets a sequence number.
//!
//! `stop` is recorded by the reader the moment it is read and is addressed
//! to exactly one command: the latest `go`/`perft` line read before it, if
//! that command has not finished yet. This is free of races and follows the
//! input order: a `stop` can neither be missed by the search it was sent
//! for, nor cancel a search that is sent later, nor cancel an earlier one
//! that is still waiting in the queue.
//!
//! `isready` is normally answered by the worker, in input order, so it can
//! be used as a synchronisation barrier. Only while a `go`/`perft` is pending
//! or running does the reader answer it directly (UCI requires an immediate
//! `readyok` during a search); the busy state ends just before the final
//! line of that command is written.
//!
//! End of input: `quit` and end of file both end the input, and neither
//! throws away what was read before: those commands are still executed in
//! order, so a piped script gives the same answers with or without a final
//! `quit`. From that moment on nobody can send `stop` any more, so the
//! engine bounds the remaining work itself, by node counts and never by
//! wall time (the same script therefore prints the same output every run):
//! * a search that could use more than `SEARCH_NODES_AFTER_INPUT_END` nodes
//!   is cut at that count (a search with a smaller node limit is never
//!   touched, so node-budget games are unaffected);
//! * a perft is aborted once it has counted `PERFT_NODES_AFTER_QUIT` leaf
//!   nodes after `quit` (which asks the engine to leave soon), or
//!   `PERFT_NODES_AFTER_EOF` after a plain end of file (enough for every
//!   depth of the standard perft suite that the test suite uses).
//!
//! A failed write to the output means nobody is listening: everything stops
//! at once and the worker ends.
//!
//! Extensions (one reply line starting with the keyword, except `d`/`perft`):
//! `d`, `fen`, `legal`, `status`, `san`, `perft N` / `go perft N`, `eval`.
//! `eval trace` prints several `trace ...` lines before its `eval` line.

use std::cell::Cell;
use std::io::{BufRead, Write};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicU8, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use crate::family::{
    self, EngineOptions, Family, Score, SearchInfo, SearchMonitor, SearchRequest, SearchResult,
    BASE_BUDGET_MAX, BASE_BUDGET_MIN, DEFAULT_BASE_BUDGET,
};
use crate::limits::{plan_go_with, GoParams, MAX_CLOCK_VALUE};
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

/// Node bound for a search that is still running or queued when the input
/// has ended (end of file or `quit`); see the module documentation.
pub const SEARCH_NODES_AFTER_INPUT_END: u64 = 1 << 20;

/// Leaf-node bound for a perft that is still running or queued when `quit`
/// has been read; see the module documentation.
pub const PERFT_NODES_AFTER_QUIT: u64 = 1 << 26;

/// Leaf-node bound for a perft that is still running or queued when the
/// input has reached its end without `quit`.
pub const PERFT_NODES_AFTER_EOF: u64 = 1 << 28;

/// Whether, and how, the input has ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InputEnd {
    /// More input may come.
    Open,
    /// End of file without `quit`.
    Eof,
    /// `quit` was read.
    Quit,
}

/// State shared between the stdin reader and the worker thread.
#[derive(Default)]
pub struct Shared {
    /// Sequence number of the latest `go`/`perft` line read (0 = none).
    latest_job: AtomicU64,
    /// Sequence number of the last line the worker finished.
    done_seq: AtomicU64,
    /// `go`/`perft` lines a `stop` was addressed to and that are not
    /// finished yet (sequence numbers; at most a handful).
    stopped: Mutex<Vec<u64>>,
    /// Length of `stopped`, so that a search can poll without locking.
    stopped_len: AtomicUsize,
    /// How the input has ended (an `InputEnd` as a number; 0 = still open).
    input_end: AtomicU8,
    /// Set when a write to the output failed.
    output_lost: AtomicBool,
}

impl Shared {
    pub fn new() -> Shared {
        Shared::default()
    }

    fn stopped_jobs(&self) -> MutexGuard<'_, Vec<u64>> {
        match self.stopped.lock() {
            Ok(guard) => guard,
            Err(poisoned) => poisoned.into_inner(),
        }
    }

    /// Reader: input line `seq` is a `go` or `perft` command.
    pub fn note_job(&self, seq: u64) {
        self.latest_job.fetch_max(seq, Ordering::SeqCst);
    }

    /// Reader: a `stop` line was read. It is addressed to the latest
    /// `go`/`perft` read so far, unless that command has already finished
    /// (then there is nothing to stop).
    pub fn request_stop(&self) {
        let mut stopped = self.stopped_jobs();
        let job = self.latest_job.load(Ordering::SeqCst);
        if job > self.done_seq.load(Ordering::SeqCst) && !stopped.contains(&job) {
            stopped.push(job);
            self.stopped_len.store(stopped.len(), Ordering::SeqCst);
        }
    }

    /// Was a `stop` addressed to the `go`/`perft` at input line `seq`?
    pub fn stop_requested_for(&self, seq: u64) -> bool {
        if self.stopped_len.load(Ordering::Relaxed) == 0 {
            return false;
        }
        self.stopped_jobs().contains(&seq)
    }

    /// Reader: the input has ended, by `quit` or by end of file. Only the
    /// first call counts.
    pub fn end_input(&self, how: InputEnd) {
        let code = match how {
            InputEnd::Open => return,
            InputEnd::Eof => 1,
            InputEnd::Quit => 2,
        };
        let _ = self.input_end.compare_exchange(0, code, Ordering::SeqCst, Ordering::SeqCst);
    }

    pub fn input_end(&self) -> InputEnd {
        match self.input_end.load(Ordering::Relaxed) {
            0 => InputEnd::Open,
            1 => InputEnd::Eof,
            _ => InputEnd::Quit,
        }
    }

    pub fn input_ended(&self) -> bool {
        self.input_end() != InputEnd::Open
    }

    /// A write to the output failed: nobody can read the answers any more.
    pub fn lose_output(&self) {
        self.output_lost.store(true, Ordering::SeqCst);
    }

    pub fn output_lost(&self) -> bool {
        self.output_lost.load(Ordering::Relaxed)
    }

    /// Marks input line `seq` as finished. For `go`/`perft` this is called
    /// BEFORE the final output line (`bestmove`, `Nodes searched`) is
    /// written: whoever reacts to that line with `isready` must get the
    /// answer from the worker, in input order, and not from the reader's
    /// "engine is busy" shortcut.
    pub fn mark_finished(&self, seq: u64) {
        // Under the lock, so that a concurrent `request_stop` either sees
        // the command as finished or has its entry removed right here.
        let mut stopped = self.stopped_jobs();
        let done = self.done_seq.fetch_max(seq, Ordering::SeqCst).max(seq);
        stopped.retain(|&job| job > done);
        self.stopped_len.store(stopped.len(), Ordering::SeqCst);
    }

    /// Sequence number of the last finished input line.
    pub fn finished_seq(&self) -> u64 {
        self.done_seq.load(Ordering::SeqCst)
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

/// Writes one line and flushes. Returns false when the output is gone
/// (closed pipe); the caller reports that with `Shared::lose_output`.
#[must_use]
fn write_line(out: &mut dyn Write, line: &str) -> bool {
    let mut buf = String::with_capacity(line.len() + 1);
    buf.push_str(line);
    buf.push('\n');
    out.write_all(buf.as_bytes()).is_ok() && out.flush().is_ok()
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
    /// The search's own node limit (`u64::MAX` when it has none).
    node_limit: u64,
    start: Instant,
    /// Set when the search was cut because the input had ended.
    cut_after_input_end: Cell<bool>,
}

impl SearchMonitor for UciMonitor<'_> {
    fn should_stop(&self, nodes: u64) -> bool {
        if self.shared.stop_requested_for(self.seq) || self.shared.output_lost() {
            return true;
        }
        // A search whose own node limit is within the bound is left alone:
        // it ends by itself, at the same node as with the input still open.
        if self.node_limit > SEARCH_NODES_AFTER_INPUT_END
            && nodes >= SEARCH_NODES_AFTER_INPUT_END
            && self.shared.input_ended()
        {
            self.cut_after_input_end.set(true);
            return true;
        }
        false
    }

    fn on_info(&mut self, info: &SearchInfo) {
        let line = format_info(info.depth, info.score, info.nodes, self.start.elapsed(), &info.pv);
        if !write_line(self.out, &line) {
            self.shared.lose_output();
        }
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
        if !write_line(&mut *self.out, line) {
            self.shared.lose_output();
        }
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
            "eval" => self.cmd_eval(rest),
            _ => self.say(&format!("info string unknown command: {}", sanitize(line))),
        }
        Flow::Continue
    }

    /// `eval`: one line with the static evaluation of the current position
    /// as the active family sees it (the `baseline` family uses the simple
    /// Milestone 1 evaluator, every other family the full evaluation with
    /// the parameters of the profile).
    ///
    /// `eval trace`: the family's evaluation broken down by group
    /// (`Family::eval_trace`; by default the full evaluation with the
    /// parameters of the profile), as `trace ...` lines, followed by the
    /// `eval` line of that evaluation.
    fn cmd_eval(&mut self, rest: &str) {
        let trace = rest.split_whitespace().next() == Some("trace");
        if trace {
            let (lines, value) = self.family.eval_trace(&self.pos, &self.profile);
            for line in lines {
                self.say(&format!("trace {line}"));
            }
            self.say(&format!("eval {value}"));
            return;
        }
        let value = self.family.static_eval(&self.pos, &self.profile);
        self.say(&format!("eval {value}"));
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
            format!(
                "option name BaseBudget type spin default {DEFAULT_BASE_BUDGET} min {BASE_BUDGET_MIN} max {BASE_BUDGET_MAX}"
            ),
        ];
        for line in lines {
            self.say(&line);
        }
        // Screening builds only (cargo feature `tuning`): the knobs of
        // `crate::tuning`. League builds do not list or accept it.
        #[cfg(feature = "tuning")]
        self.say("option name Tune type string default <empty>");
        self.say("uciok");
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
            "basebudget" => match parse_int(value) {
                Some(v) => {
                    let clamped = v.clamp(BASE_BUDGET_MIN as i64, BASE_BUDGET_MAX as i64);
                    if clamped != v {
                        self.say(&format!("info string BaseBudget clamped to {clamped}"));
                    }
                    self.options.base_budget = clamped as u64;
                }
                None => {
                    self.say("info string setoption BaseBudget: invalid value");
                    return;
                }
            },
            "profile" => match Profile::load(value) {
                Ok(profile) => match family::create(&profile.family) {
                    Some(fam) => {
                        // Values that had to be clamped or replaced.
                        for note in &profile.notes {
                            self.say(&format!("info string profile: {}", sanitize(note)));
                        }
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
            #[cfg(feature = "tuning")]
            "tune" => {
                // The knob list and the state are built from the knob table
                // and numbers only, so they are echoed in full.
                if value == "help" {
                    for line in crate::tuning::help_lines() {
                        self.say(&format!("info string tune {line}"));
                    }
                    return;
                }
                match crate::tuning::apply(value) {
                    Ok(state) => {
                        self.say(&format!("info string tune {state}"));
                        // Families copy some knobs when they are created.
                        if let Some(fam) = family::create(&self.profile.family) {
                            self.family = fam;
                        }
                    }
                    Err(e) => {
                        self.say(&format!("info string setoption Tune: {}", sanitize(&e)));
                        return;
                    }
                }
            }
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
        // Set to the bound that was hit when the perft is cut because the
        // input has ended.
        let cut_after_input_end: Cell<Option<(u64, &str)>> = Cell::new(None);
        let outcome = {
            let shared: &Shared = &self.shared;
            let abort = |counted: u64| {
                if shared.stop_requested_for(seq) || shared.output_lost() {
                    return true;
                }
                let bound = match shared.input_end() {
                    InputEnd::Open => return false,
                    InputEnd::Eof => (PERFT_NODES_AFTER_EOF, "the end of input"),
                    InputEnd::Quit => (PERFT_NODES_AFTER_QUIT, "quit"),
                };
                if counted >= bound.0 {
                    cut_after_input_end.set(Some(bound));
                    return true;
                }
                false
            };
            divide(&mut pos, depth, &abort)
        };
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
            None => match cut_after_input_end.get() {
                Some((limit, after)) => self.say(&format!(
                    "info string perft aborted: input ended (limit {limit} nodes after {after})"
                )),
                None => self.say("info string perft aborted"),
            },
        }
    }

    /// Parses the arguments of `go`. `Err` carries the note for a command
    /// that must be ignored; `Ok` may carry notes about skipped tokens.
    /// `searchmoves`: the family honours `go searchmoves` (otherwise the
    /// move list is skipped with a note).
    fn parse_go(rest: &str, searchmoves: bool) -> Result<(GoParams, Vec<String>), String> {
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
                        _ => go.mate = Some(value),
                    }
                }
                "searchmoves" => {
                    if !searchmoves {
                        notes.push("go: 'searchmoves' is not supported; ignored".to_string());
                    }
                    // The move list that follows: every token that looks
                    // like a move (checked against the position later).
                    let mut list = Vec::new();
                    while let Some(t) = tokens.get(i + 1).filter(|t| {
                        t.len() >= 4 && crate::types::parse_square(t.get(0..2).unwrap_or("")).is_some()
                    }) {
                        list.push(t.to_string());
                        i += 1;
                    }
                    if searchmoves {
                        go.searchmoves.get_or_insert_with(Vec::new).extend(list);
                    }
                }
                _ => notes.push(format!("go: ignored token {}", sanitize(tok))),
            }
            i += 1;
        }
        Ok((go, notes))
    }

    fn cmd_go(&mut self, seq: u64, rest: &str) {
        let (go, notes) = match Engine::parse_go(rest, self.family.supports_searchmoves()) {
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
        let plan = {
            // The per-move node allowance under the node clock is the
            // business of the family (the baseline keeps the Milestone 1
            // rule, the league families follow the budget habit).
            let family = &self.family;
            let profile = &self.profile;
            let allowance = |remaining: i64, increment: i64| {
                family.node_allowance(profile, remaining, increment)
            };
            plan_go_with(&go, self.pos.side_to_move(), self.options.node_clock, &allowance)
        };
        for note in &plan.notes {
            self.say(&format!("info string {note}"));
        }
        let mut limits = plan.limits;
        let legal = self.pos.legal_moves();
        if let Some(list) = &go.searchmoves {
            // Only legal moves restrict the root; with none left, nothing
            // is restricted.
            let mut only: Vec<Move> = Vec::new();
            for text in list {
                match self.pos.parse_uci_move(text) {
                    Some(m) => {
                        if !only.contains(&m) {
                            only.push(m);
                        }
                    }
                    None => self.say(&format!(
                        "info string go: searchmoves {} is not legal; ignored",
                        sanitize(text)
                    )),
                }
            }
            if !only.is_empty() {
                limits.searchmoves = Some(only);
            }
        }
        let start = Instant::now();

        let (outcome, cut_after_input_end) = {
            let mut monitor = UciMonitor {
                out: &mut *self.out,
                shared: &self.shared,
                seq,
                node_limit: limits.node_limit.unwrap_or(u64::MAX),
                start,
                cut_after_input_end: Cell::new(false),
            };
            let request = SearchRequest {
                position: &self.pos,
                limits: &limits,
                profile: &self.profile,
                options: &self.options,
            };
            let family = &mut self.family;
            let outcome = catch_unwind(AssertUnwindSafe(|| family.search(&request, &mut monitor)));
            (outcome, monitor.cut_after_input_end.get())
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
        if cut_after_input_end {
            self.say(&format!(
                "info string input ended: search limited to {SEARCH_NODES_AFTER_INPUT_END} nodes"
            ));
        }
        for (key, value) in &result.extras {
            self.say(&format!("info string {}={}", sanitize(key), sanitize(value)));
        }
        // The last info line before bestmove carries the exact node total.
        let summary = format_info(result.depth, result.score, result.nodes, elapsed, &result.pv);
        self.say(&summary);

        if limits.infinite {
            // UCI: in infinite mode the move is only sent after `stop` (or
            // when no `stop` can come any more).
            while !(self.shared.stop_requested_for(seq)
                || self.shared.input_ended()
                || self.shared.output_lost())
            {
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
                if flow == Flow::Quit || worker_shared.output_lost() {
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
                shared.end_input(InputEnd::Eof);
                break;
            }
            LineRead::TooLong => {
                if !write_line(&mut reader_out, "info string input line too long; ignored") {
                    shared.lose_output();
                }
            }
            LineRead::Line(text) => {
                seq += 1;
                match command_word(&text) {
                    Some("stop") => shared.request_stop(),
                    Some("quit") => {
                        // The explicit end of the input: commands read so
                        // far are still executed (see the module docs).
                        shared.end_input(InputEnd::Quit);
                        let _ = tx.send((seq, text));
                        break;
                    }
                    // UCI: `isready` must be answered at once even while
                    // the engine is searching.
                    Some("isready") if busy_seq > shared.finished_seq() => {
                        if !write_line(&mut reader_out, "readyok") {
                            shared.lose_output();
                        }
                        continue;
                    }
                    Some("go") | Some("perft") => {
                        busy_seq = seq;
                        shared.note_job(seq);
                    }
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
