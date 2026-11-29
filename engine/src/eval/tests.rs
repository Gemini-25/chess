//! Unit tests of the full evaluation: the terms of every group, the
//! positional-sense levels, the personality mapping and the twenty endgame
//! rules. The large randomized tests (symmetry over thousands of positions,
//! speed, mating technique) are integration tests in `tests/eval*.rs`.

#[path = "../../tests/support/mirror.rs"]
pub(super) mod mirror;

use super::endgame::{rules_for_level, Rule, SCALE_NORMAL};
use super::*;
use crate::position::Position;

use mirror::mirror_fen;

fn pos(fen: &str) -> Position {
    Position::from_fen(fen).unwrap_or_else(|e| panic!("bad FEN {fen}: {e}"))
}

/// Evaluation from White's point of view.
fn white_eval(fen: &str, params: &EvalParams) -> i32 {
    eval_trace(&pos(fen), params).white
}

/// Full positional knowledge with no endgame rule.
fn no_rules() -> EvalParams {
    EvalParams::full().with_endgame_rules(0)
}

/// Full positional knowledge with exactly one endgame rule.
fn only(rule: Rule) -> EvalParams {
    EvalParams::full().with_endgame_rules(rule.bit())
}

/// Blended value of one group from White's point of view (full knowledge).
fn group_value(fen: &str, group: Group) -> i32 {
    eval_trace(&pos(fen), &no_rules()).groups[group.index()].value
}

fn fired(fen: &str, rule: Rule) -> bool {
    eval_trace(&pos(fen), &only(rule)).endgame.fired & rule.bit() != 0
}

/// A mixed bag of positions used by the generic tests.
const SAMPLE: [&str; 16] = [
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
    "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9",
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "2r3k1/pp3ppp/2n1b3/3p4/3P4/2PB1N2/P4PPP/R5K1 b - - 4 20",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "r2q1rk1/pP1p2pp/Q4n2/bbp1p3/Np6/1B3NBn/pPPP1PPP/R3K2R b KQ - 0 1",
    "4rrk1/pp1n3p/3q2pQ/2p1pb2/2PP4/2P3N1/P2B2PP/4RRK1 b - - 7 19",
    "8/8/4kpp1/3p1b2/p6P/2B5/6P1/6K1 b - - 0 47",
    "3r2k1/5ppp/8/8/8/8/1P3PPP/3R2K1 w - - 12 40",
    "6k1/5p2/6p1/8/7p/8/6PP/6K1 b - - 0 50",
    "r1b2rk1/2q1b1pp/p2ppn2/1p6/3QP3/1BN1B3/PPP3PP/R4RK1 w - - 0 15",
    "2kr3r/ppp2ppp/2n1bn2/2b1p3/4P3/2NP1N2/PPP1BPPP/R1B2RK1 w - - 5 9",
    "8/k7/3p4/p2P1p2/P2P1P2/8/8/K7 w - - 0 1",
    "5rk1/1ppb3p/p1pb4/6q1/3P1p1r/2P1R2P/PP1BQ1P1/5RKN w - - 0 1",
];

// ----- the evaluation as a whole -------------------------------------------

#[test]
fn start_position_is_worth_the_move() {
    let start = Position::startpos();
    // Ladder step 1 does not even know that it is nice to be on move.
    let level1 = EvalParams::new(1, 1, &Personality::NEUTRAL, &GroupWeights::NEUTRAL)
        .with_knowledge(Knowledge::MINIMAL);
    assert_eq!(evaluate(&start, &level1), 0);
    for params in [EvalParams::standard(), EvalParams::full()] {
        let v = evaluate(&start, &params);
        assert!((5..=30).contains(&v), "start position evaluates to {v}");
        let t = eval_trace(&start, &params);
        for g in &t.groups {
            if g.group != Group::Tempo {
                assert_eq!(g.white, g.black, "{:?} differs at the start", g.group);
            }
        }
    }
}

#[test]
fn level_one_is_close_to_the_simple_evaluator() {
    // Ladder step 1 uses the tables of the Milestone 1 evaluator; only
    // the rounding of the king term differs. (No endgame rule, but the full
    // grasp of the endgame half: endgame level 1 would give that up, too.)
    let level1 = EvalParams::new(1, 20, &Personality::NEUTRAL, &GroupWeights::NEUTRAL)
        .with_knowledge(Knowledge::MINIMAL)
        .with_endgame_rules(0);
    for fen in SAMPLE {
        let p = pos(fen);
        let a = evaluate(&p, &level1);
        let b = simple::evaluate(&p);
        assert!((a - b).abs() <= 2, "{fen}: {a} vs {b}");
    }
}

#[test]
fn trace_matches_evaluate() {
    let mut sets = vec![EvalParams::standard(), EvalParams::full()];
    for level in 1..=20u8 {
        sets.push(EvalParams::new(level, 21 - level, &Personality::NEUTRAL, &GroupWeights::NEUTRAL));
    }
    for fen in SAMPLE {
        let p = pos(fen);
        for params in &sets {
            let t = eval_trace(&p, params);
            assert_eq!(t.side_to_move, evaluate(&p, params), "{fen}");
            // The groups add up to the base value except for rounding.
            let sum: i32 = t.groups.iter().map(|g| g.value).sum();
            assert!((sum - t.base).abs() <= NUM_GROUPS as i32, "{fen}: {sum} vs {}", t.base);
            assert!(!t.lines().is_empty());
        }
    }
}

#[test]
fn sample_positions_are_colour_symmetric() {
    let sets = [
        EvalParams::standard(),
        EvalParams::full(),
        EvalParams::new(
            14,
            17,
            &Personality { aggression: 200, materialism: -150, structure: 70, ..Personality::NEUTRAL },
            &GroupWeights::NEUTRAL,
        ),
    ];
    for fen in SAMPLE {
        let m = mirror_fen(fen);
        for params in &sets {
            assert_eq!(evaluate(&pos(fen), params), evaluate(&pos(&m), params), "{fen} / {m}");
        }
    }
}

#[test]
fn every_ladder_step_changes_some_evaluation() {
    let at = |step: u8| {
        EvalParams::new(10, 1, &Personality::NEUTRAL, &GroupWeights::NEUTRAL)
            .with_knowledge(Knowledge::for_level(step))
    };
    for level in 2..=20u8 {
        let lower = at(level - 1);
        let upper = at(level);
        let changed = SAMPLE.iter().filter(|fen| {
            let p = pos(fen);
            evaluate(&p, &lower) != evaluate(&p, &upper)
        });
        assert!(changed.count() >= 2, "level {level} changes too few sample positions");
    }
}

