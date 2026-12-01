//! Unit tests of the planner family (docs/m3-families.md 8.11): the plan
//! choice and its state, game continuity, the table clearing, the pack's
//! check and its tables, book moves and the referee.

use super::pack::{PLAN_CHECK_SHARE_PERMILLE, PLAN_OPP_PERMILLE};
use super::state::{choose, plan_noise, PlanState, PLAN_KEEP_BONUS, PLAN_MIN_SUIT, PLAN_SALT};
use super::*;
use crate::eval::plan::NUM_PLANS;
use crate::family::common::report;
use crate::family::common::setup::table_entries;
use crate::family::{EngineOptions, SilentMonitor};
use crate::limits::Limits;
use crate::types::parse_square;

const MIDDLEGAME: &str = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11";
/// Black's isolated d-pawn, no rooks: `weak_pawn` on d5.
const IQP: &str = "3q2k1/pp3ppp/2n1bn2/3p4/8/2N1BN2/PP3PPP/3Q2K1 w - - 0 15";
/// A position where the plan search's choice loses to the check at 5000
/// nodes (found by a scan of a self-play game).
const OVERRULED: &str = "r2qkb1r/ppp1pppp/2n2n2/3p1b2/3P4/2N1PN2/PPP2PPP/R1BQKB1R w KQkq - 1 5";

fn profile(members: &str) -> Profile {
    let sep = if members.trim().is_empty() { "" } else { ", " };
    Profile::from_json(&format!("{{\"family\": \"{NAME}\"{sep}{members}}}")).unwrap()
}

fn standard() -> Profile {
    profile(r#""abilities": {"opening": 1}"#)
}

fn packed(level: u8) -> Profile {
    profile(&format!(r#""abilities": {{"opening": 1}}, "talent": {{"pack_level": {level}}}"#))
}

fn options() -> EngineOptions {
    EngineOptions { base_budget: 2000, ..EngineOptions::default() }
}

fn run_with(p: &mut Planner, prof: &Profile, pos: &Position, limits: &Limits, options: &EngineOptions) -> SearchResult {
    let request = SearchRequest { position: pos, limits, profile: prof, options };
    p.search(&request, &mut SilentMonitor)
}

fn run(p: &mut Planner, prof: &Profile, pos: &Position, limits: &Limits) -> SearchResult {
    run_with(p, prof, pos, limits, &options())
}

fn extra<'r>(r: &'r SearchResult, key: &str) -> Option<&'r str> {
    r.extras.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str())
}

/// The value of `key` on the plan line (`plan` itself: the plan name).
fn plan_field(r: &SearchResult, key: &str) -> String {
    let line = format!("plan={}", extra(r, "plan").expect("plan line"));
    line.split(' ')
        .find_map(|t| t.strip_prefix(&format!("{key}=")).map(str::to_string))
        .unwrap_or_else(|| panic!("{key} missing in {line}"))
}

fn pos(fen: &str) -> Position {
    Position::from_fen(fen).unwrap()
}

fn after(fen: &str, moves: &[&str]) -> Position {
    let mut p = pos(fen);
    for uci in moves {
        let m = p.parse_uci_move(uci).unwrap_or_else(|| panic!("{uci} illegal"));
        p.make_move(m);
    }
    p
}

#[test]
fn the_family_is_registered() {
    assert!(crate::family::FAMILY_NAMES.contains(&NAME));
    let fam = crate::family::create(NAME).unwrap();
    assert_eq!(fam.name(), "planner");
}

