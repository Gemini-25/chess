//! The UCI `eval` extension after the full evaluation was added: the
//! one-line reply is unchanged for the `baseline` family, and `eval trace`
//! prints the full evaluation with the parameters of the profile.

use std::sync::Arc;

use cec_engine::eval::{self, EvalParams, Group, Personality};
use cec_engine::profile::Profile;
use cec_engine::uci::{CaptureBuffer, Engine, Flow, Shared};
use cec_engine::Position;

struct Session {
    engine: Engine,
    out: CaptureBuffer,
    seq: u64,
}

impl Session {
    fn new() -> Session {
        let out = CaptureBuffer::new();
        let shared = Arc::new(Shared::new());
        let engine = Engine::new(Box::new(out.clone()), shared);
        Session { engine, out, seq: 0 }
    }

    fn send(&mut self, line: &str) -> Vec<String> {
        self.seq += 1;
        let flow = self.engine.handle_line(self.seq, line);
        assert_eq!(flow, Flow::Continue);
        self.out.take().lines().map(str::to_string).collect()
    }
}

const FENS: [&str; 4] = [
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9",
    "8/4k3/8/4K3/4P3/8/8/8 b - - 0 1",
    "2r3k1/pp3ppp/2n1b3/3p4/3P4/2PB1N2/P4PPP/R5K1 b - - 4 20",
];

#[test]
fn eval_keeps_its_one_line_reply_for_the_baseline_family() {
    let mut s = Session::new();
    for fen in FENS {
        s.send(&format!("position fen {fen}"));
        let pos = Position::from_fen(fen).unwrap();
        let want = format!("eval {}", eval::simple::evaluate(&pos));
        assert_eq!(s.send("eval"), vec![want.clone()]);
        // Anything but `trace` after the command word is ignored.
        assert_eq!(s.send("eval me"), vec![want.clone()]);
        assert_eq!(s.send("eval   "), vec![want]);
    }
}

#[test]
fn eval_trace_reports_the_full_evaluation() {
    let mut s = Session::new();
    for fen in FENS {
        s.send(&format!("position fen {fen}"));
        let pos = Position::from_fen(fen).unwrap();
        let lines = s.send("eval trace");
        let (last, body) = lines.split_last().unwrap();
        // Default profile: the standard player.
        let standard = EvalParams::standard();
        assert_eq!(*last, format!("eval {}", eval::evaluate(&pos, &standard)));
        assert!(body.iter().all(|l| l.starts_with("trace ")), "{body:?}");
        assert_eq!(body[0], "trace positional 10 endgame 10");
        for g in Group::ALL {
            let prefix = format!("trace group {} ", g.name());
            assert_eq!(body.iter().filter(|l| l.starts_with(&prefix)).count(), 1, "{prefix}");
        }
        assert!(body.iter().any(|l| l.starts_with("trace endgame ")));
        // The same output every time.
        assert_eq!(s.send("eval trace"), lines);
        assert_eq!(s.send("eval trace please"), lines);
    }
}

#[test]
fn eval_trace_follows_the_profile() {
    let mut s = Session::new();
    let profile = r#"{"family":"baseline","abilities":{"positional":20,"endgame":20},"personality":{"aggression":200},"eval_weights":{"mobility":1500}}"#;
    assert!(s.send(&format!("setoption name Profile value {profile}")).is_empty());
    let params = EvalParams::from_profile(&Profile::from_json(profile).unwrap());
    assert_eq!((params.positional(), params.endgame()), (20, 20));
    assert_eq!(params.personality(), &Personality { aggression: 200, ..Personality::NEUTRAL });
    assert_eq!(params.group_weight(Group::Mobility), 1500);
    assert_eq!(params.group_weight(Group::KingAttack), 1500);
    assert_eq!(params.group_weight(Group::KingSafety), 500);
    // The opponent's king terms move the other way.
    assert_eq!(params.opponent_group_weight(Group::KingAttack), 500);
    assert_eq!(params.opponent_group_weight(Group::KingSafety), 1500);
    assert_eq!(params.opponent_group_weight(Group::Mobility), 1500);
    for fen in FENS {
        s.send(&format!("position fen {fen}"));
        let pos = Position::from_fen(fen).unwrap();
        let lines = s.send("eval trace");
        assert_eq!(lines[0], "trace positional 20 endgame 20");
        assert_eq!(lines.last().unwrap(), &format!("eval {}", eval::evaluate(&pos, &params)));
        // The family is still `baseline`, so plain `eval` is the simple one.
        assert_eq!(s.send("eval"), vec![format!("eval {}", eval::simple::evaluate(&pos))]);
    }
    // The exact king-and-pawn ending is visible in the trace.
    s.send("position fen 8/4k3/8/4K3/4P3/8/8/8 w - - 0 1");
    let lines = s.send("eval trace");
    assert!(lines.iter().any(|l| l.starts_with("trace endgame ") && l.ends_with("rules kpk")), "{lines:?}");
    assert_eq!(lines.last().unwrap(), "eval 0");
}