#[test]
fn group_weights_scale_their_group_only() {
    let fen = SAMPLE[5];
    let p = pos(fen);
    let neutral = eval_trace(&p, &no_rules());
    for g in Group::ALL {
        let mut w = GroupWeights::NEUTRAL;
        w.set(g, 0);
        let params = EvalParams::new(20, 1, &Personality::NEUTRAL, &w);
        let t = eval_trace(&p, &params);
        for other in Group::ALL {
            let (a, b) = (&t.groups[other.index()], &neutral.groups[other.index()]);
            assert_eq!((a.white, a.black), (b.white, b.black), "raw values must not change");
            if other == g {
                assert_eq!(a.contribution, Score::ZERO);
            } else {
                assert_eq!(a.contribution, b.contribution);
            }
        }
        let mut w = GroupWeights::NEUTRAL;
        w.set(g, 2000);
        let doubled = eval_trace(&p, &EvalParams::new(20, 1, &Personality::NEUTRAL, &w));
        let c = neutral.groups[g.index()].contribution;
        assert_eq!(doubled.groups[g.index()].contribution, c * 2);
    }
}

#[test]
fn personality_moves_the_right_groups() {
    let fen = SAMPLE[15];
    let p = pos(fen);
    let base = eval_trace(&p, &no_rules());
    // No endgame rule, as in `no_rules()`, and like it with the full grasp
    // of the endgame half (endgame level 1 would give that up as well).
    let with = |personality: Personality| {
        eval_trace(&p, &EvalParams::new(20, 20, &personality, &GroupWeights::NEUTRAL).with_endgame_rules(0))
    };
    let raw = |g: Group| base.groups[g.index()].white - base.groups[g.index()].black;

    // Aggression: the player's own king terms and the opponent's move in
    // opposite directions. White is to move, so without a named player the
    // personality is White's.
    let own = |g: Group| base.groups[g.index()].white;
    let enemy = |g: Group| base.groups[g.index()].black;
    let attacker = with(Personality { aggression: 200, ..Personality::NEUTRAL });
    assert_eq!(
        attacker.groups[Group::KingAttack.index()].contribution,
        own(Group::KingAttack).permille(1500) - enemy(Group::KingAttack).permille(500)
    );
    assert_eq!(
        attacker.groups[Group::KingSafety.index()].contribution,
        own(Group::KingSafety).permille(500) - enemy(Group::KingSafety).permille(1500)
    );
    assert_eq!(attacker.groups[Group::Mobility.index()].contribution, raw(Group::Mobility));
    let timid = with(Personality { aggression: -200, ..Personality::NEUTRAL });
    assert_eq!(
        timid.groups[Group::KingAttack.index()].contribution,
        own(Group::KingAttack).permille(500) - enemy(Group::KingAttack).permille(1500)
    );
    assert_eq!(
        timid.groups[Group::KingSafety.index()].contribution,
        own(Group::KingSafety).permille(1500) - enemy(Group::KingSafety).permille(500)
    );

    let greedy = with(Personality { materialism: 200, ..Personality::NEUTRAL });
    assert_eq!(greedy.groups[Group::Material.index()].contribution, raw(Group::Material).permille(1100));
    assert_eq!(greedy.groups[Group::Mobility.index()].contribution, raw(Group::Mobility).permille(750));
    assert_eq!(greedy.groups[Group::Threats.index()].contribution, raw(Group::Threats));

    let closed = with(Personality { structure: 200, ..Personality::NEUTRAL });
    assert_eq!(closed.groups[Group::PawnStructure.index()].contribution, raw(Group::PawnStructure).permille(1500));
    assert_eq!(closed.groups[Group::Rooks.index()].contribution, raw(Group::Rooks).permille(500));

    // trade, contempt and budget_habit do not change the evaluation.
    let other = with(Personality { trade: 200, contempt: -200, budget_habit: 200, ..Personality::NEUTRAL });
    assert_eq!(other, base);
}

/// Regression (milestone 2 verification): aggression used to scale the king
/// attack of both colours alike, so a cautious player (-2) saw an attack on
/// its own king as half as dangerous as a neutral player did.
#[test]
fn a_cautious_player_fears_the_attack_on_its_own_king() {
    use crate::types::Color;
    // White is to move and under a heavy attack; Black's king is safe.
    let p = pos("2kr3r/ppp2ppp/8/8/7q/5nb1/PPP2PP1/R1BQ1RK1 w - - 0 1");
    let player = |aggression: i32| {
        EvalParams::new(20, 20, &Personality { aggression, ..Personality::NEUTRAL }, &GroupWeights::NEUTRAL)
    };
    let attack = |params: &EvalParams| eval_trace(&p, params).groups[Group::KingAttack.index()];
    let neutral = attack(&player(0));
    assert!(neutral.black.mg > 200 && neutral.white.mg == 0, "{neutral:?}");
    // The defender's view (White, the side to move).
    let timid = attack(&player(-200));
    let bold = attack(&player(200));
    assert_eq!((timid.weight, timid.weight_black), (500, 1500));
    assert_eq!((bold.weight, bold.weight_black), (1500, 500));
    assert!(timid.value < neutral.value && neutral.value < bold.value);
    let (e_timid, e_neutral, e_bold) =
        (evaluate(&p, &player(-200)), evaluate(&p, &player(0)), evaluate(&p, &player(200)));
    assert!(e_timid < e_neutral && e_neutral < e_bold, "{e_timid} {e_neutral} {e_bold}");
    // The attacker's view (Black) of the very same position: an aggressive
    // attacker rates its attack higher than a cautious one does.
    let as_black = |aggression: i32| evaluate(&p, &player(aggression).for_player(Color::Black));
    assert!(as_black(200) < as_black(0) && as_black(0) < as_black(-200));
    // Naming the side to move as the player changes nothing.
    assert_eq!(evaluate(&p, &player(-200).for_player(Color::White)), e_timid);
    // A neutral player is not affected by the colour at all.
    assert_eq!(as_black(0), e_neutral);
}

#[test]
fn a_fixed_player_keeps_the_evaluation_colour_symmetric() {
    use crate::types::Color;
    let params = EvalParams::new(
        17,
        12,
        &Personality { aggression: -170, materialism: 60, structure: -90, ..Personality::NEUTRAL },
        &GroupWeights::NEUTRAL,
    );
    for fen in SAMPLE {
        let m = mirror_fen(fen);
        for player in [Color::White, Color::Black] {
            let here = params.clone().for_player(player);
            let there = params.clone().for_player(player.flip());
            assert_eq!(evaluate(&pos(fen), &here), evaluate(&pos(&m), &there), "{fen} / {m}");
        }
    }
    // Without a named player the personality is the side to move's.
    let fen = SAMPLE[15];
    let stm_default = evaluate(&pos(fen), &params);
    assert_eq!(stm_default, evaluate(&pos(fen), &params.clone().for_player(Color::White)));
    assert_ne!(stm_default, evaluate(&pos(fen), &params.clone().for_player(Color::Black)));
}

#[test]
fn evaluation_stays_inside_the_limit() {
    // Nine queens against a bare king, seen from both sides.
    let params = EvalParams::full();
    let behind = "QQQQQQQQ/Q7/8/8/8/8/8/K6k b - - 0 1";
    let v = evaluate(&pos(behind), &params);
    assert!((-EVAL_LIMIT..-5000).contains(&v), "{v}");
    assert_eq!(evaluate(&pos(&mirror_fen(behind)), &params), v);
    let t = eval_trace(&pos(behind), &params);
    assert!(t.white > 5000 && t.white <= EVAL_LIMIT);
}

// ----- the terms of the groups ---------------------------------------------

