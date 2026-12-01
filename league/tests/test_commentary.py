"""Commentary: detection, Korean text, templates, caps, cutting a game short
(docs/m5-spectator.md 12, 16.2)."""

import copy
import json
import sqlite3
import unittest

import common
import spectator as sp
from cec import commentary
from cec.broadcast import state as statemod
from cec.broadcast import views
from cec.broadcast import visibility as gate
from cec.commentary import detect, korean

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
ENDGAME = "8/5k2/8/8/8/8/2R5/4K3 w - - 0 1"


def player(key, name, family="alphabeta", personality=None, stage=0, state="normal", since=None):
    return {"key": key, "name": name, "family": family, "personality": personality or {}, "stage": stage,
            "state": state, "awakened_since": since, "awakened": stage >= 1}


def moves(count, **per_ply):
    """`count` plies; keyword values are {ply: {field: value}}."""
    out = []
    for ply in range(1, count + 1):
        side = "w" if ply % 2 else "b"
        move = {
            "ply": ply, "side": side, "move": "e2e4" if side == "w" else "e7e5", "san": f"S{ply}",
            "fen": START, "white_cp": 20, "black_cp": 10, "score_cp": 0, "remaining": 20000, "book": 0,
            "ref_cp": 10, "ref_best": "g1f3", "loss_cp": 0, "extras": {}, "nodes": 1000, "pv": "e2e4",
        }
        move.update((per_ply.get("at") or {}).get(ply, {}))
        out.append(move)
    return out


def record(plies=40, result="1/2-1/2", termination="draw_repetition", events=(), at=None):
    return {"moves": moves(plies, at=at or {}), "events": list(events), "result": result,
            "termination": termination, "plies": plies, "start_ref_cp": 0, "start_fen": START}


def context(white=None, black=None, elo=(1500, 1500), first_win=True, seed=11):
    return commentary.GameContext(
        white=white or player("w1", "정통파 표준"),
        black=black or player("b1", "인간형 만점", "human"),
        elo=elo,
        budgets={"white": {"base": 30000, "inc": 300}, "black": {"base": 30000, "inc": 300}},
        seed=seed,
        opening_fen=START,
        first_win=lambda w, l: first_win,
    )


def kinds(items):
    return [item["kind"] for item in items]


class KoreanTest(unittest.TestCase):
    def test_particles(self):
        cases = {
            ("정통파 각성자", "이"): "정통파 각성자가", ("인간형 만점", "이"): "인간형 만점이",
            ("인간형 만점", "은"): "인간형 만점은", ("정통파 표준", "을"): "정통파 표준을",
            ("지식형 실리가", "을"): "지식형 실리가를", ("백", "와"): "백과", ("흑", "와"): "흑과",
            ("킹사이드 공격", "으로"): "킹사이드 공격으로", ("열린 파일 장악", "으로"): "열린 파일 장악으로",
            ("e파일", "으로"): "e파일로", ("수비 정비", "으로"): "수비 정비로",
            ("3", "이"): "3이", ("2", "이"): "2가", ("10", "이"): "10이", ("1.5", "으로"): "1.5로",
            ("Nf3", "으로"): "Nf3으로", ("Rxe7+", "으로"): "Rxe7+로", ("1", "으로"): "1로", ("6", "으로"): "6으로",
        }
        for (text, kind), expected in cases.items():
            self.assertEqual(korean.particle(text, kind), expected, (text, kind))

    def test_style_words_and_tags(self):
        self.assertEqual(korean.style_word({"aggression": 200}), "공격적인")
        self.assertEqual(korean.style_word({"aggression": -150, "materialism": 200}), "기물을 아끼는")
        self.assertEqual(korean.style_word({"aggression": 99}), korean.BALANCED)
        self.assertEqual(korean.style_word({}), korean.BALANCED)
        self.assertEqual(korean.style_tags({"aggression": 200, "budget_habit": -200, "trade": 50}),
                         ["aggressive", "spender"])
        self.assertEqual(korean.target_word("file:e"), "e파일")
        self.assertEqual(korean.target_word("sq:g8"), "g8")
        self.assertIsNone(korean.target_word("-"))


