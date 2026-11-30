"""Regression tests for the findings of the milestone 2 verification
(reports/m2-verification.md). Each test names the finding it guards.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

import common
from cec import budget, events, measure, openings, pgn, profiles
from cec.adjudication import AdjudicationSettings, Adjudicator
from cec.batch import run_batch
from cec.config import Config, ConfigError
from cec.game import job_hash, normalize_job, opening_plies, play_game, player_identity
from cec.store import RunMismatch, Store

from test_store import sample_result

TOOLS = os.path.join(os.path.dirname(common.LEAGUE), "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)


# -- stored games are never reused for other settings --------------------------------


class RunIdentityTest(common.TempDirTestCase):
    """Finding: measurement tools silently reused games played under other
    settings (a run was identified by its name and job ids only)."""

    def test_config_identity_follows_what_shapes_a_game(self):
        base = common.make_config()
        self.assertEqual(base.identity_hash(), common.make_config().identity_hash())
        for overrides in (
            {"budget": {"base_budget": common.TEST_BUDGET + 1}},
            {"budget": {"exchange_rate": {"alphabeta": 2.0}}},
            {"talent": {"budget_mult": {"alphabeta": {"stage2": 2.0}}}},
            {"adjudication": {"resign_plies": 8}},
            {"events": {"blunder_loss_cp": 150}},
            {"referee": {"base_factor": 4}},
            {"engine": {"hash_mb": 32}},
        ):
            self.assertNotEqual(base.with_overrides(overrides).identity_hash(), base.identity_hash(), overrides)
        # Paths, watchdog times and concurrency do not shape a game.
        for overrides in (
            {"engine": {"watchdog_base_s": 99.0}},
            {"run": {"concurrency": 2}},
            {"openings": {"file": "elsewhere.json"}},
        ):
            self.assertEqual(base.with_overrides(overrides).identity_hash(), base.identity_hash(), overrides)

    def test_a_run_belongs_to_one_configuration(self):
        config = common.make_config()
        with Store(self.path("r.sqlite")) as store:
            run_id = store.ensure_run("r", config)
            self.assertEqual(store.ensure_run("r", config), run_id)
            self.assertEqual(store.get_run("r")["config_hash"], config.identity_hash())
            with self.assertRaises(RunMismatch):
                store.ensure_run("r", config.with_base_budget(2 * common.TEST_BUDGET))
            other = config.with_overrides({"talent": {"budget_mult": {"alphabeta": {"stage2": 2.0}}}})
            with self.assertRaises(RunMismatch):
                store.ensure_run("r", other)
            # Another name is another run.
            self.assertNotEqual(store.ensure_run("r2", other), run_id)

    def test_job_hash_follows_everything_that_shapes_the_game(self):
        config = common.make_config()
        job = common.make_job("j", seed=5)
        base = job_hash(job, config)
        self.assertEqual(job_hash(dict(job, job_id="other", meta={"x": 1}), config), base)
        self.assertEqual(job_hash(normalize_job(job, config), config), base)
        changed = [
            dict(job, seed=6),
            dict(job, base_budget=common.TEST_BUDGET * 2),
            dict(job, referee_mode="on_demand"),
            dict(job, armageddon=True),
            dict(job, tournament="cup_final"),
            dict(job, opening=common.OPENINGS[1]),
            dict(job, white=common.player(11)),
            dict(job, black=dict(common.player(10), talent_mult_permille=2000)),
            dict(job, black=dict(common.player(10), budget_mult_permille=2000)),
            dict(job, adjudication={"resign_plies": 6}),
        ]
        hashes = {job_hash(j, config) for j in changed}
        self.assertEqual(len(hashes), len(changed))
        self.assertNotIn(base, hashes)
        talent = config.with_overrides({"talent": {"budget_mult": {"default": {"stage2": 2.0}}}})
        self.assertNotEqual(job_hash(job, talent), base)

    @common.requires_engine
    def test_a_batch_refuses_jobs_stored_under_other_settings(self):
        config = common.make_config()
        db = self.path("b.sqlite")
        jobs = [common.make_job(f"j/{i}", seed=i, adjudication={"max_plies": 8}) for i in range(2)]
        first = run_batch(jobs, config, db, "run", workers=1)
        self.assertEqual((first["played"], first["skipped"]), (2, 0))
        # The same jobs again: skipped, nothing else.
        again = run_batch(jobs, config, db, "run", workers=1)
        self.assertEqual((again["played"], again["skipped"]), (0, 2))
        # Another B in the configuration: the run itself refuses.
        with self.assertRaises(ConfigError):
            run_batch(jobs, config.with_base_budget(2 * common.TEST_BUDGET), db, "run", workers=1)
        # The same ids with another budget multiplier of one player (what a
        # changed talent multiplier amounts to): not skipped, refused.
        boosted = [dict(job, white=dict(job["white"], talent_mult_permille=2000)) for job in jobs]
        with self.assertRaises(ConfigError) as caught:
            run_batch(boosted, config, db, "run", workers=1)
        self.assertIn("other settings", str(caught.exception))
        with Store(db, readonly=True) as store:
            run_id = store.get_run("run")["id"]
            self.assertEqual(len(store.games(run_id)), 2)
            stored = store.finished_job_hashes(run_id)
            self.assertEqual(stored, {job["job_id"]: job_hash(job, config) for job in jobs})
        # Under a new run name the changed jobs are played.
        fresh = run_batch(boosted, config, db, "run-boosted", workers=1)
        self.assertEqual((fresh["played"], fresh["skipped"]), (2, 0))

    def test_tool_run_names_follow_the_settings(self):
        class Args:
            config = None
            base_budget = 400
            family = "baseline"
            referee_family = None
            seed = 2026
            jobs = 1
            quiet = True
            db = None
            report = None
            date = None
            openings = None
            allow_build_change = False
            allow_stale_openings = True

        args = Args()
        args.openings = self.path("openings.json")
        openings.save_set({"meta": {"count": 1}, "openings": [common.OPENINGS[0]]}, args.openings)
        a = measure.Context(args, "t").run_name("talent")
        self.assertEqual(a, measure.Context(args, "t").run_name("talent"))
        self.assertTrue(a.startswith("talent-"))
        self.assertNotEqual(a, measure.Context(args, "t").run_name("talent", "on_demand"))
        args.base_budget = 800
        b = measure.Context(args, "t").run_name("talent")
        self.assertNotEqual(a, b)
        args.seed = 7
        self.assertNotEqual(b, measure.Context(args, "t").run_name("talent"))
        # A changed talent multiplier in the configuration file (the case of
        # the verifier's report) gives another run as well.
        with open(Config.load().path, "r", encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("stage3 = 2.0", text)
        other = self.path("league.toml")
        with open(other, "w", encoding="utf-8") as handle:
            handle.write(text.replace("stage3 = 2.0", "stage3 = 3.0"))
        os.makedirs(self.path("config"), exist_ok=True)
        args.seed = 2026
        args.base_budget = 400
        args.config = other
        self.assertNotEqual(a, measure.Context(args, "t").run_name("talent"))


# -- openings -------------------------------------------------------------------------


class OpeningRulesTest(common.TempDirTestCase):
    """Findings: odd ply counts in the opening set; a set made by another
    referee was measured on; matches wrapped around the opening list."""

    def test_pair_jobs_never_use_an_opening_twice(self):
        ops = common.OPENINGS[:2]
        jobs = measure.pair_jobs("m", common.player(10), common.player(12), 4, ops, 1)
        self.assertEqual(len({job["opening"]["fen"] for job in jobs}), 2)
        with self.assertRaises(ConfigError) as caught:
            measure.pair_jobs("m", common.player(10), common.player(12), 6, ops, 1)
        self.assertIn("different openings", str(caught.exception))
        self.assertEqual(measure.max_match_games(ops), 4)
        self.assertEqual(measure.max_match_games([{}] * 2000), measure.MAX_MATCH_GAMES)

    def test_extension_rule(self):
        many = [{}] * 800
        few = [{}] * 240
        lines = (40.0, 250.0)
        # The verifier's examples: +80 [38, 125] and +290 [219, 390] were
        # not extended by the old rule.
        self.assertEqual(measure.extended_games(400, 38.0, 125.0, lines, many), 800)
        self.assertEqual(measure.extended_games(400, 219.0, 390.0, lines, many), 800)
        self.assertEqual(measure.extended_games(800, 219.0, 390.0, lines, many), 1600)
        self.assertIsNone(measure.extended_games(1600, 219.0, 390.0, lines, many))
        # Clear of both lines: judged as it stands.
        self.assertIsNone(measure.extended_games(400, 60.0, 130.0, lines, many))
        self.assertIsNone(measure.extended_games(400, -20.0, 30.0, lines, many))
        self.assertIsNone(measure.extended_games(400, 260.0, 400.0, lines, many))
        # An unknown or infinite interval straddles.
        self.assertEqual(measure.extended_games(4, None, None, lines, many), 8)
        self.assertEqual(measure.extended_games(4, -182.0, float("inf"), lines, many), 8)
        # Not more than two games per opening.
        self.assertEqual(measure.extended_games(400, 38.0, 125.0, lines, few), 480)
        self.assertIsNone(measure.extended_games(480, 38.0, 125.0, lines, few))
        self.assertIn("오프닝", measure.extension_verdict(480, 38.0, 125.0, lines, few))
        self.assertIn("1,600", measure.extension_verdict(1600, 38.0, 125.0, lines, many))
        self.assertEqual(measure.extension_verdict(400, 60.0, 130.0, lines, many), "")
        # The referee criterion is a score line.
        self.assertEqual(measure.extended_games(200, 0.71, 0.80, (0.76,), many), 400)
        self.assertIsNone(measure.extended_games(200, 0.78, 0.86, (0.76,), many))

    def test_a_set_of_another_referee_or_binary_is_not_measured_on(self):
        config = Config.load()
        build = {"binary_sha256": "a" * 64}
        nodes = 8 * config.base_budget
        good = {"meta": {"referee_family": "alphabeta", "engine_binary": "a" * 64, "final_nodes": nodes}, "openings": []}
        self.assertEqual(measure.opening_set_problems(good, config, build), [])
        wrong_family = {"meta": dict(good["meta"], referee_family="baseline"), "openings": []}
        self.assertEqual(len(measure.opening_set_problems(wrong_family, config, build)), 1)
        old_binary = {"meta": dict(good["meta"], engine_binary="b" * 64), "openings": []}
        self.assertEqual(len(measure.opening_set_problems(old_binary, config, build)), 1)
        verified = {
            "meta": dict(good["meta"], engine_binary="b" * 64, final_nodes=1, verified_binary="a" * 64,
                         verified_final_nodes=nodes),
            "openings": [],
        }
        self.assertEqual(measure.opening_set_problems(verified, config, build), [])
        # A referee family override is what counts.
        baseline = config.with_overrides({"referee": {"family": "baseline"}})
        self.assertEqual(measure.opening_set_problems(wrong_family, baseline, build), [])

    def test_a_set_checked_at_another_b_is_not_measured_on(self):
        config = Config.load()
        build = {"binary_sha256": "a" * 64}
        meta = {"referee_family": "alphabeta", "engine_binary": "a" * 64, "final_nodes": 8 * config.base_budget}
        self.assertEqual(measure.opening_set_problems({"meta": meta, "openings": []}, config, build), [])
        # Made at another B, or never told which referee nodes it used.
        for wrong in (dict(meta, final_nodes=8 * 20000), {k: v for k, v in meta.items() if k != "final_nodes"}):
            problems = measure.opening_set_problems({"meta": wrong, "openings": []}, config, build)
            self.assertEqual(len(problems), 1)
            self.assertIn("referee nodes", problems[0])
        # The last verification counts, not the generation.
        verified = dict(meta, final_nodes=8 * 20000, verified_binary="a" * 64, verified_final_nodes=8 * config.base_budget)
        self.assertEqual(measure.opening_set_problems({"meta": verified, "openings": []}, config, build), [])
        # A tool playing at another B (--base-budget) still wants the league's set.
        other_b = config.with_base_budget(60000)
        self.assertEqual(
            measure.opening_set_problems({"meta": meta, "openings": []}, other_b, build, base_budget=config.base_budget),
            [],
        )
        self.assertEqual(len(measure.opening_set_problems({"meta": meta, "openings": []}, other_b, build)), 1)

    @common.requires_engine
    def test_verify_drops_what_the_referee_no_longer_accepts(self):
        config = common.make_config(300)
        made = openings.generate_set(config, 4, seed=3, workers=1)
        self.assertTrue(all(o["plies"] % 2 == 0 and o["fen"].split()[1] == "w" for o in made["openings"]))
        checked, report = openings.verify_set(made, config)
        self.assertEqual((report["kept"], report["dropped"], report["largest_change_cp"]), (4, [], 0))
        self.assertEqual(checked["openings"], made["openings"])
        self.assertEqual(checked["meta"]["verified_binary"], made["meta"]["engine_binary"])
        # A lost position and a line of five plies are dropped; ids stay.
        bad = {"meta": dict(made["meta"]), "openings": list(made["openings"])}
        bad["openings"].append(
            {"id": 90, "fen": "x", "moves": "e2e4 d7d5 f1a6 b8a6", "plies": 4, "ref_cp": 0}
        )
        bad["openings"].append({"id": 91, "fen": "x", "moves": "e2e4 e7e5 g1f3 b8c6 f1c4", "plies": 5, "ref_cp": 0})
        checked, report = openings.verify_set(bad, config)
        self.assertEqual([o["id"] for o in checked["openings"]], [o["id"] for o in made["openings"]])
        self.assertEqual([d["id"] for d in report["dropped"]], [90, 91])
        self.assertEqual(checked["meta"]["verified_dropped"], 2)
        # Verifying in place never shrinks a set below --min-count.
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "set.json")
            openings.save_set(bad, path)
            with open(path, "rb") as handle:
                before = handle.read()
            argv = ["--verify", "--file", path, "--base-budget", "300", "--referee-family", common.TEST_FAMILY]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(openings.main(argv + ["--min-count", "5"]), 1)
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), before)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(openings.main(argv + ["--min-count", "4"]), 0)
            self.assertEqual(len(openings.load_set(path)["openings"]), 4)

    def test_odd_lengths_are_not_generated(self):
        class Probe(openings.OpeningGenerator):
            def __init__(self, low, high):  # no engine needed
                self.min_plies, self.max_plies = low, high
                self.lengths = [n for n in range(low, high + 1) if n % 2 == 0]

        self.assertEqual(Probe(4, 8).lengths, [4, 6, 8])
        self.assertEqual(Probe(3, 7).lengths, [4, 6])


# -- adjudication plies -----------------------------------------------------------------


class GamePlyTest(unittest.TestCase):
    """Finding: adjudication counted plies from the opening position, not
    from move 1 of the game."""

    def test_opening_plies_from_the_fen(self):
        self.assertEqual(opening_plies("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"), 0)
        self.assertEqual(opening_plies(common.OPENINGS[0]["fen"]), 2)
        self.assertEqual(opening_plies(common.OPENINGS[3]["fen"]), 3)
        self.assertEqual(opening_plies("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 5"), 8)
        self.assertEqual(opening_plies("8/8/8/8/8/8/8/K6k b - -"), 1)
        self.assertEqual(opening_plies("8/8/8/8/8/8/8/K6k w - - 0 x"), 0)

    def test_the_draw_rule_counts_game_plies(self):
        # What the runner now feeds the adjudicator: the ply of the game.
        # With an 8-ply opening the earliest draw (ply 96 of the game: 80
        # plies, then 16 in a row) is 88 plies after it.
        settings = AdjudicationSettings({})
        adjudicator = Adjudicator(settings)
        own = {"w": 0, "b": 0}
        offset = 8
        verdict_at = None
        for played in range(1, 200):
            candidate = adjudicator.update(offset + played, 0, own)
            if candidate is not None:
                verdict_at = played
                break
        self.assertEqual(verdict_at, 88)

    def test_normalized_jobs_carry_the_opening_plies(self):
        config = common.make_config()
        job = normalize_job(common.make_job("p", opening=3), config)
        self.assertEqual(job["opening"]["plies"], 3)


# -- engine errors and profiles ---------------------------------------------------------


class ProfileRulesTest(unittest.TestCase):
    """Findings: a profile without a family was budgeted as alpha-beta and
    played as baseline; repaired profiles left no trace; extra options of a
    CEC player were not part of its identity."""

    def test_a_profile_without_family_is_refused(self):
        config = common.make_config()
        nofam = {"name": "nofamily", "abilities": {"calc": 10}}
        with self.assertRaises(ConfigError) as caught:
            normalize_job(common.make_job("x", white={"profile": nofam}), config)
        self.assertIn("family", str(caught.exception))
        with self.assertRaises(ConfigError):
            budget.player_budget(nofam, config)
        with self.assertRaises(ConfigError):
            profiles.family_of({"family": ""})
        self.assertEqual(profiles.family_of({"family": "baseline"}), "baseline")

    def test_profiles_the_engine_would_repair_are_refused(self):
        good = profiles.make_profile("g", "alphabeta", 10, talent=profiles.talent_block(2, flaw="endgame"))
        good["eval_weights"] = {"mobility": 1500}
        good["unknown_key"] = [1, 2]
        self.assertEqual(profiles.profile_problems(good), [])
        for path, value in (
            (("abilities", "vision"), 21),
            (("abilities", "focus"), 0),
            (("abilities", "memory"), "high"),
            (("abilities", "calc"), True),
            (("personality", "aggression"), 201),
            (("personality", "trade"), 1.5),
            (("talent", "stage"), 4),
            (("talent", "pack_level"), -1),
            (("talent", "flaw"), "lazy"),
            (("talent", "style_window_cp"), 10),
            (("eval_weights", "mobility"), 4001),
        ):
            bad = json.loads(json.dumps(good))
            bad[path[0]][path[1]] = value
            self.assertEqual(len(profiles.profile_problems(bad)), 1, path)
            with self.assertRaises(ConfigError):
                profiles.validate_profile(bad)
        for key, value in (("abilities", 7), ("talent", []), ("referee", "yes"), ("name", 5), ("family", 3)):
            bad = dict(good)
            bad[key] = value
            self.assertTrue(profiles.profile_problems(bad), key)
        # Every profile the runner makes itself is clean.
        for profile in profiles.test_profiles().values():
            profiles.validate_profile(profile)

    def test_the_identity_of_a_cec_player_includes_its_launch_settings(self):
        config = common.make_config()
        plain = normalize_job(common.make_job("a"), config)["white"]
        self.assertEqual(player_identity(plain), plain["profile"])
        tuned = normalize_job(
            common.make_job("b", white=dict(common.player(10), options={"Hash": 64})), config
        )["white"]
        self.assertEqual(player_identity(tuned)["runner"], {"options": {"Hash": 64}})
        other = normalize_job(
            common.make_job("c", white=dict(common.player(10), command=["/somewhere/else"])), config
        )["white"]
        fixed = normalize_job(
            common.make_job("d", white=dict(common.player(10), clock="fixed_nodes", nodes_per_move=500)), config
        )["white"]
        hashes = {profiles.profile_hash(player_identity(p)) for p in (plain, tuned, other, fixed)}
        self.assertEqual(len(hashes), 4)


@common.requires_engine
class EngineErrorRecordTest(common.TempDirTestCase):
    """Finding: 'info string internal error' lines were dropped."""

    def test_an_internal_error_line_is_recorded_as_an_engine_error(self):
        config = common.make_config()
        job = common.make_job(
            "internal", white=common.fake_player("internal", 2), adjudication={"max_plies": 10}
        )
        game = play_game(job, config)
        # The engine answered with a legal move: the game goes on ...
        self.assertEqual((game["termination"], game["attempts"]), ("move_cap", 1))
        # ... but the error is on record, at the ply of White's second move.
        self.assertEqual(len(game["errors"]), 1)
        error = game["errors"][0]
        self.assertEqual((error["kind"], error["side"], error["ply"]), ("internal_error", "w", 3))
        self.assertIn("internal error", error["detail"])
        self.assertIn("internal_error", measure.ERROR_KINDS)
        # It is stored and counted by the error summary of the tools.
        with Store(self.path("e.sqlite")) as store:
            run_id = store.ensure_run("r", config)
            store.save_game(run_id, game)
            self.assertEqual(measure.error_summary(store, run_id)["internal_error"], 1)

    def test_settings_the_engine_repairs_are_refused(self):
        # Hash beyond the engine's range: the engine would clamp it and
        # play with other tables than the configuration says.
        config = common.make_config(engine={"hash_mb": 4096})
        with self.assertRaises(ConfigError) as caught:
            play_game(common.make_job("hash", adjudication={"max_plies": 6}), config)
        self.assertIn("clamped", str(caught.exception))


# -- events -----------------------------------------------------------------------------


class SacrificeAtTheEndTest(unittest.TestCase):
    """Finding: a sacrifice that ends the game within one ply of the last
    capture was never reported."""

    START = "5r1k/6pp/7N/8/2Q5/8/8/6K1 w - - 0 1"
    # 1.Qg8+ Rxg8 2.Nf7# (the queen is gone, mate is on the board).
    FENS = (
        "5rQk/6pp/7N/8/8/8/8/6K1 b - - 1 1",
        "6rk/6pp/7N/8/8/8/8/6K1 w - - 0 2",
        "6rk/5Npp/8/8/8/8/8/6K1 b - - 1 2",
    )

    def detect(self, scores, recheck=lambda ply: (31998, 31999)):
        settings = events.EventSettings({})
        plies = [("w", scores[0], self.FENS[0]), ("b", scores[1], self.FENS[1]), ("w", scores[2], self.FENS[2])]
        return events.detect_events(settings, 31998, self.START, plies, recheck=recheck)

    def test_queen_sacrifice_followed_by_mate(self):
        found = self.detect((31999, 31999, events.MATE_CP))
        sacrifices = [(e["kind"], e["side"], e["ply"], e["confirmed"]) for e in found if e["kind"] == "sacrifice"]
        self.assertEqual(sacrifices, [("sacrifice", "w", 1, True)])
        self.assertEqual(found[0]["data"]["material_drop"], 9)

    def test_without_the_mate_the_exchange_may_still_be_running(self):
        # The same moves with an ordinary score at the end: one quiet ply
        # is not enough, exactly as before.
        found = self.detect((31999, 31999, 31999))
        self.assertEqual([e for e in found if e["kind"] == "sacrifice"], [])

    def test_the_loser_does_not_sacrifice_by_being_mated(self):
        settings = events.EventSettings({})
        # Black gives the rook for nothing and is mated: no sacrifice.
        plies = [("b", 600, "6k1/8/8/8/8/8/8/R5K1 w - - 0 1"), ("w", events.MATE_CP, "R5k1/8/8/8/8/8/8/6K1 b - - 0 1")]
        found = events.detect_events(settings, 100, "r5k1/8/8/8/8/8/8/R5K1 b - - 0 1", plies)
        self.assertEqual([e for e in found if e["kind"] == "sacrifice"], [])


# -- signature style and the referee's pack ------------------------------------------------


class SignatureStyleTest(unittest.TestCase):
    """Finding: nothing raised the largest personality axis to +-2 and the
    test talents were neutral."""

    def test_the_largest_axis_goes_to_two_with_its_sign(self):
        born = profiles.make_profile(
            "t",
            personality_values={"aggression": 60, "trade": -90, "contempt": 30},
            talent=profiles.talent_block(2, flaw="none"),
        )
        awake = profiles.apply_signature_style(born)
        self.assertEqual(awake["personality"]["trade"], -200)
        self.assertEqual(awake["personality"]["aggression"], 60)
        self.assertEqual(awake["base_personality"]["trade"], -90)
        self.assertEqual(awake["talent"]["style_window_cp"], 30)
        self.assertEqual(born["personality"]["trade"], -90)  # the argument is not changed
        profiles.validate_profile(awake)
        # Applying it again changes nothing; removing it restores the player.
        self.assertEqual(profiles.apply_signature_style(awake), awake)
        back = profiles.remove_signature_style(awake)
        self.assertEqual(back["personality"], born["personality"])
        self.assertNotIn("base_personality", back)

    def test_ties_zero_and_ordinary_players(self):
        tie = profiles.make_profile(
            "t", personality_values={"structure": -50, "materialism": 50}, talent=profiles.talent_block(1)
        )
        self.assertEqual(profiles.signature_axis(tie), ("materialism", 1))
        self.assertEqual(profiles.apply_signature_style(tie)["personality"]["materialism"], 200)
        neutral = profiles.make_profile("n", talent=profiles.talent_block(3, flaw="endgame"))
        self.assertEqual(profiles.signature_axis(neutral), (None, 0))
        raised = profiles.apply_signature_style(neutral)
        self.assertTrue(all(v == 0 for v in raised["personality"].values()))
        ordinary = profiles.make_profile("o", personality_values={"aggression": 150})
        self.assertEqual(profiles.apply_signature_style(ordinary), ordinary)
        dormant = profiles.make_profile("d", personality_values={"aggression": 150}, talent=profiles.talent_block(0))
        self.assertEqual(profiles.apply_signature_style(dormant), dormant)

    def test_the_test_talents_carry_a_signature_axis(self):
        players = profiles.test_profiles()
        self.assertEqual(players["awakened2"]["personality"]["aggression"], 200)
        self.assertEqual(players["awakened3"]["personality"]["trade"], -200)
        for name in ("awakened2", "awakened3"):
            path = os.path.join(Config.load().root, "profiles", "test", f"{name}.json")
            self.assertEqual(profiles.load_profile(path), players[name])
            self.assertEqual(max(abs(v) for v in players[name]["personality"].values()), 200)

    def test_the_referee_has_the_pack_whenever_a_stage_two_player_takes_part(self):
        base = profiles.test_profiles()["referee"]
        standard = profiles.make_profile("s")
        # A stage-2 talent whose own pack was switched off still meets a
        # referee with the pack (spec: "심판도 알파베타 가문 팩을 켠다").
        weak2 = profiles.make_profile("w2", talent=profiles.talent_block(2, pack=0))
        self.assertEqual(profiles.referee_profile_for(base, [standard, weak2])["talent"]["pack_level"], 2)
        weak3 = profiles.make_profile("w3", talent=profiles.talent_block(3, pack=1))
        self.assertEqual(profiles.referee_profile_for(base, [weak3, weak2])["talent"]["pack_level"], 3)
        strong2 = profiles.make_profile("s2", talent=profiles.talent_block(2, pack=3))
        self.assertEqual(profiles.referee_profile_for(base, [strong2])["talent"]["pack_level"], 3)
        stage1 = profiles.make_profile("g", talent=profiles.talent_block(1, pack=3))
        self.assertNotIn("talent", profiles.referee_profile_for(base, [stage1, standard]))

    def test_the_rule_never_lowers_the_pack_of_the_given_referee(self):
        base = dict(profiles.test_profiles()["referee"])
        base["talent"] = profiles.talent_block(0, 3, "none")
        weak2 = profiles.make_profile("w2", talent=profiles.talent_block(2, pack=0))
        self.assertEqual(profiles.referee_profile_for(base, [weak2])["talent"]["pack_level"], 3)
        self.assertEqual(profiles.referee_profile_for(base, [])["talent"]["pack_level"], 3)
        plain = profiles.test_profiles()["referee"]
        self.assertEqual(profiles.referee_profile_for(plain, [weak2])["talent"]["pack_level"], 2)


# -- referee flip sample ------------------------------------------------------------------


class FlipSampleTest(common.TempDirTestCase):
    """Finding: the flip check sampled the same game several times."""

    def test_a_game_stored_by_several_runs_is_taken_once(self):
        import m2_referee

        config = common.make_config()
        db = self.path("src.sqlite")
        with Store(db) as store:
            for run in ("repro-A", "repro-B", "repro-C"):
                run_id = store.ensure_run(run, config)
                store.save_game(run_id, sample_result("repro/00002"))
                other = sample_result("repro/00003")
                other["moves"][3]["move"] = "g8f6"
                store.save_game(run_id, other)
            run_id = store.ensure_run("referee-flips-abc", config)
            store.save_game(run_id, sample_result("flip/x"))
        games, duplicates, foreign = m2_referee.collect_adjudicated([db], self.path("own.sqlite"))
        self.assertEqual((len(games), duplicates, foreign), (2, 4, 0))
        self.assertEqual(len({g["identity"] for g in games}), 2)
        # The referee profile of the adjudicated game comes along.
        self.assertTrue(all(g["referee_profile"]["referee"] for g in games))
        # Games of another engine binary are left out on request.
        games, _, foreign = m2_referee.collect_adjudicated([db], self.path("own.sqlite"), "0" * 64)
        self.assertEqual((games, foreign), ([], 6))


class DrawFlipRuleTest(common.TempDirTestCase):
    """Spec "심판 검증" (2026-11-30): draws adjudicated under the current
    rule only, pooled from every measurement database of milestones 2 and
    3; fewer than 200 are judged at the same share (5%, rounded down) from
    59 on, when every collected draw was played on."""

    def test_allowance(self):
        import m2_referee as tool

        self.assertIsNone(tool.flip_allowance("resign", 499, 600))
        self.assertEqual(tool.flip_allowance("resign", 500, 900), (5, 500))
        self.assertEqual(tool.flip_allowance("draw", 200, 450), (10, 200))
        self.assertEqual(tool.flip_allowance("draw", 120, 120), (6, 120))  # the example of the decision memo
        self.assertEqual(tool.flip_allowance("draw", 199, 199), (9, 199))
        self.assertEqual(tool.flip_allowance("draw", 59, 59), (2, 59))
        self.assertIsNone(tool.flip_allowance("draw", 58, 58))  # below the floor
        self.assertIsNone(tool.flip_allowance("draw", 18, 18))
        self.assertIsNone(tool.flip_allowance("draw", 150, 180))  # replays still missing
        self.assertEqual(tool.flip_allowance("draw", 300, 300), (15, 300))
        self.assertTrue(tool.certain_failure("draw", 11))
        self.assertFalse(tool.certain_failure("draw", 10))
        self.assertTrue(tool.certain_failure("resign", 6))

    def test_only_draws_of_the_current_rule(self):
        import m2_referee as tool

        config = common.make_config()
        current = tool.current_draw_rule(config)
        self.assertEqual(current, (80, 10, 100, 16))
        new_rule = AdjudicationSettings(config.adjudication).as_dict()
        old_rule = dict(new_rule, draw_own_cp=50, draw_plies=20)
        self.assertEqual(tool.stored_draw_rule(new_rule), current)
        self.assertNotEqual(tool.stored_draw_rule(old_rule), current)
        # A stored rule with a value missing is never the current rule.
        self.assertNotEqual(tool.stored_draw_rule({k: v for k, v in new_rule.items() if k != "draw_plies"}), current)
        self.assertNotEqual(tool.stored_draw_rule(None), current)
        # The pool carries each game's stored rule.
        db = self.path("src.sqlite")
        with Store(db) as store:
            run_id = store.ensure_run("band-x", config)
            for job, rule in (("a", new_rule), ("b", old_rule)):
                game = sample_result(job, "1/2-1/2")
                game["termination"] = "adjudication_draw"
                game["winner"] = None
                game["adjudication"] = rule
                game["moves"][3]["move"] = "g8f6" if job == "a" else "d7d6"
                store.save_game(run_id, game)
        games, _, _ = tool.collect_adjudicated([db], self.path("own.sqlite"))
        kept = [g["key"] for g in games if tool.stored_draw_rule(g["adjudication"]) == current]
        self.assertEqual(kept, ["src/band-x/a"])

    def test_default_sources_cover_both_milestones(self):
        import m2_referee as tool

        root = self.path("root")
        for milestone, name in (("m2", "band"), ("m3", "league"), ("m1", "perft")):
            os.makedirs(os.path.join(root, "data", milestone), exist_ok=True)
            with open(os.path.join(root, "data", milestone, f"{name}.sqlite"), "w"):
                pass
        found = [os.path.relpath(p, root) for p in tool.default_sources(root)]
        self.assertEqual(found, [os.path.join("data", "m2", "band.sqlite"), os.path.join("data", "m3", "league.sqlite")])


class BandDrawRateTest(unittest.TestCase):
    """Spec condition 2 of B (2026-11-30): m2_band judges the draw rate on
    the games between players of the same level, 5-40%."""

    def test_levels_of_the_test_profiles(self):
        import m2_band as tool

        root = os.path.dirname(common.LEAGUE)
        self.assertEqual(tool.DRAW_RANGE, (0.05, 0.40))
        levels = {
            name: tool.profile_level(profiles.load_profile(os.path.join(root, "profiles", "test", f"{name}.json")))
            for name in ("all5", "standard", "all15", "attacker")
        }
        self.assertEqual(levels, {"all5": 5, "standard": 10, "all15": 15, "attacker": 10})
        self.assertIsNone(tool.profile_level({"abilities": {"calc": 12, "vision": 10}}))
        self.assertIsNone(tool.profile_level({}))


# -- stability against Stockfish through an external UCI tool ---------------------------------


class ExternalStabilityToolTest(common.TempDirTestCase):
    """Finding: the stability condition was only partly tooled (no run of
    Stockfish games through an external UCI tool, 500 self-play games by
    default instead of 5,000)."""

    def test_the_self_play_tool_asks_for_the_full_condition(self):
        import m2_stability

        self.assertEqual(m2_stability.REQUIRED_GAMES, 5000)

    def test_game_plans_are_deterministic_and_cover_every_limit(self):
        import m2_stockfish_external as tool

        self.assertEqual(tool.REQUIRED_GAMES, 1000)
        ladder = [1500, 1900, 2300]
        plans = [tool.plan_game(i, 7, "alphabeta", common.OPENINGS, ladder, 20000, 400) for i in range(40)]
        again = [tool.plan_game(i, 7, "alphabeta", common.OPENINGS, ladder, 20000, 400) for i in range(40)]
        self.assertEqual(plans, again)
        self.assertNotEqual(plans, [tool.plan_game(i, 8, "alphabeta", common.OPENINGS, ladder, 20000, 400) for i in range(40)])
        self.assertEqual({p["mode"] for p in plans}, set(tool.MODES))
        self.assertEqual({p["cec_white"] for p in plans}, {True, False})
        self.assertTrue({p["stockfish_elo"] for p in plans} >= {None, 1500})
        self.assertTrue(any(profiles.talent_stage(p["profile"]) >= 2 for p in plans))
        for plan in plans:
            profiles.validate_profile(plan["profile"])
            self.assertEqual(plan["profile"]["family"], "alphabeta")

    @common.requires_engine
    def test_two_games_through_python_chess(self):
        try:
            import chess.engine  # noqa: F401
        except ImportError:
            self.skipTest("python-chess not installed (it is a development aid only)")
        import m2_stockfish_external as tool
        from cec import stockfish

        config = common.make_config()
        if not stockfish.stockfish_available(config):
            self.skipTest("Stockfish is not installed")
        settings = {
            "engine": config.engine_path,
            "stockfish": config.stockfish_path,
            "hash_mb": 16,
            "base_budget": 500,
            "stockfish_nodes": 500,
            "max_plies": 30,
            "watchdog_s": 30.0,
        }
        for index in (0, 3):  # fixed nodes, real clock
            plan = tool.plan_game(index, 11, "alphabeta", common.OPENINGS, [1500], 500, 400)
            record = tool.play_one(plan, settings)
            self.assertEqual(record["errors"], [], record)
            self.assertNotEqual(record["termination"], "tool_failure", record)
            self.assertGreater(record["cec_moves"], 0)
            self.assertEqual(record["mode"], tool.MODES[index % len(tool.MODES)])


# -- PGN ----------------------------------------------------------------------------------


@common.requires_engine
class PgnExportTest(common.TempDirTestCase):
    """Spec "기록과 통계": a stored game can be exported as PGN."""

    def test_export_round_trip(self):
        config = common.make_config()
        db = self.path("p.sqlite")
        jobs = [common.make_job(f"pgn/{i}", opening=i * 3, seed=i, adjudication={"max_plies": 14}) for i in range(2)]
        run_batch(jobs, config, db, "pgn-run", workers=1)
        text = pgn.export_pgn(db, "pgn-run")
        self.assertEqual(text.count('[Event "pgn-run"]'), 2)
        self.assertIn('[SetUp "1"]', text)
        self.assertIn(f'[FEN "{common.OPENINGS[3]["fen"]}"]', text)
        self.assertIn("2... ", text)  # the second game starts with Black's second move
        one = pgn.export_pgn(db, "pgn-run", "pgn/0", comments=False)
        self.assertNotIn("{", one)
        with self.assertRaises(ConfigError):
            pgn.export_pgn(db, "no-such-run")
        with self.assertRaises(ConfigError):
            pgn.export_pgn(db, "pgn-run", "no-such-job")
        try:
            import chess.pgn
        except ImportError:
            self.skipTest("python-chess not installed (it is a development aid only)")
        import io

        with Store(db, readonly=True) as store:
            run_id = store.get_run("pgn-run")["id"]
            stored = {g["job_id"]: [m["move"] for m in store.moves(g["id"])] for g in store.games(run_id)}
        handle = io.StringIO(text)
        for job in jobs:
            parsed = chess.pgn.read_game(handle)
            self.assertEqual(parsed.errors, [])
            self.assertEqual(parsed.headers["Round"], job["job_id"])
            self.assertEqual([m.uci() for m in parsed.mainline_moves()], stored[job["job_id"]])
        # A game continued from prefix moves is exported from the position
        # in which play started.
        first = stored["pgn/0"]
        played_on = common.make_job("pgn/on", opening=0, seed=5, adjudication={"max_plies": 20})
        played_on["prefix_moves"] = first[:5]
        run_batch([played_on], config, db, "pgn-on", workers=1)
        parsed = chess.pgn.read_game(io.StringIO(pgn.export_pgn(db, "pgn-on")))
        self.assertEqual(parsed.errors, [])
        board = chess.Board(common.OPENINGS[0]["fen"])
        for uci in first[:5]:
            board.push_uci(uci)
        self.assertEqual(parsed.headers["FEN"], board.fen())
        self.assertEqual(len(list(parsed.mainline_moves())), 20 - 2 - 5)


# -- batch workers ------------------------------------------------------------------------


@common.requires_engine
@unittest.skipUnless(sys.platform.startswith("linux"), "process inspection through /proc")
class OrphanedWorkersTest(common.TempDirTestCase):
    """Finding: killing only the batch process left its workers behind."""

    @staticmethod
    def group_members(pgid):
        members = []
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat", "r", encoding="utf-8", errors="replace") as handle:
                    fields = handle.read().rsplit(")", 1)[1].split()
            except OSError:
                continue
            # fields[0] is the state, fields[2] the process group.
            if int(fields[2]) == pgid and fields[0] != "Z":
                members.append(int(name))
        return members

    def test_workers_end_when_the_batch_process_is_killed(self):
        jobs = [
            {
                "job_id": f"k/{i}",
                "white": common.player(10),
                "black": common.player(10),
                "opening": common.OPENINGS[i % 4],
                "seed": i,
                "base_budget": 20000,
                "referee_mode": "off",
            }
            for i in range(8)
        ]
        jobs_file = self.path("jobs.json")
        with open(jobs_file, "w", encoding="utf-8") as handle:
            json.dump(jobs, handle)
        command = [
            sys.executable, "-m", "cec", "batch", jobs_file, "--db", self.path("k.sqlite"),
            "--run", "k", "--jobs", "2", "--quiet", "--referee-family", common.TEST_FAMILY,
        ]
        parent = subprocess.Popen(
            command, cwd=common.LEAGUE, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        try:
            # Wait until the two workers and their engines are running.
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and len(self.group_members(parent.pid)) < 6:
                time.sleep(0.2)
            self.assertGreaterEqual(len(self.group_members(parent.pid)), 6, "the batch did not start")
            parent.kill()  # the parent only, not its process group
            parent.wait(timeout=10)
            deadline = time.monotonic() + 20
            left = self.group_members(parent.pid)
            while left and time.monotonic() < deadline:
                time.sleep(0.25)
                left = self.group_members(parent.pid)
            self.assertEqual(left, [], "worker or engine processes outlived the batch process")
        finally:
            try:
                os.killpg(parent.pid, 9)
            except OSError:
                pass

    def test_generator_workers_end_when_the_generator_is_killed(self):
        # The opening generator has the same pool of workers, each with a
        # referee process of its own.
        command = [
            sys.executable, "-m", "cec", "openings", "--count", "50", "--seed", "3", "--jobs", "2",
            "--base-budget", "20000", "--referee-family", common.TEST_FAMILY, "--out", self.path("o.json"),
        ]
        parent = subprocess.Popen(
            command, cwd=common.LEAGUE, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        try:
            # The generator, two workers and their two referee engines.
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and len(self.group_members(parent.pid)) < 5:
                time.sleep(0.2)
            self.assertGreaterEqual(len(self.group_members(parent.pid)), 5, "the generator did not start")
            parent.kill()
            parent.wait(timeout=10)
            deadline = time.monotonic() + 20
            left = self.group_members(parent.pid)
            while left and time.monotonic() < deadline:
                time.sleep(0.25)
                left = self.group_members(parent.pid)
            self.assertEqual(left, [], "generator workers outlived the generator")
        finally:
            try:
                os.killpg(parent.pid, 9)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