#[test]
fn material_knows_the_bishop_pair() {
    let pair = group_value("4k3/pppp4/8/8/8/8/PPPP4/2B1KB2 w - - 0 1", Group::Material);
    let knight = group_value("4k3/pppp4/8/8/8/8/PPPP4/2B1KN2 w - - 0 1", Group::Material);
    // Bishop and knight are worth about the same; the pair adds 30..50.
    assert!(pair - knight >= 30, "{pair} vs {knight}");
    // Two bishops on the same colour are no pair.
    let same = group_value("4k3/pppp4/8/8/8/8/PPPP4/2B1K1B1 w - - 0 1", Group::Material);
    assert!(pair - same >= 30);
}

#[test]
fn material_imbalance_follows_the_pawn_count() {
    // Knights like many pawns, rooks few (level 20 only).
    let full = no_rules();
    let nineteen =
        EvalParams::new(19, 20, &Personality::NEUTRAL, &GroupWeights::NEUTRAL).with_endgame_rules(0);
    let many = "4k3/pppppppp/8/8/8/8/PPPPPPPP/1N2K3 w - - 0 1";
    let few = "4k3/pp6/8/8/8/8/PP6/1N2K3 w - - 0 1";
    let material = |fen: &str, p: &EvalParams| eval_trace(&pos(fen), p).groups[Group::Material.index()].value;
    assert!(material(many, &full) > material(many, &nineteen));
    assert!(material(few, &full) < material(few, &nineteen));
    let rook_many = "4k3/pppppppp/8/8/8/8/PPPPPPPP/R3K3 w - - 0 1";
    let rook_few = "4k3/pp6/8/8/8/8/PP6/R3K3 w - - 0 1";
    assert!(material(rook_many, &full) < material(rook_many, &nineteen));
    assert!(material(rook_few, &full) > material(rook_few, &nineteen));
}

#[test]
fn mobility_prefers_active_pieces() {
    // The same bishop, shut in on c1 or free on the long diagonal.
    let shut = group_value("4k3/8/8/8/8/8/1P1P4/2B1K3 w - - 0 1", Group::Mobility);
    let free = group_value("4k3/8/8/8/8/2B5/1P1P4/4K3 w - - 0 1", Group::Mobility);
    assert!(free > shut + 20, "{free} vs {shut}");
    // A knight in the corner against a knight in the centre.
    let corner = group_value("4k3/8/8/8/8/8/8/N3K3 w - - 0 1", Group::Mobility);
    let centre = group_value("4k3/8/8/8/3N4/8/8/4K3 w - - 0 1", Group::Mobility);
    assert!(centre > corner + 20, "{centre} vs {corner}");
}

#[test]
fn king_safety_values_the_pawn_shelter() {
    let intact = group_value("r4rk1/ppp2ppp/8/8/8/8/PPP2PPP/R4RK1 w - - 0 1", Group::KingSafety);
    assert_eq!(intact, 0, "mirror-image shelters cancel");
    // White's g-pawn is gone, the h-pawn has advanced.
    let broken = group_value("r2q1rk1/ppp2ppp/8/8/7P/8/PPP2P2/R2Q1RK1 w - - 0 1", Group::KingSafety);
    assert!(broken < -20, "{broken}");
    // An enemy pawn storm is seen at the higher level only.
    let storm = "r2q1rk1/ppp2p2/8/8/6pp/8/PPP2PPP/R2Q1RK1 w - - 0 1";
    let calm = "r2q1rk1/ppp2p2/8/6pp/8/8/PPP2PPP/R2Q1RK1 w - - 0 1";
    let level = |n: u8| EvalParams::new(n, 1, &Personality::NEUTRAL, &GroupWeights::NEUTRAL);
    let safety = |fen: &str, p: &EvalParams| {
        let t = eval_trace(&pos(fen), p);
        t.groups[Group::KingSafety.index()].white.mg
    };
    assert_eq!(safety(storm, &level(12)), safety(calm, &level(12)));
    assert!(safety(storm, &level(13)) < safety(calm, &level(13)));
}

#[test]
fn king_safety_counts_the_right_to_castle() {
    // With the right to castle the king is as safe as on g1 (minus a
    // small deduction); without it the open centre counts.
    let with_right = "r3k2r/ppp2ppp/8/8/8/8/PPP2PPP/R3K2R w KQkq - 0 1";
    let without = "r3k2r/ppp2ppp/8/8/8/8/PPP2PPP/R3K2R w kq - 0 1";
    let v = |fen: &str| eval_trace(&pos(fen), &no_rules()).groups[Group::KingSafety.index()].white.mg;
    assert!(v(with_right) > v(without) + 25, "{} vs {}", v(with_right), v(without));
}

#[test]
fn king_attack_needs_attackers() {
    // Queen, rook and knight around the black king.
    let attack = group_value("6k1/5ppp/8/6N1/7Q/8/5PPP/3R2K1 w - - 0 1", Group::KingAttack);
    assert!(attack > 40, "{attack}");
    // A single piece near the king is not an attack.
    let lone = group_value("6k1/5ppp/8/8/7Q/8/5PPP/6K1 w - - 0 1", Group::KingAttack);
    assert_eq!(lone, 0);
    // The same pieces without the queen count much less.
    let no_queen = group_value("6k1/5ppp/8/6N1/7R/8/5PPP/3R2K1 w - - 0 1", Group::KingAttack);
    assert!(no_queen < attack);
}

#[test]
fn pawn_structure_penalises_weaknesses() {
    let healthy = "4k3/pppp4/8/8/8/8/PPPP4/4K3 w - - 0 1";
    // Doubled and isolated white pawns against a healthy black chain.
    let doubled = "4k3/pppp4/8/8/8/1P6/1P1P4/4K3 w - - 0 1";
    assert!(group_value(doubled, Group::PawnStructure) < group_value(healthy, Group::PawnStructure) - 30);
    // A backward pawn on a half-open file.
    let backward = "4k3/8/8/2p5/2P1P3/3P4/8/4K3 b - - 0 1";
    let t = eval_trace(&pos(backward), &no_rules());
    let twelve = EvalParams::new(11, 1, &Personality::NEUTRAL, &GroupWeights::NEUTRAL);
    let before = eval_trace(&pos(backward), &twelve);
    assert_ne!(
        t.groups[Group::PawnStructure.index()].white,
        before.groups[Group::PawnStructure.index()].white
    );
    // Connected pawns are better than the same pawns apart.
    let together = "4k3/8/8/8/3PP3/8/8/4K3 w - - 0 1";
    let apart = "4k3/8/8/8/1P4P1/8/8/4K3 w - - 0 1";
    assert!(group_value(together, Group::PawnStructure) > group_value(apart, Group::PawnStructure) + 20);
}