class TemplateFileTest(unittest.TestCase):
    def test_file_is_complete_and_correct(self):
        templates = commentary.Templates.load()
        self.assertEqual(templates.problems(), [])

    def test_no_sentence_is_in_two_templates(self):
        # "한 판 안에서 같은 문구가 두 번 나오지 않는다": two plan changes of one game
        # once showed "이제 약한 폰 공략입니다." twice (plan.05 and plan.10).
        templates = commentary.Templates.load()
        owner = {}
        for items in templates.by_kind.values():
            for t in items:
                for sentence in commentary.template_sentences(t.text):
                    self.assertNotIn(sentence, owner, f"{t.id} and {owner.get(sentence)}")
                    owner[sentence] = t.id
        self.assertEqual(commentary.template_sentences("가입니다. {plan}입니다! 누가 맞을까요? 끝"),
                         ["가입니다.", "{plan}입니다!", "누가 맞을까요?", "끝"])
        shared = commentary.Templates({"plan_change": [
            commentary.Template("plan_change", {"id": "a", "text": "{mover}의 지도가 바뀌었습니다. 이제 {plan}입니다."}),
            commentary.Template("plan_change", {"id": "b", "text": "{mover:이} 계획을 접었습니다. 이제 {plan}입니다."}),
        ]}, "x")
        self.assertTrue(any("is also in a" in p for p in shared.problems()))

    def test_every_kind_has_style_templates_and_names(self):
        templates = commentary.default_templates()
        for kind in commentary.EVENT_KINDS:
            items = templates.by_kind[kind]
            self.assertGreaterEqual(sum(1 for t in items if t.has_style), 3, kind)
            for t in items:
                self.assertTrue(set(t.names) & set(commentary.PLAYER_NAMES), t.id)


class DetectTest(unittest.TestCase):
    def test_dream_fires_again_only_after_ten_broken_plies(self):
        at = {}
        for ply in range(5, 8):
            at[ply] = {"white_cp": 120, "black_cp": -150}
        for ply in range(12, 14):  # broken for only 4 plies (8..11): no new dream
            at[ply] = {"white_cp": 120, "black_cp": -150}
        for ply in range(24, 26):  # broken for 10 plies (14..23): fires again
            at[ply] = {"white_cp": 100, "black_cp": -100}
        items = detect.dreams(moves(30, at=at))
        self.assertEqual([i["ply"] for i in items], [5, 24])

    def test_budget_crisis_once_per_side_below_ten_percent(self):
        at = {9: {"remaining": 3000}, 11: {"remaining": 2999}, 13: {"remaining": 10}, 14: {"remaining": 2000}}
        items = detect.budget_crises(moves(20, at=at), {"white": {"base": 30000}, "black": {"base": 30000}})
        self.assertEqual([(i["ply"], i["side"]) for i in items], [(11, "w"), (14, "b")])
        self.assertEqual(items[0]["data"], {"remaining": 2999, "base": 30000, "pct": 9})

    def test_plan_lines(self):
        def plan(name, change, target="file:e", check=None):
            extras = {"plan": name, "planchange": str(change), "plantarget": target}
            if check:
                extras["plancheck"] = check
            return {"extras": extras}

        at = {2: plan("none", 0), 4: plan("open_file", 1), 6: plan("open_file", 0), 8: plan("kingside_attack", 1),
              10: plan("none", 1), 12: plan("weak_pawn", 1), 14: plan("weak_pawn", 0, check="overruled")}
        items = detect.plan_items(moves(16, at=at))
        self.assertEqual([(i["kind"], i["ply"]) for i in items],
                         [("plan_pick", 4), ("plan_change", 8), ("plan_overruled", 14)])
        self.assertEqual(items[1]["data"], {"plan": "kingside_attack", "old_plan": "open_file", "target": "file:e"})

    def test_book_end_per_side(self):
        at = {1: {"book": 1}, 2: {"book": 1}, 3: {"book": 1}}
        items = detect.book_ends(moves(10, at=at))
        self.assertEqual([(i["ply"], i["side"]) for i in items], [(4, "b"), (5, "w")])

    def test_brilliancy_from_rechecked_candidates(self):
        events = [
            {"ply": 7, "kind": "blunder", "side": "w", "confirmed": False,
             "data": {"rechecked": True, "recheck_loss_cp": -5, "before_cp": 50, "after_cp": -200}},
            {"ply": 9, "kind": "blunder", "side": "w", "confirmed": False,
             "data": {"rechecked": True, "recheck_loss_cp": 40}},
            {"ply": 11, "kind": "blunder", "side": "w", "confirmed": False, "data": {"rechecked": False}},
        ]
        items = detect.brilliancies({"events": events})
        self.assertEqual([i["ply"] for i in items], [7])
        self.assertEqual(items[0]["data"]["recheck_loss_cp"], -5)

    def test_result_events(self):
        awake = player("a", "정통파 각성자", stage=2, state="peak", since=1)
        old = player("o", "지식형 각성자", "knowledge", stage=2, state="declining", since=-2)
        plain = player("p", "정통파 표준")
        rec = record(result="1-0", termination="checkmate")
        # upset: exactly 200 below counts, 199 does not
        self.assertIn("upset", kinds(detect.end_items(rec, context(elo=(1400, 1600)))))
        self.assertNotIn("upset", kinds(detect.end_items(rec, context(elo=(1401, 1600)))))
        # giant kill: a plain player beats an awakened one
        self.assertIn("giant_kill", kinds(detect.end_items(rec, context(white=plain, black=awake))))
        self.assertNotIn("giant_kill", kinds(detect.end_items(rec, context(white=awake, black=plain))))
        # succession: first win over an earlier, declining awakened player
        self.assertIn("succession", kinds(detect.end_items(rec, context(white=awake, black=old))))
        self.assertNotIn("succession", kinds(detect.end_items(rec, context(white=awake, black=old, first_win=False))))
        peak = dict(old, state="peak")
        self.assertNotIn("succession", kinds(detect.end_items(rec, context(white=awake, black=peak))))
        self.assertNotIn("succession", kinds(detect.end_items(rec, context(white=old, black=awake))))
        # rival meet: both awakened, known before the game
        start = detect.start_items(context(white=awake, black=old))
        self.assertEqual(kinds(start), ["game_start", "rival_meet"])
        self.assertEqual(start[1]["at_ply"], 0)
        # a draw has only the result line
        self.assertEqual(kinds(detect.end_items(record(), context(white=plain, black=awake))), ["result"])