#[test]
fn search_parameters_are_those_of_alpha_beta_and_the_pack_halves_the_table() {
    for vision in [1u8, 9, 10, 20] {
        for level in 0..=3u8 {
            let p = profile(&format!(r#""abilities": {{"vision": {vision}}}, "talent": {{"pack_level": {level}}}"#));
            let e = p.effective();
            let setup = PlayerSetup::for_player(&e, &options(), false);
            let pl = planner_params(&setup, e.vision, 16);
            let ab = SearchParams::for_player(&e, &options(), false);
            assert_eq!((pl.quiet_limit, pl.killer_slots), (ab.quiet_limit, ab.killer_slots));
            assert_eq!((pl.tt_entries, pl.history_slots), (ab.tt_entries, ab.history_slots), "B = 2000 fits");
            assert!(!pl.pack.any());
        }
    }
    // Hash 1 MiB: 65,536 entries in all; the two tables of a pack player
    // get half each, a player without the pack the whole.
    let big = EngineOptions { base_budget: 1_000_000, hash_mb: 1, ..EngineOptions::default() };
    let e = profile(r#""abilities": {"memory": 20}, "talent": {"pack_level": 1}"#).effective();
    let pl = planner_params(&PlayerSetup::for_player(&e, &big, false), e.vision, 1);
    assert_eq!(pl.tt_entries, 32_768);
    let e = profile(r#""abilities": {"memory": 20}"#).effective();
    let pl = planner_params(&PlayerSetup::for_player(&e, &big, false), e.vision, 1);
    assert_eq!(pl.tt_entries, table_entries(20, 1_000_000, 1));
    assert_eq!(pl.tt_entries, 65_536);
}

#[test]
fn the_two_tables_of_the_pack_stay_within_hash() {
    let opts = EngineOptions { base_budget: 1_000_000, hash_mb: 1, ..EngineOptions::default() };
    let prof = profile(r#""abilities": {"opening": 1, "memory": 20}, "talent": {"pack_level": 1}"#);
    let mut p = Planner::new();
    let r = run_with(&mut p, &prof, &pos(MIDDLEGAME), &Limits::nodes(20_000), &opts);
    assert_eq!(r.nodes, 20_000);
    let (b, a) = p.table_entries();
    assert_eq!((b, a), (32_768, 32_768));
    assert!((a + b) * crate::family::common::setup::TT_ENTRY_BYTES <= 1 << 20);
}

#[test]
fn choose_follows_the_rules() {
    let mut suit: [Option<(i32, Target)>; NUM_PLANS] = [None; NUM_PLANS];
    suit[PlanId::TradeDown.index()] = Some((50, Target::None));
    suit[PlanId::Outpost.index()] = Some((60, Target::Square(27)));
    suit[PlanId::Consolidate.index()] = Some((PLAN_MIN_SUIT - 1, Target::Square(6)));
    assert_eq!(choose(&suit, None, None, |_| 0), Some((PlanId::Outpost, Target::Square(27))));
    // The keep bonus holds the current plan against a slightly better one.
    assert_eq!(choose(&suit, Some(PlanId::TradeDown), None, |_| 0).map(|c| c.0), Some(PlanId::TradeDown));
    suit[PlanId::Outpost.index()] = Some((50 + PLAN_KEEP_BONUS + 1, Target::Square(27)));
    assert_eq!(choose(&suit, Some(PlanId::TradeDown), None, |_| 0).map(|c| c.0), Some(PlanId::Outpost));
    // Equal values: the lower plan number.
    suit[PlanId::Outpost.index()] = Some((50, Target::Square(27)));
    assert_eq!(choose(&suit, None, None, |_| 0).map(|c| c.0), Some(PlanId::TradeDown));
    // A banned plan is skipped, a plan below the threshold never chosen.
    assert_eq!(choose(&suit, None, Some(PlanId::TradeDown), |_| 0).map(|c| c.0), Some(PlanId::Outpost));
    let mut low: [Option<(i32, Target)>; NUM_PLANS] = [None; NUM_PLANS];
    low[PlanId::Consolidate.index()] = Some((PLAN_MIN_SUIT - 1, Target::Square(6)));
    assert_eq!(choose(&low, Some(PlanId::Consolidate), None, |_| 100), None);
    // Noise decides between close plans.
    assert_eq!(
        choose(&suit, None, None, |p| if p == PlanId::Outpost { 1 } else { 0 }).map(|c| c.0),
        Some(PlanId::Outpost)
    );
}

#[test]
fn plan_noise_follows_focus_and_the_seed() {
    let key = pos(MIDDLEGAME).key();
    let calm = Noise::new(5, Color::White, 0, 0);
    assert!(PlanId::ALL.iter().all(|&p| plan_noise(&calm, key, PLAN_SALT, p) == 0));
    let noisy = Noise::new(5, Color::White, 20, 42);
    let a: Vec<i32> = PlanId::ALL.iter().map(|&p| plan_noise(&noisy, key, PLAN_SALT, p)).collect();
    assert!(a.iter().any(|&v| v != 0));
    assert!(a.iter().all(|&v| v.abs() <= 40));
    let other = Noise::new(6, Color::White, 20, 42);
    let b: Vec<i32> = PlanId::ALL.iter().map(|&p| plan_noise(&other, key, PLAN_SALT, p)).collect();
    assert_ne!(a, b);
}

/// Knight moves that leave the plan picture of `IQP` as it is.
const SHUFFLE: [&str; 4] = ["f3g5", "f6g4", "g5f3", "g4f6"];

#[test]
fn a_plan_is_kept_for_the_period_and_dropped_when_it_fails() {
    let silent = Noise::new(0, Color::White, 0, 0);
    let mut st = PlanState::default();
    let mut moves: Vec<&str> = Vec::new();
    for round in 0..12u32 {
        let p = after(IQP, &moves);
        let r = st.advance(&p, &silent, 4, false);
        assert_eq!((r.plan, r.target), (Some(PlanId::WeakPawn), Target::Square(parse_square("d5").unwrap())));
        assert_eq!(r.age, round);
        assert_eq!(r.change, round == 0);
        let held = st.current.unwrap();
        assert_eq!(held.chosen_at, 0);
        assert_eq!(held.reviewed_at, round / 4 * 4, "round {round}");
        moves.extend_from_slice(&SHUFFLE[(round as usize % 2) * 2..(round as usize % 2) * 2 + 2]);
    }
    // The target pawn is taken: the plan is reviewed at once.
    moves.extend_from_slice(&["c3d5", "f6d5"]);
    let r = st.advance(&after(IQP, &moves), &silent, 4, false);
    assert_ne!(r.plan, Some(PlanId::WeakPawn));
    assert!(r.change);
    assert_eq!(r.age, 0);
    // A banned plan is not chosen until the ban ends.
    let mut st = PlanState::default();
    st.advance(&pos(IQP), &silent, 4, false);
    st.ban_current(0, 4);
    let mut moves: Vec<&str> = Vec::new();
    for round in 1..=6u32 {
        moves.extend_from_slice(&SHUFFLE[((round - 1) as usize % 2) * 2..((round - 1) as usize % 2) * 2 + 2]);
        let r = st.advance(&after(IQP, &moves), &silent, 4, false);
        assert_eq!(r.plan == Some(PlanId::WeakPawn), round >= 5, "round {round}: {:?}", r.plan);
    }
}

#[test]
fn the_opponent_plan_is_read_from_pack_level_two() {
    let silent = Noise::new(0, Color::White, 0, 0);
    let mut st = PlanState::default();
    st.advance(&pos(IQP), &silent, 4, true);
    let opp = st.opp.expect("an opponent plan");
    // Black, with the isolated pawn and the knight on c6, has a plan too.
    assert!(crate::eval::plan::analyse(&pos(IQP), Color::Black).suit[opp.plan.index()].is_some());
    st.advance(&pos(IQP), &silent, 4, false);
    assert!(st.opp.is_none());
    assert_eq!(PLAN_OPP_PERMILLE, [0, 0, 500, 1000]);
}

#[test]
fn ucinewgame_and_broken_games_clear_the_plan_state() {
    let prof = standard();
    let game = |p: &mut Planner| {
        let mut lines = Vec::new();
        let mut moves: Vec<&str> = Vec::new();
        for round in 0..6usize {
            let r = run(p, &prof, &after(IQP, &moves), &Limits::nodes(3000));
            lines.push(extra(&r, "plan").unwrap().to_string());
            moves.extend_from_slice(&SHUFFLE[(round % 2) * 2..(round % 2) * 2 + 2]);
        }
        lines
    };
    let mut p = Planner::new();
    let first = game(&mut p);
    assert!(first[0].contains("planage=0 planchange=1"), "{first:?}");
    assert!(first[3].contains("planage=3 planchange=0"), "{first:?}");
    p.new_game();
    assert_eq!(game(&mut p), first);
    // Without ucinewgame: a shorter game and another line are new games.
    let long: Vec<&str> = SHUFFLE.iter().cycle().take(20).copied().collect();
    run(&mut p, &prof, &after(IQP, &long), &Limits::nodes(2000));
    let r = run(&mut p, &prof, &after(IQP, &long[..8]), &Limits::nodes(2000));
    assert_eq!((plan_field(&r, "planage"), plan_field(&r, "planchange")), ("0".into(), "1".into()));
    let r = run(&mut p, &prof, &after(IQP, &["f3e5", "f6e4"]), &Limits::nodes(2000));
    assert_eq!((plan_field(&r, "planage"), plan_field(&r, "planchange")), ("0".into(), "1".into()));
    assert!(r.extras.iter().all(|(k, _)| k != "internal"));
}

#[test]
fn the_table_is_cleared_when_the_plan_changes() {
    let prof = standard();
    let mut p = Planner::new();
    run(&mut p, &prof, &pos(IQP), &Limits::nodes(5000));
    assert_eq!(p.last_search().tt_used_before, 0, "a new game");
    run(&mut p, &prof, &after(IQP, &SHUFFLE[..2]), &Limits::nodes(5000));
    assert!(p.last_search().tt_used_before > 0, "the same plan keeps the table");
    let r = run(&mut p, &prof, &after(IQP, &["f3g5", "f6g4", "c3d5", "e6d5"]), &Limits::nodes(5000));
    assert_ne!(plan_field(&r, "plan"), "weak_pawn");
    assert_eq!(p.last_search().tt_used_before, 0, "a new plan starts with an empty table");
}

#[test]
fn book_moves_and_the_referee_leave_the_tables_alone() {
    let book = profile(r#""abilities": {"opening": 20}, "talent": {"pack_level": 2}"#);
    let mut p = Planner::new();
    // An ordinary move first (beyond the book).
    let long: Vec<&str> = SHUFFLE.iter().cycle().take(20).copied().collect();
    let r = run(&mut p, &book, &after(IQP, &long), &Limits::nodes(6000));
    assert!(extra(&r, "book").is_none() && extra(&r, "plancheck").is_some());
    let digest = p.state_digest();
    // A book move (own move number 0 < 8) and a referee search.
    let r = run(&mut p, &book, &Position::startpos(), &Limits::nodes(6000));
    assert_eq!(extra(&r, "book").map(|b| b.starts_with("1 realnodes=")), Some(true));
    assert!(extra(&r, "plan").is_some() && extra(&r, "plancheck").is_none());
    assert_eq!(report::check(&r.extras), Ok(()));
    assert_eq!(p.state_digest(), digest);
    let referee = profile(r#""referee": true, "talent": {"pack_level": 2}"#);
    let r = run(&mut p, &referee, &pos(MIDDLEGAME), &Limits::nodes(6000));
    assert!(extra(&r, "plan").is_none() && extra(&r, "style").is_none());
    assert_eq!(report::check(&r.extras), Ok(()));
    assert_eq!(p.state_digest(), digest);
}

#[test]
fn the_pack_check_spends_every_node() {
    let (mut checked, mut kept_all) = (0, 0);
    for level in 1..=3u8 {
        let prof = packed(level);
        for fen in [MIDDLEGAME, IQP, OVERRULED] {
            for n in [0u64, 1, 2, 50, 2000, 20_000] {
                let mut p = Planner::new();
                let r = run(&mut p, &prof, &pos(fen), &Limits::nodes(n));
                assert_eq!(r.nodes, n, "pack {level} {fen} nodes {n}");
                let last = p.last_search();
                assert_eq!(last.plan_nodes + last.check_nodes, n);
                if last.checked {
                    // The plan entered B's decision: B stopped at its cap
                    // and the check spent the rest.
                    checked += 1;
                    let b_cap = plan_search_cap(n, level);
                    assert!(last.plan_nodes <= b_cap, "{} > {b_cap}", last.plan_nodes);
                    let share = PLAN_CHECK_SHARE_PERMILLE[level as usize];
                    assert!(last.check_nodes * 1000 >= (n * share).saturating_sub(1000), "{}", last.check_nodes);
                } else {
                    // No check: B kept every node.
                    assert_eq!(last.check_nodes, 0);
                    kept_all += (n >= 50) as u32;
                }
                // The line tells whether the check ran.
                let line = extra(&r, "plancheck").unwrap();
                assert_eq!(line.starts_with("skipped "), !last.checked, "{line}");
                assert_eq!(report::check(&r.extras), Ok(()), "{:?}", r.extras);
            }
        }
    }
    assert!(checked > 0 && kept_all > 0, "checked {checked}, plan search alone {kept_all}");
}

#[test]
fn the_check_runs_only_where_the_plan_entered_the_decision() {
    // Pack 1 against pack 0 (same tables: Hash 16 is far above the table
    // of B 2000): where no check runs, B kept every node and its search
    // is the pack-0 search, line for line; where the check runs, B's best
    // got the root bonus in a position that is not decided.
    let (mut same, mut checked) = (0, 0);
    let fens = [
        MIDDLEGAME,
        IQP,
        OVERRULED,
        "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
        "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9",
        "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
        "2r3k1/pp3ppp/2n1b3/3p4/3P4/2PB1N2/P4PPP/R5K1 b - - 4 20",
    ];
    for fen in fens {
        for n in [3000u64, 8000, 20_000] {
            let position = pos(fen);
            let mut p = Planner::new();
            let r = run(&mut p, &packed(1), &position, &Limits::nodes(n));
            let last = p.last_search();
            let mut q = Planner::new();
            let plain = run(&mut q, &standard(), &position, &Limits::nodes(n));
            if last.checked {
                checked += 1;
                let plan = p.plan_state(position.side_to_move()).current.map(|h| (h.plan, h.target));
                let (best, score) = last.plan_best;
                assert!(search::gets_root_bonus(&position, plan, best), "{fen} {n}: {}", best.to_uci());
                assert!(!search::decided(score), "{fen} {n}: {score}");
                assert!(last.plan_nodes <= plan_search_cap(n, 1));
            } else {
                same += 1;
                assert_eq!(last.plan_nodes, n, "{fen} {n}");
                assert_eq!((r.best_move, r.score, &r.pv), (plain.best_move, plain.score, &plain.pv), "{fen} {n}");
                assert_eq!(extra(&r, "style"), extra(&plain, "style"));
            }
        }
    }
    assert!(same > 0 && checked > 0, "same {same}, checked {checked}");
}

#[test]
fn an_overruled_move_is_the_checks_best() {
    // 10,000 nodes: the check gets 1/8 of them (1,250), as it got 1/4 of
    // 5,000 before the check share became 125 permille (decision 11,
    // 2026-12-01).
    const N: u64 = 10_000;
    let prof = profile(r#""abilities": {"opening": 1, "focus": 20, "mental": 20}, "talent": {"pack_level": 1}"#);
    let mut p = Planner::new();
    let r = run(&mut p, &prof, &pos(OVERRULED), &Limits::nodes(N));
    assert_eq!(extra(&r, "plancheck"), Some("overruled oppplan=-"));
    let last = p.last_search();
    let best = r.best_move.unwrap();
    assert_ne!(best, last.chosen);
    assert_eq!(r.pv.first(), Some(&best));
    assert!(last.check_depth >= 1);
    assert_eq!(r.nodes, N);
    // The plan is banned for the next moves.
    let plan = PlanId::from_name(&plan_field(&r, "plan")).unwrap();
    let st = p.plan_state(Color::White);
    assert_eq!(st.banned.map(|b| b.0), Some(plan));
    // Pack 0 plays the plan search's own choice.
    let mut q = Planner::new();
    let plain = run(&mut q, &profile(r#""abilities": {"opening": 1, "focus": 20, "mental": 20}"#), &pos(OVERRULED), &Limits::nodes(N));
    assert!(extra(&plain, "plancheck").is_none());
}

#[test]
fn no_check_without_a_plan_or_with_a_single_move() {
    let prof = packed(1);
    let mut p = Planner::new();
    // Bare kings and a pawn: no plan.
    let r = run(&mut p, &prof, &pos("8/8/4k3/8/8/4K3/4P3/8 w - - 0 1"), &Limits::nodes(3000));
    assert_eq!(plan_field(&r, "plan"), "none");
    assert_eq!(plan_field(&r, "plantarget"), "-");
    assert_eq!(extra(&r, "plancheck"), Some("skipped oppplan=-"));
    assert_eq!(p.last_search().check_nodes, 0);
    assert_eq!(r.nodes, 3000);
    // A single legal move.
    let r = run(&mut p, &prof, &pos("r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4"), &Limits::nodes(3000));
    assert_eq!(r.best_move.map(|m| m.to_uci()).as_deref(), Some("e8f7"));
    assert_eq!(p.last_search().check_nodes, 0);
    assert_eq!(extra(&r, "plancheck"), Some("skipped oppplan=-"));
}

#[test]
fn info_lines_follow_the_vocabulary() {
    for level in 0..=3u8 {
        let mut p = Planner::new();
        let r = run(&mut p, &packed(level), &pos(MIDDLEGAME), &Limits::nodes(8000));
        let keys: Vec<&str> = r.extras.iter().map(|(k, _)| k.as_str()).collect();
        let mut want = vec!["family", "stop", "style", "plan"];
        if level >= 1 {
            want.push("plancheck");
        }
        want.extend(["qnodes", "stylenodes"]);
        assert_eq!(keys, want, "pack {level}");
        assert_eq!(report::check(&r.extras), Ok(()));
        let line = format!("plan={}", extra(&r, "plan").unwrap());
        let toks: Vec<&str> = line.split(' ').collect();
        assert_eq!(toks.len(), 5, "{line}");
        for (t, k) in toks.iter().zip(["plan", "plantarget", "planage", "planchange", "planfit"]) {
            assert!(t.starts_with(&format!("{k}=")), "{line}");
        }
        let name = toks[0].strip_prefix("plan=").unwrap();
        assert!(name == "none" || PlanId::from_name(name).is_some());
        let target = toks[1].strip_prefix("plantarget=").unwrap();
        assert!(
            target == "-" || target.starts_with("sq:") || target.starts_with("file:") || target.starts_with("wing:"),
            "{target}"
        );
        assert!(["planchange=0", "planchange=1"].contains(&toks[3]));
        assert!(["planfit=0", "planfit=1"].contains(&toks[4]));
    }
}

#[test]
fn the_root_bonus_goes_to_the_fitting_root_moves() {
    use crate::family::alphabeta::search::{SearchInput, TreePolicy};
    use crate::family::common::budget::Budget;
    let p = pos(IQP);
    let e = standard().effective();
    let setup = PlayerSetup::for_player(&e, &options(), false);
    let params = planner_params(&setup, e.vision, 16);
    let eval = EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights).for_player(Color::White);
    let target = Target::Square(parse_square("d5").unwrap());
    let input = SearchInput {
        position: &p,
        eval: &eval,
        params,
        noise: Noise::SILENT,
        budget: Budget::UNLIMITED,
        max_depth: 3,
        deadline: None,
        report: false,
        style: false,
        searchmoves: None,
    };
    let mut tables = Tables::new();
    let mut monitor = SilentMonitor;
    let tree = PlannerTree::new(Some((PlanId::WeakPawn, target)), PlanEval::none(Color::White), u64::MAX);
    let s = Searcher::with_tree(&input, &mut tables, &mut monitor, tree);
    let mut fitting = 0;
    for (i, r) in s.root_moves().iter().enumerate() {
        let fit = fits(PlanId::WeakPawn, target, &p, r.mv);
        fitting += fit as usize;
        let want = if fit { search::PLAN_ROOT_BONUS_CP } else { 0 };
        assert_eq!(PlannerTree::root_bonus(&s, i), want, "{}", r.mv.to_uci());
    }
    assert!(fitting >= 2, "{fitting}");
    assert_eq!(s.tree().root_fits().len(), fitting);
    // Without a plan nothing fits.
    let mut tables = Tables::new();
    let mut monitor = SilentMonitor;
    let s = Searcher::with_tree(&input, &mut tables, &mut monitor, PlannerTree::new(None, PlanEval::none(Color::White), 0));
    assert!((0..s.root_moves().len()).all(|i| PlannerTree::root_bonus(&s, i) == 0));
}