#[test]
fn passed_pawns_grow_with_their_rank() {
    let on = |sq: &str| {
        let fen = match sq {
            "e4" => "4k3/8/8/8/4P3/8/8/4K3 w - - 0 1",
            "e6" => "4k3/8/4P3/8/8/8/8/4K3 w - - 0 1",
            _ => unreachable!(),
        };
        group_value(fen, Group::PassedPawns)
    };
    assert!(on("e4") > 10);
    assert!(on("e6") > on("e4") + 20, "{} vs {}", on("e6"), on("e4"));
    // Not passed: an enemy pawn stands on the next file in front of it.
    assert_eq!(group_value("4k3/3p4/8/8/4P3/8/8/4K3 w - - 0 1", Group::PassedPawns)
        - group_value("4k3/3p4/8/8/8/4P3/8/4K3 w - - 0 1", Group::PassedPawns), 0);
    // A blockaded passed pawn is worth less than a free one.
    let free = group_value("4k3/8/8/4P3/8/8/8/4K2n w - - 0 1", Group::PassedPawns);
    let blocked = group_value("4k3/8/4n3/4P3/8/8/8/4K3 w - - 0 1", Group::PassedPawns);
    assert!(free > blocked + 15, "{free} vs {blocked}");
}

#[test]
fn rooks_like_open_files_and_the_seventh_rank() {
    let closed = group_value("4k3/p7/8/8/8/8/P7/R3K3 w - - 0 1", Group::Rooks);
    let half = group_value("4k3/p7/8/8/8/8/1P6/R3K3 w - - 0 1", Group::Rooks);
    let open = group_value("4k3/1p6/8/8/8/8/1P6/R3K3 w - - 0 1", Group::Rooks);
    assert!(half > closed && open > half, "{closed} {half} {open}");
    let seventh = group_value("6k1/R4ppp/8/8/8/8/5PPP/6K1 w - - 0 1", Group::Rooks);
    let sixth = group_value("6k1/5ppp/R7/8/8/8/5PPP/6K1 w - - 0 1", Group::Rooks);
    assert!(seventh > sixth + 15);
}

#[test]
fn minor_pieces_have_quality() {
    // A knight on a protected outpost that no pawn can chase away.
    let outpost = group_value("4k3/pp4pp/8/3N4/4P3/8/PP4PP/4K3 w - - 0 1", Group::Minors);
    let chased = group_value("4k3/pp2p1pp/8/3N4/4P3/8/PP4PP/4K3 w - - 0 1", Group::Minors);
    assert!(outpost > chased + 5, "{outpost} vs {chased}");
    // A bishop hemmed in by its own pawns on its colour.
    let bad = group_value("4k3/8/8/8/2P1P3/1P1P4/2B5/4K3 w - - 0 1", Group::Minors);
    let good = group_value("4k3/8/8/8/1P1P4/2P1P3/2B5/4K3 w - - 0 1", Group::Minors);
    assert!(good > bad, "{good} vs {bad}");
    // The bishop that took on a7 and is shut in by ...b6.
    let trapped = group_value("4k3/B1p5/1p6/8/8/8/8/4K3 w - - 0 1", Group::Minors);
    let fine = group_value("4k3/2p5/1p6/8/8/8/B7/4K3 w - - 0 1", Group::Minors);
    assert!(trapped < fine - 50, "{trapped} vs {fine}");
}

#[test]
fn space_counts_safe_squares_behind_the_pawns() {
    let advanced = "rnbqkbnr/pppppppp/8/8/2PPPP2/8/PP4PP/RNBQKBNR w KQkq - 0 1";
    assert!(group_value(advanced, Group::Space) > 10);
    // No space term in the endgame.
    assert_eq!(group_value("4k3/pppp4/8/8/2PPPP2/8/8/4K3 w - - 0 1", Group::Space), 0);
}

#[test]
fn threats_see_hanging_and_attacked_pieces() {
    // A black knight attacked by a pawn.
    let fork = group_value("4k3/8/8/3n4/4P3/8/8/4K3 w - - 0 1", Group::Threats);
    assert!(fork > 30, "{fork}");
    // An undefended rook attacked by a bishop.
    let hanging = group_value("4k3/8/8/8/8/5r2/8/3BK3 w - - 0 1", Group::Threats);
    assert!(hanging > 40, "{hanging}");
    // Nothing is attacked: no threats.
    assert_eq!(group_value("n3k3/8/8/8/8/8/4P3/4K3 w - - 0 1", Group::Threats), 0);
    // A pawn that could attack the knight by advancing is a small threat.
    let push = group_value("4k3/8/8/3n4/8/8/4P3/4K3 w - - 0 1", Group::Threats);
    assert!(push > 0 && push < fork);
}

#[test]
fn tempo_belongs_to_the_side_to_move() {
    let w = group_value("4k3/8/8/8/8/8/8/4K3 w - - 0 1", Group::Tempo);
    let b = group_value("4k3/8/8/8/8/8/8/4K3 b - - 0 1", Group::Tempo);
    assert!(w > 0);
    assert_eq!(w, -b);
}

// ----- endgame knowledge: one test per rule ---------------------------------

#[test]
fn endgame_level_switches_a_prefix_of_the_rules() {
    for level in 1..=20u8 {
        let p = EvalParams::new(20, level, &Personality::NEUTRAL, &GroupWeights::NEUTRAL);
        assert_eq!(p.endgame_rules(), rules_for_level(level));
    }
    // Without rules nothing fires, whatever the position.
    for fen in SAMPLE {
        let t = eval_trace(&pos(fen), &no_rules());
        assert_eq!((t.endgame.fired, t.endgame.bonus, t.endgame.scale), (0, 0, SCALE_NORMAL));
        assert_eq!(t.base, t.white);
    }
}

/// Regression (milestone 2 verification): endgame knowledge 20 against 1
/// showed no strength effect, because the twenty rules alone decide too few
/// games. Below level 10 the ability now also limits how much of the
/// endgame half of the evaluation is used.
#[test]
fn low_endgame_knowledge_judges_an_endgame_like_a_middlegame() {
    use super::endgame::{endgame_grasp, GRASP_FULL, GRASP_MIN};
    // The scale: nothing at level 1, everything from level 10 on.
    assert_eq!(endgame_grasp(1), GRASP_MIN);
    assert_eq!(endgame_grasp(0), GRASP_MIN);
    let mut prev = GRASP_MIN;
    for level in 2..=20u8 {
        let g = endgame_grasp(level);
        assert!(g >= prev && g <= GRASP_FULL, "level {level}");
        assert_eq!(g == GRASP_FULL, level >= 10, "level {level}");
        if level <= 10 {
            assert!(g > prev, "level {level} adds nothing");
        }
        prev = g;
    }
    assert_eq!(endgame_grasp(200), GRASP_FULL);
    assert_eq!(EvalParams::standard().endgame_grasp(), GRASP_FULL);
    assert_eq!(EvalParams::full().endgame_grasp(), GRASP_FULL);

    // A pawn ending: White's king is active in the centre, Black's sits in
    // the corner. With the endgame half the active king is worth a lot,
    // with the middlegame half it is a liability.
    let fen = "6k1/5ppp/8/8/3K4/8/5PPP/8 w - - 0 1";
    let level = |endgame: u8| {
        EvalParams::new(20, endgame, &Personality::NEUTRAL, &GroupWeights::NEUTRAL).with_endgame_rules(0)
    };
    let trace = eval_trace(&pos(fen), &level(20));
    assert_eq!(trace.phase, 0);
    assert!(trace.total.eg > trace.total.mg + 40, "{:?}", trace.total);
    // Level 20 uses the endgame value, level 1 the middlegame value, the
    // levels between them a value in between, rising with the level.
    assert_eq!(trace.base, trace.total.eg);
    assert_eq!(eval_trace(&pos(fen), &level(1)).base, trace.total.mg);
    let mut prev = trace.total.mg;
    for endgame in 2..=10u8 {
        let base = eval_trace(&pos(fen), &level(endgame)).base;
        assert!(base > prev && base <= trace.total.eg, "endgame {endgame}: {base} after {prev}");
        prev = base;
    }
    for endgame in 10..=20u8 {
        assert_eq!(eval_trace(&pos(fen), &level(endgame)).base, trace.total.eg);
    }
    // In a full middlegame the grasp plays no part.
    let middlegame = SAMPLE[5];
    assert_eq!(eval_trace(&pos(middlegame), &level(1)).base, eval_trace(&pos(middlegame), &level(20)).base);
    // Colour symmetry holds at every level, and the trace still adds up.
    for endgame in [1u8, 3, 7] {
        let params = EvalParams::new(14, endgame, &Personality::NEUTRAL, &GroupWeights::NEUTRAL);
        for fen in SAMPLE {
            assert_eq!(evaluate(&pos(fen), &params), evaluate(&pos(&mirror_fen(fen)), &params), "{fen}");
            let t = eval_trace(&pos(fen), &params);
            let sum: i32 = t.groups.iter().map(|g| g.value).sum();
            assert!((sum - t.base).abs() <= NUM_GROUPS as i32, "{fen}: {sum} vs {}", t.base);
        }
    }
}