def full_case():
    """A game where all eleven kinds happen."""
    awake = player("a", "정통파 각성자", personality={"aggression": 200}, stage=2, state="peak", since=1)
    old = player("o", "지식형 각성자", "knowledge", personality={"materialism": 200}, stage=2,
                 state="declining", since=-2)
    at = {
        1: {"book": 1}, 2: {"book": 1},
        6: {"white_cp": 150, "black_cp": -120},
        10: {"extras": {"plan": "open_file", "planchange": "1", "plantarget": "file:e"}},
        22: {"extras": {"plan": "kingside_attack", "planchange": "1", "plantarget": "sq:g8"}},
        30: {"remaining": 1000},
        31: {"remaining": 900},
        41: {"ref_cp": 400, "fen": ENDGAME},
    }
    events = [
        {"ply": 13, "kind": "blunder", "side": "w", "confirmed": True,
         "data": {"loss_cp": 250, "before_cp": 60, "after_cp": -190, "recheck_loss_cp": 260}},
        {"ply": 15, "kind": "sacrifice", "side": "w", "confirmed": True,
         "data": {"material_drop": 3, "before_cp": 10, "after_cp": 20, "quiet_after_ply": 18, "quiet_before_ply": 14}},
        {"ply": 19, "kind": "reversal", "side": "w", "confirmed": True,
         "data": {"from_side": "b", "lost_lead_cp": 150, "new_lead_cp": 300, "swing_cp": 450, "confirmed_ply": 25}},
        {"ply": 27, "kind": "blunder", "side": "b", "confirmed": False,
         "data": {"rechecked": True, "recheck_loss_cp": 0, "before_cp": 0, "after_cp": 220}},
    ]
    rec = record(plies=41, result="1-0", termination="checkmate", events=events, at=at)
    ctx = context(white=awake, black=old, elo=(1300, 1550))
    return rec, ctx


def cut(rec, k):
    """The record as it was known after k plies (events known by then)."""
    out = copy.deepcopy(rec)
    out["moves"] = out["moves"][:k]
    out["events"] = [e for e in rec["events"] if detect.known_at(e) <= k]
    return out