#[test]
fn rule_01_king_activity() {
    // White's king stands next to the pawns, Black's is far from both.
    let fen = "k7/8/8/8/2PK2p1/8/8/8 w - - 0 1";
    assert!(white_eval(fen, &only(Rule::KingActivity)) > white_eval(fen, &no_rules()) + 20);
    assert!(fired(fen, Rule::KingActivity));
    // The mirror image favours Black by the same amount.
    let m = "7K/8/8/8/1P2kp2/8/8/8 w - - 0 1";
    assert!(white_eval(m, &only(Rule::KingActivity)) < white_eval(m, &no_rules()) - 20);
    // No effect while the board is full of pieces.
    let middlegame = SAMPLE[5];
    assert_eq!(white_eval(middlegame, &only(Rule::KingActivity)), white_eval(middlegame, &no_rules()));
}

#[test]
fn rule_02_trade_down() {
    let rule = only(Rule::TradeDown);
    // A knight up with rooks on, and after the rooks came off.
    let rooks_on = "r3k3/pppp4/8/8/8/8/PPPP4/RN2K3 w - - 0 1";
    let rooks_off = "4k3/pppp4/8/8/8/8/PPPP4/1N2K3 w - - 0 1";
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    assert!(gain(rooks_on) > 0);
    assert!(gain(rooks_off) > gain(rooks_on), "trading pieces must help the side ahead");
    // Trading pawns helps the side that is behind.
    let fewer_pawns = "4k3/ppp5/8/8/8/8/PPP5/1N2K3 w - - 0 1";
    assert!(gain(fewer_pawns) < gain(rooks_off));
    // Black ahead: the bonus changes sign.
    assert!(gain("1n2k3/pppp4/8/8/8/8/PPPP4/4K3 w - - 0 1") < 0);
    // Level material: nothing.
    assert_eq!(gain("1n2k3/pppp4/8/8/8/8/PPPP4/1N2K3 w - - 0 1"), 0);
    assert!(fired(rooks_off, Rule::TradeDown));
}

#[test]
fn rule_03_no_mating_material() {
    let rule = only(Rule::NoMatingMaterial);
    // Two knights against a bare king: a dead draw.
    let knn = "8/8/4k3/8/8/2NNK3/8/8 w - - 0 1";
    assert!(white_eval(knn, &no_rules()) > 400);
    assert_eq!(white_eval(knn, &rule), 0);
    // A lone bishop cannot win, not even against pawns it might stop.
    assert_eq!(white_eval("8/8/4k3/8/8/2B1K3/8/8 w - - 0 1", &rule), 0);
    // Rook against bishop: strongly reduced.
    let rb = "8/8/4k3/4b3/8/4K3/4R3/8 w - - 0 1";
    assert!(white_eval(rb, &no_rules()) > 100);
    assert!(white_eval(rb, &rule).abs() < 40);
    // Bishop and knight, queen, rook: mating material, unchanged.
    for fen in [
        "8/8/4k3/8/8/2BNK3/8/8 w - - 0 1",
        "8/8/4k3/8/8/4K3/4R3/8 w - - 0 1",
        "8/8/4k3/8/8/2BBK3/8/8 w - - 0 1",
    ] {
        assert_eq!(white_eval(fen, &rule), white_eval(fen, &no_rules()), "{fen}");
    }
    // With a pawn the stronger side keeps its chances.
    let with_pawn = "8/8/4k3/8/8/2B1K3/4P3/8 w - - 0 1";
    assert_eq!(white_eval(with_pawn, &rule), white_eval(with_pawn, &no_rules()));
    assert!(fired(knn, Rule::NoMatingMaterial));
}

#[test]
fn rule_04_mate_bare_king() {
    let rule = only(Rule::MateBareKing);
    let centre = "8/8/8/4k3/8/8/8/R3K3 w - - 0 1";
    let edge = "k7/8/1K6/8/8/8/8/7R w - - 0 1";
    // The rule adds a bonus that grows as the king is driven to the edge
    // and the kings come together.
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    assert!(gain(centre) > 0);
    assert!(gain(edge) > gain(centre) + 100, "{} vs {}", gain(edge), gain(centre));
    // The same for Black as the attacker.
    assert!(gain("K7/8/1k6/8/8/8/8/7r w - - 0 1") < -150);
    // Not against a king that still has a pawn or a piece.
    assert_eq!(gain("k7/7p/1K6/8/8/8/8/6R1 w - - 0 1"), 0);
    assert!(fired(edge, Rule::MateBareKing));
}

#[test]
fn rule_05_unstoppable_passer() {
    let rule = only(Rule::UnstoppablePasser);
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    // The black king is outside the square of the h-pawn.
    assert!(gain("8/8/8/k7/7P/8/8/K7 w - - 0 1") >= 300);
    // Inside the square: nothing.
    assert_eq!(gain("8/8/5k2/8/7P/8/8/K7 w - - 0 1"), 0);
    // On the border the side to move decides.
    assert!(gain("8/8/8/8/7P/4k3/8/K7 w - - 0 1") >= 300);
    assert_eq!(gain("8/8/8/8/7P/4k3/8/K7 b - - 0 1"), 0);
    // A piece of the defender can stop the pawn: the rule keeps quiet.
    assert_eq!(gain("8/8/8/k7/7P/8/8/K6n w - - 0 1"), 0);
    // The own king blocks the pawn's path.
    assert_eq!(gain("8/8/7K/k7/7P/8/8/8 w - - 0 1"), 0);
    // Black's pawn runs the other way.
    assert!(gain("k7/8/8/p7/7K/8/8/8 b - - 0 1") <= -300);
    assert!(fired("8/8/8/k7/7P/8/8/K7 w - - 0 1", Rule::UnstoppablePasser));
}

#[test]
fn rule_06_kpk_is_exact() {
    let rule = only(Rule::Kpk);
    // The opposition decides: drawn with White to move, won with Black.
    let draw = "8/4k3/8/4K3/4P3/8/8/8 w - - 0 1";
    let win = "8/4k3/8/4K3/4P3/8/8/8 b - - 0 1";
    assert!(white_eval(draw, &no_rules()) > 100, "without the rule it looks good");
    assert_eq!(white_eval(draw, &rule), 0);
    assert!(white_eval(win, &rule) >= 500);
    assert!(evaluate(&pos(win), &rule) <= -500, "from the side to move's point of view");
    // The rook pawn with the king in the corner.
    assert_eq!(white_eval("k7/8/1K6/P7/8/8/8/8 w - - 0 1", &rule), 0);
    // Black as the stronger side.
    assert!(white_eval("8/8/8/8/4p3/4k3/8/4K3 w - - 0 1", &rule) <= -500);
    assert_eq!(white_eval("8/8/8/4p3/4k3/8/4K3/8 b - - 0 1", &rule), 0);
    // A won position gets better as the pawn advances.
    let far = white_eval("8/8/8/8/8/1k6/6P1/6K1 w - - 0 1", &rule);
    let near = white_eval("8/6P1/8/8/8/1k6/8/6K1 w - - 0 1", &rule);
    assert!(far >= 500 && near > far);
    assert!(fired(draw, Rule::Kpk));
}

#[test]
fn rule_07_rook_behind_passer() {
    let rule = only(Rule::RookBehindPasser);
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    // The own rook behind the own passed pawn.
    assert!(gain("6k1/8/8/P7/8/8/8/R5K1 w - - 0 1") > 8);
    // In front of the pawn it earns nothing.
    assert_eq!(gain("R7/6k1/8/P7/8/8/8/6K1 w - - 0 1"), 0);
    // The enemy rook behind our pawn is good for the enemy.
    assert!(gain("6k1/8/8/P7/8/8/8/r5K1 w - - 0 1") < 0);
    // A piece between rook and pawn spoils it.
    assert_eq!(gain("6k1/8/8/P7/8/N7/8/R5K1 w - - 0 1"), 0);
    assert!(fired("6k1/8/8/P7/8/8/8/R5K1 w - - 0 1", Rule::RookBehindPasser));
}

#[test]
fn rule_08_opposite_bishops() {
    let rule = only(Rule::OppositeBishops);
    // Two pawns up with bishops of opposite colours: about half.
    let opposite = "8/5k2/4b3/8/8/2B1PP2/5K2/8 w - - 0 1";
    let full = white_eval(opposite, &no_rules());
    let scaled = white_eval(opposite, &rule);
    assert!(full > 150);
    assert!(scaled < full * 6 / 10 && scaled > full / 4, "{scaled} of {full}");
    // Bishops of the same colour: unchanged.
    let same = "8/5k2/3b4/8/8/2B1PP2/5K2/8 w - - 0 1";
    assert_eq!(white_eval(same, &rule), white_eval(same, &no_rules()));
    // With rooks on the board the effect is small.
    let with_rooks = "3r4/5k2/4b3/8/8/2B1PP2/5K2/3R4 w - - 0 1";
    let full = white_eval(with_rooks, &no_rules());
    let scaled = white_eval(with_rooks, &rule);
    assert!(scaled < full && scaled > full * 7 / 10, "{scaled} of {full}");
    assert!(fired(opposite, Rule::OppositeBishops));
}

#[test]
fn rule_09_fifty_move_scaling() {
    let rule = only(Rule::FiftyMoveScaling);
    let v = |clock: u32, p: &EvalParams| white_eval(&format!("4k3/8/8/8/8/8/4P3/4K2R w - - {clock} 80"), p);
    let full = v(0, &no_rules());
    assert_eq!(v(0, &rule), full);
    assert_eq!(v(16, &rule), full);
    assert!(v(40, &rule) < full && v(40, &rule) > v(80, &rule));
    assert_eq!(v(60, &rule), full * 40 / 84);
    assert_eq!(v(100, &rule), 0);
    // The side that is behind benefits just the same.
    let behind = "4k2r/4p3/8/8/8/8/8/4K3 w - - 70 80";
    assert!(white_eval(behind, &rule) > white_eval(behind, &no_rules()));
    assert!(fired("4k3/8/8/8/8/8/4P3/4K2R w - - 60 80", Rule::FiftyMoveScaling));
}

#[test]
fn rule_10_few_pawns() {
    let rule = only(Rule::FewPawns);
    // Bishop and one pawn against a knight: the knight can give itself up.
    let one = "8/5k2/5n2/8/8/3BP3/4K3/8 w - - 0 1";
    let full = white_eval(one, &no_rules());
    let scaled = white_eval(one, &rule);
    assert!(full > 60);
    assert!(scaled < full && scaled >= full / 2, "{scaled} of {full}");
    // With two pawns the winning chances are real.
    let two = "8/5k2/5n2/8/8/3BPP2/4K3/8 w - - 0 1";
    assert_eq!(white_eval(two, &rule), white_eval(two, &no_rules()));
    // A whole rook up is not "at most a minor piece".
    let rook_up = "8/5k2/5n2/8/8/3BP3/4K3/R7 w - - 0 1";
    assert_eq!(white_eval(rook_up, &rule), white_eval(rook_up, &no_rules()));
    assert!(fired(one, Rule::FewPawns));
}

#[test]
fn rule_11_wrong_rook_pawn() {
    let rule = only(Rule::WrongRookPawn);
    // Light-squared bishop, h-pawn (h8 is dark), king in the corner: draw.
    let wrong = "7k/8/8/8/7P/8/4B3/4K3 w - - 0 1";
    assert!(white_eval(wrong, &no_rules()) > 300);
    assert_eq!(white_eval(wrong, &rule), 0);
    // The dark-squared bishop controls h8: a normal win.
    let right = "7k/8/8/8/7P/8/3B4/4K3 w - - 0 1";
    assert_eq!(white_eval(right, &rule), white_eval(right, &no_rules()));
    // A knight's pawn is no rook pawn.
    let g_pawn = "7k/8/8/8/6P1/8/4B3/4K3 w - - 0 1";
    assert_eq!(white_eval(g_pawn, &rule), white_eval(g_pawn, &no_rules()));
    // Black with the wrong bishop on the a-file.
    let black = "4k3/3b4/8/p7/8/8/8/K7 w - - 0 1";
    assert_eq!(white_eval(black, &rule), 0);
    assert!(fired(wrong, Rule::WrongRookPawn));
}