class GenerateTest(unittest.TestCase):
    def test_all_eleven_kinds_make_lines_with_names(self):
        rec, ctx = full_case()
        out = commentary.generate(rec, ctx)
        made = {line["kind"] for line in out["lines"]}
        for kind in commentary.EVENT_KINDS:
            if kind != "giant_kill":  # the winner is awakened here: checked below
                self.assertIn(kind, made, kind)
        self.assertEqual(out["skipped"], 0)
        names = (ctx.white["name"], ctx.black["name"])
        for line in out["lines"]:
            self.assertTrue(any(n in line["text"] for n in names), line["text"])
            self.assertNotIn("{", line["text"])
        # giant kill needs a plain winner: the same game, other players
        plain = player("p", "정통파 표준")
        out = commentary.generate(rec, context(white=plain, black=ctx.black, elo=(1500, 1500)))
        self.assertIn("giant_kill", {line["kind"] for line in out["lines"]})

    def test_no_template_twice_and_same_text_every_time(self):
        rec, ctx = full_case()
        at = {p: {"white_cp": 150, "black_cp": -150} for p in range(1, 200, 12)}
        many = record(plies=200, result="0-1", termination="adjudication_resign", at=at, events=[
            {"ply": p, "kind": k, "side": "w" if p % 2 else "b", "confirmed": True,
             "data": {"loss_cp": 300, "material_drop": 3, "quiet_after_ply": p + 2, "swing_cp": 300,
                      "confirmed_ply": p + 6}}
            for p, k in [(11, "blunder"), (13, "blunder"), (15, "blunder"), (17, "blunder"), (19, "blunder"),
                         (21, "blunder"), (23, "blunder"), (25, "blunder"), (31, "sacrifice"), (41, "sacrifice"),
                         (51, "reversal"), (71, "reversal"), (91, "reversal")]
        ])
        for game in (rec, many):
            first = commentary.generate(game, ctx)
            second = commentary.generate(copy.deepcopy(game), ctx)
            self.assertEqual(first["lines"], second["lines"])
            ids = [line["template"] for line in first["lines"]]
            texts = [line["text"] for line in first["lines"]]
            sentences = [s for text in texts for s in commentary.template_sentences(text)]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual(len(texts), len(set(texts)))
            self.assertEqual(len(sentences), len(set(sentences)))
            self.assertEqual(first["skipped"], 0)

    def test_caps_fill_in_visible_order(self):
        events = [
            {"ply": p, "kind": "blunder", "side": "w", "confirmed": True,
             "data": {"loss_cp": 200 + p * 10, "before_cp": 0, "after_cp": -200}}
            for p in (11, 13, 15, 17, 19)
        ] + [{"ply": 12, "kind": "blunder", "side": "b", "confirmed": True,
              "data": {"loss_cp": 220, "before_cp": 0, "after_cp": 220}}]
        out = commentary.generate(record(plies=30, events=events), context())
        blunders = [(line["side"], line["ply"]) for line in out["lines"] if line["kind"] == "blunder"]
        self.assertEqual(blunders, [("w", 11), ("b", 12), ("w", 13), ("w", 15)])
        self.assertEqual(sum(1 for i in out["items"] if i["kind"] == "blunder"), 6)  # every event is kept

    def test_plan_change_spacing(self):
        at = {}
        plans = ["open_file", "weak_pawn", "outpost", "central_break", "kingside_attack", "trade_down"]
        for index, ply in enumerate(range(2, 60, 4)):
            at[ply] = {"extras": {"plan": plans[index % len(plans)], "planchange": "1", "plantarget": "file:d"}}
        out = commentary.generate(record(plies=60, at=at), context())
        plies = [line["ply"] for line in out["lines"] if line["kind"] in ("plan_pick", "plan_change")]
        self.assertTrue(all(b - a >= 12 for a, b in zip(plies, plies[1:])), plies)

    def test_cut_game_gives_the_same_first_lines(self):
        rec, ctx = full_case()
        full = commentary.generate(rec, ctx)
        for k in range(0, rec["plies"] + 1):
            part = commentary.generate(cut(rec, k), ctx, finished=False)
            expect = [line for line in full["lines"] if line["at_ply"] <= k and not line["after_end"]]
            self.assertEqual(part["lines"], expect, k)
            expect_items = [i for i in full["items"] if i["at_ply"] <= k and not i["after_end"]]
            self.assertEqual(part["items"], expect_items, k)

    def test_mate_scores_are_never_pawns(self):
        # Verification F3: "324.5폰을 선물했습니다" for a blunder into mate.
        for seed in range(12):
            at = {20: {"ref_cp": 400}, 21: {"ref_cp": 31998, "ref_mate": 2}, 22: {"ref_cp": 31999, "ref_mate": 1}}
            events = [
                {"ply": 21, "kind": "blunder", "side": "b", "confirmed": True,
                 "data": {"loss_cp": 32398 - 400 + 400, "before_cp": 400, "after_cp": 31998,
                          "recheck_loss_cp": 32000}},
                {"ply": 9, "kind": "reversal", "side": "w", "confirmed": True,
                 "data": {"from_side": "b", "lost_lead_cp": 150, "new_lead_cp": 31990, "swing_cp": 32140,
                          "confirmed_ply": 15}},
            ]
            rec = record(plies=22, result="1-0", termination="checkmate", events=events, at=at)
            out = commentary.generate(rec, context(seed=seed))
            texts = [line["text"] for line in out["lines"]]
            for text in texts:
                self.assertNotRegex(text, r"\d{3,}\.\d폰", text)
            blunders = [line for line in out["lines"] if line["kind"] == "blunder"]
            self.assertEqual(len(blunders), 1)
            self.assertTrue(blunders[0]["template"].startswith("blunder.mate."), blunders[0])
            self.assertIn("메이트", blunders[0]["text"])
        self.assertIsNone(korean.pawns_text(-31998))
        self.assertEqual(korean.pawns_text(-250), "2.5")

    def test_balanced_players_are_called_so_once_per_game(self):
        # Verification (robustness 12): "균형 잡힌 …" opened two or more
        # lines in 27 of 60 games.
        events = [
            {"ply": p, "kind": "blunder", "side": "w" if p % 2 else "b", "confirmed": True,
             "data": {"loss_cp": 250, "before_cp": 0, "after_cp": -250 if p % 2 else 250}}
            for p in (11, 15, 19, 22, 26, 30)
        ]
        for seed in range(30):
            rec = record(plies=40, result="1/2-1/2", events=events)
            out = commentary.generate(rec, context(seed=seed))
            count = sum(1 for line in out["lines"] if "균형 잡힌" in line["text"])
            self.assertLessEqual(count, 1, [line["text"] for line in out["lines"]])

    def test_tags_and_style_first(self):
        spender = player("s", "정통파 속전파", personality={"budget_habit": -200})
        at = {29: {"remaining": 100}}
        out = commentary.generate(record(plies=40, at=at), context(white=spender))
        line = next(line for line in out["lines"] if line["kind"] == "budget_crisis")
        self.assertEqual(line["template"], "budget.spend.01")
        aggressive = player("x", "인간형 공격수", "human", personality={"aggression": 200})
        out = commentary.generate(record(plies=10), context(white=aggressive))
        start = out["lines"][0]
        self.assertIn("공격적인", start["text"])

    def test_gate_shows_lines_when_known(self):
        rec, ctx = full_case()
        out = commentary.generate(rec, ctx)
        rec["cm_lines"] = out["lines"]
        rec["cm_events"] = [i for i in out["items"] if i["kind"] in commentary.EVENT_KINDS]
        self.assertEqual(gate.visible_comments(rec, gate.Position("scheduled")), [])
        pre = gate.visible_comments(rec, gate.Position("pregame"))
        self.assertEqual({c["kind"] for c in pre}, {"game_start", "rival_meet"})
        mid = gate.visible_comments(rec, gate.Position("live", 20))
        self.assertIn("sacrifice", {c["kind"] for c in mid})  # known at its quiet ply 18
        self.assertNotIn("reversal", {c["kind"] for c in mid})  # confirmed at 25
        self.assertNotIn("result", {c["kind"] for c in gate.visible_comments(rec, gate.Position("live", 41))})
        after = gate.visible_comments(rec, gate.Position("postgame", 41))
        self.assertTrue({"result", "upset", "succession"} <= {c["kind"] for c in after})
        for c in after:
            self.assertEqual(set(c), set(gate.COMMENT_FIELDS))
        events = gate.visible_events(rec, gate.Position("live", 20))
        self.assertNotIn("upset", {e["kind"] for e in events})
        for event in gate.visible_events(rec, gate.Position("done", 41)):
            self.assertLessEqual(set(event["data"]), set(gate.EVENT_KEYS[event["kind"]]))
            self.assertNotIn("recheck_before_cp", event["data"])