#[test]
fn rule_12_outside_passer() {
    let rule = only(Rule::OutsidePasser);
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    // White's a-pawn is far from the black pawns on the king side.
    let outside = "8/5ppp/8/3k4/P7/3K4/5PP1/8 w - - 0 1";
    assert!(gain(outside) >= 20);
    // A passed pawn next to the others is not "outside".
    assert_eq!(gain("8/5ppp/3k4/8/3P4/3K4/5PP1/8 w - - 0 1"), 0);
    // Not with rooks on the board.
    assert_eq!(gain("r7/5ppp/8/3k4/P7/3K4/5PP1/R7 w - - 0 1"), 0);
    // Black's outside passed pawn.
    assert!(gain("8/5pp1/3k4/p7/8/3K4/5PPP/8 w - - 0 1") <= -20);
    assert!(fired(outside, Rule::OutsidePasser));
}

#[test]
fn rule_13_cut_off_king() {
    let rule = only(Rule::CutOffKing);
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    // The rook on the e-file keeps the black king away from the b-pawn.
    let cut = "7r/6k1/8/1P6/8/8/3K4/4R3 w - - 0 1";
    assert!(gain(cut) >= 20);
    // The rook on the a-file cuts nothing off.
    assert_eq!(gain("7r/6k1/8/1P6/8/8/3K4/R7 w - - 0 1"), 0);
    // The farther away the king, the better.
    assert!(gain(cut) > gain("7r/3k4/8/1P6/8/8/3K4/2R5 w - - 0 1"));
    // Only in pure rook endings.
    assert_eq!(gain("6nr/6k1/8/1P6/8/8/3K4/4R3 w - - 0 1"), 0);
    assert!(fired(cut, Rule::CutOffKing));
}

#[test]
fn rule_14_connected_passers_on_the_sixth() {
    let rule = only(Rule::ConnectedPassersSixth);
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    let sixth = "7r/8/1PP5/8/8/8/6k1/K7 w - - 0 1";
    assert!(gain(sixth) >= 120);
    // On the fifth rank they are not there yet.
    assert_eq!(gain("7r/8/8/1PP5/8/8/6k1/K7 w - - 0 1"), 0);
    // Two pawns that are not connected.
    assert_eq!(gain("7r/8/1P1P4/8/8/8/6k1/K7 w - - 0 1"), 0);
    // Against a queen they do not win.
    assert_eq!(gain("7q/8/1PP5/8/8/8/6k1/K7 w - - 0 1"), 0);
    // A king in front of them holds them up.
    assert!(gain("1k5r/8/1PP5/8/8/8/8/K7 w - - 0 1") < gain(sixth));
    assert!(fired(sixth, Rule::ConnectedPassersSixth));
}

#[test]
fn rule_15_rook_pawn_vs_rook() {
    let rule = only(Rule::RookPawnVsRook);
    // The defending king stands on the queening square: Philidor.
    let philidor = "4k3/8/8/4P3/8/8/4K3/R6r w - - 0 1";
    let full = white_eval(philidor, &no_rules());
    assert!(full > 80);
    assert!(white_eval(philidor, &rule) < full / 4);
    // The defending king is cut off behind the pawn: no reduction.
    let cut_off = "8/8/8/4P3/8/1k6/4K3/R6r w - - 0 1";
    assert_eq!(white_eval(cut_off, &rule), white_eval(cut_off, &no_rules()));
    // Two pawns are another ending.
    let two = "4k3/8/8/4PP2/8/8/4K3/R6r w - - 0 1";
    assert_eq!(white_eval(two, &rule), white_eval(two, &no_rules()));
    assert!(fired(philidor, Rule::RookPawnVsRook));
}

#[test]
fn rule_16_bishop_knight_mate() {
    let rule = only(Rule::BishopKnightMate);
    // Light-squared bishop: a8 is the right corner, h8 the wrong one.
    let right = "k7/8/1K6/2N5/8/8/4B3/8 w - - 0 1";
    let wrong = "7k/8/6K1/5N2/8/8/4B3/8 w - - 0 1";
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    assert!(gain(right) > gain(wrong) + 400, "{} vs {}", gain(right), gain(wrong));
    // The generic rule cannot tell the corners apart: it only sees a king
    // in a corner with little room.
    let generic = only(Rule::MateBareKing);
    let g = |fen: &str| white_eval(fen, &generic) - white_eval(fen, &no_rules());
    assert!((g(right) - g(wrong)).abs() < 60, "{} vs {}", g(right), g(wrong));
    // With a dark-squared bishop the corners swap.
    let dark_right = "7k/8/6K1/5N2/8/8/3B4/8 w - - 0 1";
    let dark_wrong = "k7/8/1K6/2N5/8/8/3B4/8 w - - 0 1";
    assert!(gain(dark_right) > gain(dark_wrong) + 400);
    assert!(fired(right, Rule::BishopKnightMate));
}

#[test]
fn rule_17_rook_pawn_fortress() {
    let rule = only(Rule::RookPawnFortress);
    // Two h-pawns, the black king in the corner: draw.
    let corner = "7k/8/8/8/7P/7P/8/4K3 w - - 0 1";
    assert!(white_eval(corner, &no_rules()) > 150);
    assert_eq!(white_eval(corner, &rule), 0);
    // The king in front of the pawns on the next file is enough.
    assert_eq!(white_eval("8/8/6k1/8/7P/7P/8/4K3 w - - 0 1", &rule), 0);
    // A king far away does not hold.
    let far = "k7/8/8/8/7P/7P/8/4K3 w - - 0 1";
    assert_eq!(white_eval(far, &rule), white_eval(far, &no_rules()));
    // Pawns on two files are no fortress.
    let two_files = "7k/8/8/8/6PP/8/8/4K3 w - - 0 1";
    assert_eq!(white_eval(two_files, &rule), white_eval(two_files, &no_rules()));
    assert!(fired(corner, Rule::RookPawnFortress));
}

#[test]
fn rule_18_queen_vs_pawn_on_the_seventh() {
    let rule = only(Rule::QueenVsPawnSeventh);
    // Bishop pawn on the seventh, its king next to it, our king far away.
    let draw = "8/8/8/8/6K1/8/1kp5/7Q w - - 0 1";
    let full = white_eval(draw, &no_rules());
    assert!(full > 400);
    assert!(white_eval(draw, &rule) < full / 4);
    // A centre pawn loses.
    let centre = "8/8/8/8/6K1/8/2kp4/7Q w - - 0 1";
    assert_eq!(white_eval(centre, &rule), white_eval(centre, &no_rules()));
    // With the attacking king close the queen wins.
    let close = "8/8/8/8/8/3K4/1kp5/7Q w - - 0 1";
    assert_eq!(white_eval(close, &rule), white_eval(close, &no_rules()));
    // A pawn on the sixth is too slow.
    let sixth = "8/8/8/8/6K1/1kp5/8/7Q w - - 0 1";
    assert_eq!(white_eval(sixth, &rule), white_eval(sixth, &no_rules()));
    assert!(fired(draw, Rule::QueenVsPawnSeventh));
}

#[test]
fn rule_19_opposition() {
    let rule = only(Rule::Opposition);
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    // Kings face each other; whoever is NOT to move has the opposition.
    assert!(gain("8/8/4k3/8/4K3/8/4P3/8 b - - 0 1") > 0);
    assert!(gain("8/8/4k3/8/4K3/8/4P3/8 w - - 0 1") < 0);
    // Kings that do not face each other: nothing.
    assert_eq!(gain("8/8/4k3/8/3K4/8/4P3/8 w - - 0 1"), 0);
    // Only in pawn endings.
    assert_eq!(gain("8/8/4k3/8/4K3/8/4P3/R7 b - - 0 1"), 0);
    assert!(fired("8/8/4k3/8/4K3/8/4P3/8 b - - 0 1", Rule::Opposition));
}