# -- one hand-made game per kind through the real path (16.1 해설 (5), (1)) ------------------


def crafted_cases():
    """{kind: (changes to a neutral synthetic game, players, Elo before the
    game)}: one hand-made game per event kind. Players carry a declared
    history (stage, state, awakened_since) like the exhibition league's."""
    awake = {"stage": 2, "state": "peak", "since": 1}
    old = {"stage": 2, "state": "declining", "since": -2}
    plain = {"stage": 0, "state": "normal", "since": None}
    return {
        "blunder": ({"events": [{"ply": 21, "kind": "blunder", "side": "w", "confirmed": True, "data": {
            "loss_cp": 250, "before_cp": 41, "after_cp": -209, "rechecked": True, "recheck_before_cp": 40,
            "recheck_after_cp": -220, "recheck_loss_cp": 260}}]}, (plain, plain), (1500, 1500)),
        "sacrifice": ({"events": [{"ply": 15, "kind": "sacrifice", "side": "w", "confirmed": True, "data": {
            "material_drop": 3, "before_cp": 35, "after_cp": 38, "quiet_before_ply": 14, "quiet_after_ply": 18,
            "rechecked": True, "recheck_before_cp": 30, "recheck_after_cp": 33}}]}, (plain, plain), (1500, 1500)),
        "reversal": ({"events": [{"ply": 19, "kind": "reversal", "side": "b", "confirmed": True, "data": {
            "from_side": "w", "lost_lead_cp": 150, "new_lead_cp": 200, "swing_cp": 350, "confirmed_ply": 25}}]},
                     (plain, plain), (1500, 1500)),
        "brilliancy": ({"events": [{"ply": 27, "kind": "blunder", "side": "b", "confirmed": False, "data": {
            "loss_cp": 230, "before_cp": 0, "after_cp": 230, "rechecked": True, "recheck_before_cp": 10,
            "recheck_after_cp": 5, "recheck_loss_cp": -5}}]}, (plain, plain), (1500, 1500)),
        "dream": ({"moves": {12: {"white_cp": 150, "black_cp": -120}}}, (plain, plain), (1500, 1500)),
        "budget_crisis": ({"moves": {30: {"remaining": 2000}}}, (plain, plain), (1500, 1500)),
        "plan_change": ({"moves": {
            10: {"extras": {"plan": "open_file", "planchange": "1", "plantarget": "file:e"}},
            24: {"extras": {"plan": "kingside_attack", "planchange": "1", "plantarget": "sq:g8"}},
        }}, (plain, plain), (1500, 1500)),
        "upset": ({"result": "1-0"}, (plain, plain), (1290, 1500)),
        "giant_kill": ({"result": "1-0"}, (plain, awake), (1500, 1500)),
        "rival_meet": ({}, (awake, old), (1500, 1500)),
        "succession": ({"result": "1-0"}, (awake, old), (1500, 1500)),
    }