#[test]
fn rule_20_bishop_vs_knight() {
    let rule = only(Rule::BishopVsKnight);
    let gain = |fen: &str| white_eval(fen, &rule) - white_eval(fen, &no_rules());
    // Pawns on both wings favour the bishop ...
    assert!(gain("5n2/pp3k1p/8/8/8/8/PP3K1P/3B4 w - - 0 1") > 0);
    // ... pawns on one wing the knight.
    assert!(gain("5n2/5kpp/8/8/8/8/5KPP/3B4 w - - 0 1") < 0);
    // Black with the bishop.
    assert!(gain("3b4/pp3k1p/8/8/8/8/PP3K1P/5N2 w - - 0 1") < 0);
    // Not with more pieces on the board.
    assert_eq!(gain("r4n2/pp3k1p/8/8/8/8/PP3K1P/R2B4 w - - 0 1"), 0);
    assert!(fired("5n2/pp3k1p/8/8/8/8/PP3K1P/3B4 w - - 0 1", Rule::BishopVsKnight));
}

#[test]
fn rules_are_colour_symmetric() {
    // Every rule position of this file, mirrored, with the full rule set.
    let fens = [
        "k7/8/8/8/2PK2p1/8/8/8 w - - 0 1",
        "r3k3/pppp4/8/8/8/8/PPPP4/RN2K3 w - - 0 1",
        "8/8/4k3/4b3/8/4K3/4R3/8 w - - 0 1",
        "k7/8/1K6/8/8/8/8/7R w - - 0 1",
        "8/8/8/8/7P/4k3/8/K7 b - - 0 1",
        "8/4k3/8/4K3/4P3/8/8/8 b - - 0 1",
        "6k1/8/8/P7/8/8/8/r5K1 w - - 0 1",
        "3r4/5k2/4b3/8/8/2B1PP2/5K2/3R4 w - - 0 1",
        "4k3/8/8/8/8/8/4P3/4K2R w - - 60 80",
        "8/5k2/5n2/8/8/3BP3/4K3/8 w - - 0 1",
        "7k/8/8/8/7P/8/4B3/4K3 w - - 0 1",
        "8/5ppp/8/3k4/P7/3K4/5PP1/8 w - - 0 1",
        "7r/6k1/8/1P6/8/8/3K4/4R3 w - - 0 1",
        "7r/8/1PP5/8/8/8/6k1/K7 w - - 0 1",
        "4k3/8/8/4P3/8/8/4K3/R6r w - - 0 1",
        "k7/8/1K6/2N5/8/8/4B3/8 w - - 0 1",
        "7k/8/8/8/7P/7P/8/4K3 w - - 0 1",
        "8/8/8/8/6K1/8/1kp5/7Q w - - 0 1",
        "8/8/4k3/8/4K3/8/4P3/8 b - - 0 1",
        "5n2/pp3k1p/8/8/8/8/PP3K1P/3B4 w - - 0 1",
    ];
    let full = EvalParams::full();
    for fen in fens {
        let m = mirror_fen(fen);
        assert_eq!(evaluate(&pos(fen), &full), evaluate(&pos(&m), &full), "{fen} / {m}");
        for rule in Rule::ALL {
            let p = only(rule);
            assert_eq!(evaluate(&pos(fen), &p), evaluate(&pos(&m), &p), "{fen} with {rule:?}");
        }
    }
}

#[test]
fn positional_sense_maps_onto_the_upper_ladder() {
    use super::params::ladder_step;
    let steps: Vec<u8> = (1..=20).map(ladder_step).collect();
    assert_eq!(steps, [6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]);
    assert_eq!((ladder_step(0), ladder_step(99)), (6, 20));
    // The standard player and the full evaluation keep their knowledge.
    let n = (&Personality::NEUTRAL, &GroupWeights::NEUTRAL);
    for (ability, step) in [(1u8, 6u8), (10, 10), (20, 20)] {
        let p = EvalParams::new(ability, 10, n.0, n.1);
        let q = EvalParams::new(ability, 10, n.0, n.1).with_knowledge(Knowledge::for_level(step));
        for fen in SAMPLE {
            assert_eq!(evaluate(&pos(fen), &p), evaluate(&pos(fen), &q), "ability {ability}: {fen}");
        }
    }
    // Every second ability below 10 is a new step.
    for ability in [2u8, 4, 6, 8] {
        let lower = EvalParams::new(ability, 1, n.0, n.1);
        let upper = EvalParams::new(ability + 1, 1, n.0, n.1);
        let changed = SAMPLE.iter().filter(|fen| evaluate(&pos(fen), &lower) != evaluate(&pos(fen), &upper));
        assert!(changed.count() >= 2, "ability {} changes too few sample positions", ability + 1);
    }
}

/// `NoExtra` is the plain evaluation; an extra's terms go through the
/// group weights like every other term, its adjustment comes after the
/// endgame rules and before the clamp, and the trace agrees.
#[test]
fn evaluation_extras() {
    struct Bonus;
    impl EvalExtra for Bonus {
        fn add_terms(&self, _pos: &Position, terms: &Terms<'_>, tally: &mut Tally) {
            // Reads the maps: a constant for White, one per attacked square
            // of Black's king ring for Black.
            let ring_hits = (terms.king_ring[1] & terms.att_all[0]).count_ones() as i32;
            tally.group[Group::Material.index()][0] += score::s(100, 100);
            tally.group[Group::Material.index()][1] += score::s(ring_hits, ring_hits);
        }
    }
    struct Doubled;
    impl EvalExtra for Doubled {
        fn adjust(&self, _pos: &Position, white: i32) -> i32 {
            white * 2
        }
    }
    let params = no_rules();
    for fen in [
        "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11",
        "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 4 4",
        "8/5pk1/6p1/8/8/6P1/5PK1/8 w - - 0 1",
    ] {
        let p = pos(fen);
        let plain = evaluate(&p, &params);
        assert_eq!(evaluate_with(&p, &params, &NoExtra), plain);
        assert_eq!(trace_with(&p, &params, &NoExtra), eval_trace(&p, &params));
        let t = trace_with(&p, &params, &Bonus);
        assert_eq!(t.side_to_move, evaluate_with(&p, &params, &Bonus));
        let white_gain = t.white - eval_trace(&p, &params).white;
        assert!((60..=100).contains(&white_gain), "{fen}: {white_gain}");
        let doubled = evaluate_with(&p, &params, &Doubled);
        assert_eq!(doubled, (2 * plain).clamp(-EVAL_LIMIT, EVAL_LIMIT));
    }
    // The clamp still holds after an adjustment.
    let won = pos("4k3/8/8/8/8/8/8/QQQ1K3 w - - 0 1");
    assert_eq!(evaluate_with(&won, &EvalParams::full(), &Doubled), EVAL_LIMIT.min(2 * evaluate(&won, &EvalParams::full())));
}