class CraftedRealPathTest(common.TempDirTestCase):
    """One hand-made game per kind of part 1 goes the way a computed game
    goes: stored like the runner's result, detected, derived events and
    lines written with the room's own function (`save_commentary`), read
    back like a restart or a replay does (`load_records`), gated at the
    positions just before and at the moment the line becomes known, and
    turned into the `comment` message and the replay `game` message."""

    def test_every_kind_reaches_the_messages(self):
        db = self.path("crafted.sqlite")
        writer, source, _ = sp.make_league(db)
        self.addCleanup(writer.close)
        run_id = source.run_id
        slots = source.round(1).games() + source.round(2).games()
        players = {p.key: gate.public_player(p) for p in source.players()}
        settings = sp.screen_settings()
        cases = crafted_cases()
        self.assertEqual(set(cases), set(commentary.EVENT_KINDS))
        for (kind, (changes, (white_history, black_history), elo)), slot in zip(sorted(cases.items()), slots):
            with self.subTest(kind=kind):
                job = slot.job
                result = changes.get("result", "1/2-1/2")
                termination = "adjudication_resign" if result != "1/2-1/2" else "draw_repetition"
                record = sp.synthetic_result(source, job, plies=40, result=result, termination=termination,
                                             events=copy.deepcopy(changes.get("events", ())))
                for ply, fields in changes.get("moves", {}).items():
                    record["moves"][ply - 1].update(copy.deepcopy(fields))
                # Public player items with the declared history of the case.
                white = dict(players[slot.white], stage=white_history["stage"], state=white_history["state"],
                             awakened_since=white_history["since"], awakened=white_history["stage"] >= 1)
                black = dict(players[slot.black], stage=black_history["stage"], state=black_history["state"],
                             awakened_since=black_history["since"], awakened=black_history["stage"] >= 1)
                ctx = commentary.GameContext(
                    white=white, black=black, elo=elo, budgets=source.job_budgets(job), seed=job["seed"],
                    opening_fen=job["opening"]["fen"], first_win=lambda w, l: True,
                )
                # 1. stored like a computed game, then detected
                writer.run(lambda store, r=record: store.save_game(run_id, r))
                out = commentary.generate(record, ctx)
                self.assertEqual(out["skipped"], 0)
                self.assertIn(kind, {item["kind"] for item in out["items"]})
                # 2. derived events and lines written the way the room writes them
                derived = detect.derived_events(out["items"])
                writer.run(lambda store, j=job["job_id"], d=derived, ls=out["lines"]:
                           statemod.save_commentary(store, run_id, j, d, ls))
                writer.flush()
                rows = sqlite3.connect(db)
                try:
                    game_id = rows.execute("SELECT id FROM games WHERE run_id = ? AND job_id = ?",
                                           (run_id, job["job_id"])).fetchone()[0]
                    table = "events" if kind in detect.RUNNER_KINDS else "derived_events"
                    where = " AND confirmed = 1" if table == "events" else ""
                    stored = rows.execute(f"SELECT COUNT(*) FROM {table} WHERE game_id = ? AND kind = ?{where}",
                                          (game_id, kind)).fetchone()[0]
                    lines = rows.execute("SELECT text FROM commentary WHERE game_id = ? AND kind = ?",
                                         (game_id, kind)).fetchall()
                finally:
                    rows.close()
                self.assertEqual(stored, 1, f"{kind} in {table}")
                self.assertEqual(len(lines), 1)
                # 3. read back (restart, replay)
                back = writer.run(lambda store, j=job["job_id"]: statemod.load_records(store, run_id, [j]))[job["job_id"]]
                line = next(item for item in back["cm_lines"] if item["kind"] == kind)
                self.assertEqual(line["text"], lines[0][0])
                self.assertTrue(any(name in line["text"] for name in (white["name"], black["name"])), line["text"])
                self.assertNotIn("{", line["text"])
                # 4. the gate: not before the line is known, then shown
                if line["after_end"]:
                    hidden, shown = gate.Position("live", 40), gate.Position("postgame", 40)
                elif line["at_ply"] == 0:
                    hidden, shown = gate.Position("scheduled"), gate.Position("pregame")
                else:
                    hidden, shown = gate.Position("live", line["at_ply"] - 1), gate.Position("live", line["at_ply"])
                self.assertNotIn(kind, {c["kind"] for c in gate.visible_comments(back, hidden)})
                self.assertNotIn(kind, {e["kind"] for e in gate.visible_events(back, hidden)})
                self.assertIn(kind, {c["kind"] for c in gate.visible_comments(back, shown)})
                event = next(e for e in gate.visible_events(back, shown) if e["kind"] == kind)
                self.assertLessEqual(set(event["data"]), set(gate.EVENT_KEYS[kind]))
                # 5. the messages: the live `comment` message and the replay `game` message
                game = type("Game", (), {})()
                game.slot = slot
                message = [views.comment_message(game, c)
                           for c in gate.comments_at(back, line["at_ply"], after_end=line["after_end"])
                           if c["kind"] == kind]
                self.assertEqual(len(message), 1)
                self.assertEqual(set(message[0]), {"type", "gid", "kind", "ply", "side", "text", "level"})
                self.assertEqual(message[0]["text"], line["text"])
                view_ctx = views.ViewContext(source, players, source.ratings([]), "watch", settings=settings)
                replay = views.archived_game(db, run_id, job["job_id"], slot, view_ctx, 1)
                self.assertIn(line["text"], [c["text"] for c in replay["comments"]])
                self.assertIn(kind, {e["kind"] for e in replay["events"]})
                json.dumps(replay, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
