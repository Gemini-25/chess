#!/usr/bin/env python3
"""Talent verification of one family (milestone 2: alpha-beta; milestone 3: --family X).

Ladder mode (default) measures how far each awakened profile stands above
the perfect player (all abilities 20). The rungs of the ladder are versions
of the perfect player that are a little stronger each, so that no step has
to be measured across a gap of several hundred Elo. A rung is
(pack level, budget multiplier):

  --ladder pack (default): perfect x1 (the anchor), perfect with family
      pack level 1, 2, 3 at x1, then pack 3 with budget x2, x4, ... up to
      --rung-max (--rung-step is the factor between those budget rungs).
      The three pack steps were measured at about +90, +170 and +140 Elo
      (20,000 nodes per move, one step at a time; pack 3 against pack 0 was
      never measured directly). Those rungs cost a normal game; only the
      rungs above them pay for a larger budget.
  --ladder budget: the perfect player with budget multipliers 1, 2, 4, ...
      up to --rung-max (the original ladder; same match names, so earlier
      databases resume).

Steps:

  1. every awakened profile plays a short probe (--probe games) against the
     rungs in ascending order, all profiles in parallel, one rung at a time;
     a profile stops probing once it scores <= --probe-stop (25%, must be
     below 50%) against a rung, assuming the rungs above are stronger still,
     or once it has met the top rung;
  2. the probed rung closest to 50% and its neighbour on the side the score
     points to get the full match (--games). With the stop rule above that
     neighbour has always been probed. Where it does not exist (the end of
     the ladder) the neighbour on the other side is taken; a neighbour
     without a probe score (the bottom case with a target below the anchor,
     or failed probe games) is chosen regardless, since the full match is
     played against it either way;
  3. neighbouring rungs play each other (--games) up to the highest rung
     that is needed;
  4. one maximum-likelihood rating fit over all those games gives the
     distance to the perfect player with a 95% interval.

A stage is judged on the mean over the three flaws: stage 1 = perfect +-50,
stage 2 = +250 +-75, stage 3 = +600 +-100 Elo. Following the spec's
measurement rule the full matches are doubled while the 95% interval of
that mean straddles one end of the target range, up to 1,600 games and up to
two games per opening of the set. A value inside the range counts as a pass
only when the spec's completion conditions hold (no ladder step above 200
Elo, >= 400 games per rung, the league budget, the three real flaws);
otherwise the report calls it a partial run and the exit code is 1.

Every awakened profile carries its signature style (spec "간판 성향"): one
personality axis at +-2.00 (--signature-axis, --signature-sign; default
aggression +2) and the wider root style window of its stage. Target
strength is measured with that cost included.

    .venv/bin/python tools/m2_talent.py --games 400 --jobs 3
    .venv/bin/python tools/m2_talent.py --stages 2 --flaws glass_mental --games 200
    .venv/bin/python tools/m2_talent.py --ladder budget --stages 2 --rung-max 8

Limit measurement (spec "한계 측정": the family with every pack feature on,
pack level 3, at budget x32 must be at least 600 Elo above the perfect
player). --limit walks the pack-3 chain of the pack ladder from pack 3 x1
one budget rung (--rung-step, default a doubling) at a time, --games per
chain match, and stops when the 95% lower bound of the fitted gap of its
highest rung over the anchor is >= 600 Elo. Below x32 that is a bound under
an assumption, not a measurement: more budget is assumed not to make the
same player weaker. A rung whose point estimate is >= 600 but whose interval
straddles 600 first doubles the chain matches (spec extension rule, up to
--max-games); at x32 the chain is doubled while the interval straddles 600
and then judged on the value. It always uses the pack ladder's rungs,
whatever --ladder says, and shares their games (the chain matches the stage
ladder has extended are read at that size). Combined with the stage ladder
(one report, one run) or alone with --stages none (report
reports/m2-talent-limit.md):

    .venv/bin/python tools/m2_talent.py --games 400 --jobs 3 --limit
    .venv/bin/python tools/m2_talent.py --stages none --limit --games 400

Calibration mode searches the talent budget multiplier of one stage that
gives the target gap (secant steps on log2 of the multiplier); it works
with either ladder:

    .venv/bin/python tools/m2_talent.py --calibrate 2 --games 200 --jobs 3

    .venv/bin/python tools/m2_talent.py --family mcts --games 400        (reports/m3-talent-mcts.md)
    .venv/bin/python tools/m2_talent.py --family mcts --calibrate 3 --rung-max 32

Resumable. Writes reports/m2-talent.md (reports/m2-talent-calibration.md in
calibration mode, reports/m2-talent-limit.md for --limit alone) for
alpha-beta, reports/m3-talent[-calibration|-limit]-<family>.md for the
families of milestone 3. The talent multipliers are read from
[talent.budget_mult.<family>] and the pack strengths from
[talent.pack_level] of the configuration.
"""

import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import elo, measure, profiles  # noqa: E402
from cec.config import ConfigError  # noqa: E402

RUN = "talent"
TARGET_GAP = {1: 0.0, 2: 250.0, 3: 600.0}
TOLERANCE = {1: 50.0, 2: 75.0, 3: 100.0}
LADDERS = ("pack", "budget")
# Largest budget multiplier of the ladder by ladder type and highest stage.
#
# Budget ladder: unchanged from the original tool.
#
# Pack ladder. Measured with the alpha-beta family at fixed nodes: pack
# level 1 is about +90 Elo over pack 0, level 2 about +170 over level 1,
# level 3 about +140 over level 2 (so pack 3 x1 is about +400), and one
# budget doubling adds about +100..+170 Elo. Hence
#   stage 1 (0 +-50): perfect x1 and pack 1 x1 (+90) bracket the target
#     and the upper half of the range (a target below the anchor is
#     extrapolated from the x1 / p1-x1 pair); the rungs up to pack 3 x1 cost
#     nothing extra and are only probed while a target keeps winning;
#   stage 2 (+250 +-75): pack 1 (+90), pack 2 (+260) and pack 3 (+400)
#     bracket it; x2 (about +500..+570) leaves room for a target twice as
#     strong as intended;
#   stage 3 (+600 +-100): pack 3 x4 is about +600..+740 and x8 about
#     +700..+900, so x8 lies above the upper end (+700) of the judged range
#     and every target inside it is bracketed by two measured rungs.
# A target that beats the top rung anyway is reported (it is extrapolated)
# with the advice to raise --rung-max; probing stops early on the way up,
# so a higher top costs games only for targets that need it.
DEFAULT_RUNG_MAX = {
    "budget": {1: 2.0, 2: 8.0, 3: 32.0},
    "pack": {1: 1.0, 2: 2.0, 3: 8.0},
}
ANCHOR = "perfect-x1"
ANCHOR_RUNG = (0, 1000)
PACK_MAX = 3
# A probe score at or below this ends the probing of a target (the rungs
# above are assumed stronger still). It must stay below 0.5, or a target
# could stop on the rung it beats and meet an unprobed neighbour above.
PROBE_STOP = 0.25
# Spec "한계 측정": pack level 3 at budget x32, at least 600 Elo above the
# perfect player.
LIMIT_PACK = PACK_MAX
LIMIT_MULT = 32000
LIMIT_FLOOR = 600.0
STAGE_KO = {1: "1차", 2: "2차", 3: "3차"}
FLAW_KO = {"none": "약점 없음", "glass_mental": "유리 멘탈", "endgame": "종반 약점", "budget_binge": "예산 폭식"}
MAX_STEP_ELO = 200.0
# Spec completion condition of the talent check: >= 400 games per rung.
REQUIRED_GAMES = 400


# -- rungs (pure) -------------------------------------------------------------------


def build_rungs(step, top):
    """Budget multipliers in permille: 1000, 1000*step, ... up to `top`."""
    rungs = []
    value = 1000
    while value <= int(round(top * 1000)) + 1:
        rungs.append(value)
        value = int(round(value * step))
        if step <= 1.0:
            break
    return rungs


def budget_rungs(step, top):
    """The budget ladder: (pack 0, multiplier) rungs."""
    return [(0, permille) for permille in build_rungs(step, top)]


def pack_rungs(step, top):
    """The pack ladder: pack 0..3 at x1, then pack 3 at the budget
    multipliers above 1 up to `top`."""
    rungs = [(pack, 1000) for pack in range(PACK_MAX + 1)]
    rungs += [(PACK_MAX, permille) for permille in build_rungs(step, top)[1:]]
    return rungs


def ladder_rungs(ladder, step, top):
    if ladder == "pack":
        return pack_rungs(step, top)
    if ladder == "budget":
        return budget_rungs(step, top)
    raise ConfigError(f"unknown ladder {ladder!r} (pack or budget)")


def limit_rungs(step):
    """The pack ladder up to the limit profile (pack 3 x32) exactly."""
    rungs = [r for r in pack_rungs(step, LIMIT_MULT / 1000) if not (r[0] == LIMIT_PACK and r[1] >= LIMIT_MULT)]
    return rungs + [(LIMIT_PACK, LIMIT_MULT)]


def rung_label(rung):
    """Player name of a rung: perfect-x2 for pack 0, perfect-p3-x4 otherwise."""
    pack, permille = rung
    if pack == 0:
        return f"perfect-x{permille / 1000:g}"
    return f"perfect-p{pack}-x{permille / 1000:g}"


def rung_key(rung):
    """The rung's part of a match name. Pack-0 rungs keep the original
    'x<permille>' form, so the budget ladder's matches keep their names."""
    pack, permille = rung
    if pack == 0:
        return f"x{permille}"
    return f"p{pack}x{permille}"


def rung_profile(perfect, rung):
    """The profile of a rung: the perfect player as it is for pack 0 (the
    profile of the original ladder), otherwise with its own name and a
    stage-0 talent block that carries only the pack level (no flaw, the
    stage-0 style window, abilities as stored)."""
    pack, _ = rung
    if pack == 0:
        return perfect
    profile = profiles.with_name(perfect, rung_label(rung))
    profile["talent"] = profiles.talent_block(0, pack, "none")
    return profile


def rung_referee(base_referee, players):
    """Referee profile for a game in which a player uses a higher family
    pack level than the league rule gives the referee, or None to leave the
    referee as configured.

    `profiles.referee_pack_level` follows the spec: the referee switches the
    pack on for a stage >= 2 player, at that stage's level or the player's
    own. The ladder rungs are stage 0 with a pack of their own, so a game
    between rungs, or a stage-1 target against a rung, would get a referee
    without the pack, and a stage-2 target (pack 2) against a pack-3 rung a
    referee with pack 2. Here the referee gets the highest pack level of the
    players instead; `profiles.referee_profile_for` only ever raises the
    level of the referee it is given, so the league rule cannot lower it."""
    level = max([0] + [profiles.pack_level(p) for p in players if p is not None])
    if level <= profiles.referee_pack_level(players):
        return None
    result = dict(base_referee)
    result["referee"] = True
    talent = dict(result.get("talent") or {})
    talent.setdefault("stage", 0)
    talent.setdefault("flaw", "none")
    talent["pack_level"] = level
    result["talent"] = talent
    return result


def ladder_text(ladder, rungs):
    """Korean description of the ladder for the report header."""
    labels = ", ".join(f"`{rung_label(r)}`" for r in rungs)
    if ladder == "pack":
        packs = sorted({pack for pack, _ in rungs if pack > 0})
        mults = [permille for pack, permille in rungs if pack == PACK_MAX and permille > 1000]
        text = "만점 선수"
        if packs:
            text += f" + 가문 팩 {packs[0]}~{packs[-1]}단계" if len(packs) > 1 else f" + 가문 팩 {packs[0]}단계"
        if mults:
            text += f", 이어서 팩 {PACK_MAX}에 예산 " + "·".join(f"{m / 1000:g}" for m in mults) + "배"
        return f"{text} ({labels})"
    mults = [permille for _, permille in rungs]
    return "만점 선수의 예산 " + "·".join(f"{m / 1000:g}" for m in mults) + f"배 ({labels})"


def wide_step_hint(steps, context="stage"):
    """Korean advice for ladder steps wider than 200 Elo. `steps` is a list
    of (low rung, high rung, Elo). `context` is "stage" for the stage
    ladder (where --ladder budget is a way out) or "limit" for the limit
    chain (which always uses the pack rungs)."""
    if not steps:
        return ""
    pack_steps = [s for s in steps if s[0][0] != s[1][0]]
    budget_steps = [s for s in steps if s[0][0] == s[1][0]]

    def names(items):
        return ", ".join(f"{rung_label(a)} → {rung_label(b)} ({elo_gap:.0f} Elo)" for a, b, elo_gap in items)

    parts = [f"한 칸이 {MAX_STEP_ELO:.0f} Elo를 넘는 곳이 있습니다."]
    if budget_steps:
        parts.append(f"예산 배율 칸 {names(budget_steps)}: `--rung-step`을 줄여 다시 재야 합니다.")
    if pack_steps:
        text = (
            f"가문 팩 단계 사이 {names(pack_steps)}: 팩 단계 사이의 칸은 옵션으로 줄일 수 없습니다"
            "(칸을 더 넣으려면 `pack_rungs`를 고쳐야 합니다)."
        )
        if context == "stage":
            text += " 차수 측정은 `--ladder budget`(팩 없이 예산 배율만 올리는 사다리)으로 다시 잴 수 있습니다."
        parts.append(text)
    return " ".join(parts)


def referee_text(rungs):
    """Korean description of the referee rule for the report header."""
    league = "리그 규칙(2차 각성 이상 선수가 낀 판은 심판도 그 차수의 팩 단계 이상을 켬)"
    if not any(pack > 0 for pack, _ in rungs or []):
        return league
    return (
        f"{league}. 팩을 쓰는 사다리 칸이 낀 판(사다리 칸끼리, 각성 선수 대 팩 칸)은 그 규칙보다 높으면 "
        "두 선수 중 높은 팩 단계를 켬(리그에는 없는 경우라 이 도구가 정함). 그래서 2차 각성 대 팩 3 칸의 판과 "
        "사슬의 팩 3 칸끼리의 판은 팩 3 심판을 씀. 심판은 기권·무승부 판정을 확인할 때만 부름"
    )


# -- probing and choice (pure) ------------------------------------------------------


def next_probe_rung(rungs, scores, stop=PROBE_STOP):
    """The next rung a target probes, or None when it is done.

    Probes go up the ladder in order. `scores` maps every rung probed so far
    to the target's probe score (None when no game was stored). Probing ends
    after a score <= `stop` (the rungs above are stronger still; a negative
    `stop` never ends it) or after the top rung."""
    for rung in rungs:
        if rung not in scores:
            return rung
        score = scores[rung]
        if score is not None and score <= stop:
            return None
    return None


def skipped_rungs(rungs, scores):
    """Rungs a target did not probe."""
    return [r for r in rungs if r not in scores]


def choose_rungs(rungs, scores):
    """The rung whose probe score is closest to 50% and its neighbour on
    the side the score points to (two adjacent rungs bracket the target).

    Only rungs with a score are candidates for the closest rung. At the end
    of the ladder the neighbour on the other side is taken. The neighbour
    is taken from the whole ladder: if it was not probed it is chosen
    anyway, because the full match against it is played regardless. With
    `next_probe_rung` the neighbour on the side the score points to has
    always been probed (a score above 50% never stops probing); only the
    fallback above the bottom rung, or a rung whose probe games failed, can
    lack a probe score."""
    known = [r for r in rungs if scores.get(r) is not None]
    if not known:
        return list(rungs[:2])
    best = min(known, key=lambda r: (abs(scores[r] - 0.5), rungs.index(r)))
    index = rungs.index(best)
    step = 1 if scores[best] > 0.5 else -1
    for neighbour in (index + step, index - step):
        if 0 <= neighbour < len(rungs):
            return [rungs[i] for i in sorted((index, neighbour))]
    return [best]


def above_top(rungs, scores):
    """True when the target still scores above 50% against the top rung:
    its distance is then extrapolated beyond the ladder."""
    score = scores.get(rungs[-1])
    return score is not None and score > 0.5


# -- limit measurement (pure) --------------------------------------------------------


def lower_bound(diff, se):
    if diff is None or se is None:
        return None
    return diff - elo.Z95 * se


def limit_step(index, count, diff, se, games, openings, max_games, floor=LIMIT_FLOOR):
    """What the limit chain does after rungs[index] (of `count`) was measured
    at `games` per chain match: ("stop", reason), ("extend", new games) or
    ("step", next index).

    Reasons: "failed" (no interval: a chain match without games, or a fit
    without a covariance; going on would only spend the most expensive
    games), "shown" (95% lower bound >= floor) and "judged" (the top rung,
    x32, whose interval no longer straddles the floor or whose matches
    cannot grow any more). The spec's extension rule doubles the chain
    matches while the interval straddles the floor: always at the top rung,
    and below it when the point estimate already reaches the floor (more
    games there are more likely to settle it than another rung, whose link
    adds to the error). Otherwise the chain moves one rung up."""
    if diff is None or se is None:
        return ("stop", "failed")
    low, high = diff - elo.Z95 * se, diff + elo.Z95 * se
    if low >= floor:
        return ("stop", "shown")
    top = index >= count - 1
    if top or diff >= floor:
        more = measure.extended_games(games, low, high, (floor,), openings, max_games)
        if more is not None:
            return ("extend", more)
    if top:
        return ("stop", "judged")
    return ("step", index + 1)


def limit_search(rungs, start, games, measure_at, openings, max_games, floor=LIMIT_FLOOR):
    """Walks the chain from rung `start` with `games` per chain match until
    `limit_step` stops. `measure_at(index, games)` plays the chain up to
    rungs[index] and returns the fitted (gap, se) of that rung over the
    anchor. Returns the history as dicts {"index", "rung", "games", "gap",
    "se", "low", "action", "value"}; the last one has action "stop" and its
    reason as value."""
    history = []
    index = start
    while True:
        diff, se = measure_at(index, games)
        action, value = limit_step(index, len(rungs), diff, se, games, openings, max_games, floor)
        history.append(
            {
                "index": index,
                "rung": rungs[index],
                "games": games,
                "gap": diff,
                "se": se,
                "low": lower_bound(diff, se),
                "action": action,
                "value": value,
            }
        )
        if action == "stop":
            return history
        if action == "extend":
            games = value
        else:
            index = value


def limit_conclusion(entry, openings, max_games, floor=LIMIT_FLOOR):
    """(Korean conclusion, shown) for the last entry of `limit_search`."""
    rung, diff, se, games = entry["rung"], entry["gap"], entry["se"], entry["games"]
    label = rung_label(rung)
    limit_name = f"한계 프로필(팩 {LIMIT_PACK}, {LIMIT_MULT / 1000:g}배)"
    if diff is None or se is None:
        return (
            f"측정 실패: `{label}`까지의 사슬에서 95% 구간을 구하지 못했습니다(대국이 저장되지 않은 사슬 칸이 있거나 "
            "레이팅 맞춤이 풀리지 않음). 엔진 오류를 확인하고 다시 재야 하며, 가문 팩을 고칠 근거는 아닙니다.",
            False,
        )
    low, high = diff - elo.Z95 * se, diff + elo.Z95 * se
    if rung != (LIMIT_PACK, LIMIT_MULT):
        if low >= floor:
            return (
                "예산을 더 줘도 같은 선수가 약해지지 않는다고 가정하면(이 가정은 직접 재지 않았습니다) "
                f"{limit_name}은 `{label}`보다 약하지 않습니다. 따라서 `{label}`의 95% 하한 {low:+.0f} Elo가 "
                f"한계의 하한이고, {floor:.0f} 이상을 확인했습니다.",
                True,
            )
        # limit_search does not stop here otherwise; kept for callers.
        return f"`{label}`에서 멈췄고 95% 하한은 {low:+.0f} Elo입니다. {floor:.0f} 이상은 확인하지 못했습니다.", False
    head = f"{limit_name}을 직접 쟀습니다. 한계는 {interval(diff, se)} Elo입니다."
    if low >= floor:
        return head + f" 95% 하한({low:+.0f})도 {floor:.0f} 이상입니다.", True
    if high < floor:
        return head + f" 구간 전체가 {floor:.0f} 아래입니다. 명세대로 먼저 가문 팩을 고쳐야 합니다.", False
    note = measure.extension_verdict(games, low, high, (floor,), openings, max_games)
    if games < max_games:
        return (
            head + f" 판정 보류({note}): 구간이 {floor:.0f}에 걸쳐 있으므로 오프닝을 늘려 다시 재야 합니다.",
            False,
        )
    judged = f" 구간이 {floor:.0f}에 걸치지만 판 수를 더 늘릴 수 없어({note}) 그 값으로 판정하면"
    if diff >= floor:
        return head + judged + f" {floor:.0f} 이상입니다.", True
    return head + judged + f" {floor:.0f}에 못 미칩니다. 명세대로 먼저 가문 팩을 고쳐야 합니다.", False


def completion_gaps(games, base_budget, league_budget, flaws, wide, flat=()):
    """Korean reasons why a stage measurement does not meet the spec's
    completion conditions (empty when it does): ladder steps <= 200 Elo,
    every step going up, >= 400 games per rung, the league budget, the three
    real flaws."""
    reasons = []
    if wide:
        reasons.append(f"사다리 칸 {MAX_STEP_ELO:.0f} Elo 초과")
    if flat:
        reasons.append("사다리 칸이 오르지 않음")
    if games < REQUIRED_GAMES:
        reasons.append(f"칸마다 {REQUIRED_GAMES}판 미만({games}판)")
    if base_budget != league_budget:
        reasons.append(f"리그 예산이 아님(B {base_budget:,}, 리그 {league_budget:,})")
    if set(flaws) != set(profiles.REAL_FLAWS):
        reasons.append("약점 세 가지의 평균이 아님")
    return reasons


def default_ladder(family):
    """The ladder of a family when --ladder is not given. The pack rungs
    climb for alpha-beta (about +90/+170/+140 Elo per step); for the
    families of milestone 3 some pack steps measured flat or negative
    (reports/m3-verification.md), so they use the budget ladder until their
    pack steps are measured."""
    return "pack" if measure.milestone_of(family) == "m2" else "budget"


def parse_stages(text):
    """Stages of the --stages option; '' or 'none' means no stage."""
    if text is None or text.strip().lower() in ("", "none"):
        return []
    try:
        stages = [int(s) for s in text.split(",") if s.strip()]
    except ValueError:
        raise ConfigError("stages must be 1, 2 or 3 (comma-separated) or 'none'") from None
    for stage in stages:
        if stage not in TARGET_GAP:
            raise ConfigError("stages must be 1, 2 or 3")
    return stages


# -- players and matches -------------------------------------------------------------


class Target:
    """One awakened profile to measure."""

    def __init__(self, ctx, stage, flaw, pack=None, mult_permille=None, signature=("aggression", 1)):
        self.stage = stage
        self.flaw = flaw
        configured = ctx.config.talent_permille(ctx.family_name(), stage)
        if mult_permille == configured:
            # The configured multiplier is left to the configuration, so a
            # calibration step (or --mult2/--mult3) at that value plays the
            # very jobs of the ladder and shares its games. An explicit value
            # would give the same job ids with another job hash, which the
            # batch refuses.
            mult_permille = None
        self.mult_permille = mult_permille
        self.effective_permille = mult_permille if mult_permille is not None else configured
        # The pack strength comes from the configuration unless given
        # ([talent.pack_level], spec "배율 맞추기").
        configured_pack = ctx.config.pack_level(ctx.family_name(), stage)
        self.pack = configured_pack if pack is None else int(pack)
        # The multiplier (and a pack strength other than the stage's own) is
        # part of the label (and so of every job id): a match played with
        # another multiplier or pack is another match.
        self.label = f"s{stage}-{flaw}-m{self.effective_permille}" + (
            "" if self.pack == profiles.default_pack_level(stage) else f"-p{self.pack}"
        )
        talent = profiles.talent_block(stage, self.pack, flaw, ctx.config.style_window_cp(stage))
        axis, sign = signature
        personality = {axis: 100 * sign} if axis else None
        born = profiles.make_profile(
            f"awakened{stage}-{flaw}", ctx.family_name(), 10, personality_values=personality, talent=talent
        )
        # The signature style: the largest axis goes to +-2.00.
        self.profile = profiles.apply_signature_style(born)
        self.signature = signature
        self.player = measure.as_player(self.profile, talent_mult_permille=mult_permille)


def rung_player(ctx, rung):
    """The player of a rung; the same spec for every target and chain match."""
    _, permille = rung
    return measure.as_player(
        rung_profile(ctx.profile("perfect"), rung), name=rung_label(rung), budget_mult_permille=permille
    )


def referee_fields(ctx, *players):
    """Extra job fields for the referee of a game between `players`."""
    from cec.game import _base_referee_profile  # the runner's own default referee

    profiles_ = [p.get("profile") for p in players]
    if max(profiles.pack_level(p) for p in profiles_) == 0:
        return {}
    referee = rung_referee(_base_referee_profile(ctx.config), profiles_)
    return {} if referee is None else {"referee_profile": referee}


def target_match(target, rung):
    return f"talent/{target.label}/{rung_key(rung)}"


def chain_match(low, high):
    return f"talent/chain/{rung_key(low)}-{rung_key(high)}"


def stats_of(store, run_id, match, games):
    rows = [g for g in measure.match_games(store, run_id, match) if g["meta"]["pair"] < games // 2]
    return elo.match_stats(measure.match_clusters(rows)), rows


def common_fields(ctx):
    return {"base_budget": ctx.base_budget, "referee_mode": "on_demand"}


def chain_links(needed):
    """The (low, high) chain links of the rungs `needed`."""
    return list(zip(needed, needed[1:]))


def chain_jobs(ctx, needed, games, counts=None):
    """Jobs of the chain up to the last rung of `needed`, `games` per link
    or counts[link] where given."""
    jobs = []
    for low, high in chain_links(needed):
        a, b = rung_player(ctx, high), rung_player(ctx, low)
        jobs += measure.pair_jobs(
            chain_match(low, high),
            a,
            b,
            (counts or {}).get((low, high), games),
            ctx.openings,
            ctx.run_seed,
            **common_fields(ctx),
            **referee_fields(ctx, a, b),
        )
    return jobs


def chain_matches(store, run_id, needed, games, counts=None):
    matches = []
    rows_all = []
    for low, high in chain_links(needed):
        s, rows = stats_of(store, run_id, chain_match(low, high), (counts or {}).get((low, high), games))
        matches.append({"a": rung_label(high), "b": rung_label(low), "stats": s, "kind": "chain", "low": low, "high": high})
        rows_all += rows
    return matches, rows_all


def fit_matches(matches):
    results = []
    for match in matches:
        s = match["stats"]
        if s["games"]:
            results.append((match["a"], match["b"], s["wins"], s["draws"], s["losses"]))
    return elo.fit_ratings(results, anchor=ANCHOR, prior_games=0.5)


def gap_of(fit, label):
    if label in fit["ratings"] and ANCHOR in fit["ratings"]:
        return elo.rating_difference(fit, label, ANCHOR)
    return None, None


def measure_targets(ctx, targets, rungs, games, probe, probe_stop=PROBE_STOP, log=True):
    """Plays what is needed and returns the fit and all match statistics.
    With `log` the probed, skipped and chosen rungs of every target are
    printed."""
    run = ctx.run_name(RUN)

    def target_jobs(target, rung, count):
        a, b = target.player, rung_player(ctx, rung)
        return measure.pair_jobs(
            target_match(target, rung), a, b, count, ctx.openings, ctx.run_seed, **common_fields(ctx), **referee_fields(ctx, a, b)
        )

    # Phase 1: probes up the ladder, one rung at a time for all targets.
    scores = {t.label: {} for t in targets}
    for rung in rungs:
        level = [t for t in targets if next_probe_rung(rungs, scores[t.label], probe_stop) == rung]
        if not level:
            break
        jobs = []
        for target in level:
            jobs += target_jobs(target, rung, probe)
        ctx.run(jobs, run)
        with ctx.store() as store:
            run_id = store.get_run(run)["id"]
            for target in level:
                s, _ = stats_of(store, run_id, target_match(target, rung), probe)
                scores[target.label][rung] = s["score"]

    chosen = {}
    skipped = {}
    beyond = []
    for target in targets:
        mine = scores[target.label]
        chosen[target.label] = choose_rungs(rungs, mine)
        skipped[target.label] = skipped_rungs(rungs, mine)
        if above_top(rungs, mine):
            beyond.append(target.label)
        probed = [r for r in rungs if r in mine]
        line = f"probe {target.label}: probed {', '.join(rung_label(r) for r in probed) or '-'}"
        if skipped[target.label]:
            last = probed[-1] if probed else None
            reason = (
                f" (score {mine[last]:.2f} <= {probe_stop:g} against {rung_label(last)})"
                if last is not None and mine[last] is not None
                else ""
            )
            line += f"; skipped {', '.join(rung_label(r) for r in skipped[target.label])}{reason}"
        line += f"; full matches against {', '.join(rung_label(r) for r in chosen[target.label])}"
        if log:
            print(line, flush=True)

    # Phase 2: full matches against the two nearest rungs, and the chain of
    # neighbouring rungs up to the highest rung in use.
    top = max([rungs.index(r) for picks in chosen.values() for r in picks] + [0])
    needed = rungs[: top + 1]
    jobs = chain_jobs(ctx, needed, games)
    for target in targets:
        for rung in chosen[target.label]:
            jobs += target_jobs(target, rung, games)
    ctx.run(jobs, run)

    all_games = []
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        matches, rows = chain_matches(store, run_id, needed, games)
        all_games += rows
        for target in targets:
            for rung in rungs:
                if rung in chosen[target.label]:
                    count, kind = games, "full"
                elif rung in scores[target.label]:
                    count, kind = probe, "probe"
                else:
                    continue
                s, rows = stats_of(store, run_id, target_match(target, rung), count)
                matches.append({"a": target.label, "b": rung_label(rung), "stats": s, "kind": kind})
                all_games += rows
    fit = fit_matches(matches)
    gaps = {target.label: gap_of(fit, target.label) for target in targets}
    return {
        "fit": fit,
        "gaps": gaps,
        "matches": matches,
        "chosen": chosen,
        "skipped": skipped,
        "scores": scores,
        "beyond": beyond,
        "rungs": rungs,
        "needed": needed,
        "games": all_games,
    }


def mean_gap(outcome, targets):
    """Mean distance over the targets with its standard error (the targets
    share the ladder games, so the error is an approximation)."""
    values = [outcome["gaps"][t.label] for t in targets if outcome["gaps"][t.label][0] is not None]
    if not values:
        return None, None
    mean = sum(v[0] for v in values) / len(values)
    if any(v[1] is None for v in values):
        return mean, None
    return mean, math.sqrt(sum(v[1] ** 2 for v in values)) / len(values)


def gap_interval(value, se):
    """(low, high) of the 95% interval of a gap; (None, None) if unknown."""
    if value is None or se is None:
        return None, None
    return value - elo.Z95 * se, value + elo.Z95 * se


def signature_of(args):
    axis = args.signature_axis
    if axis in ("", "none"):
        return (None, 0)
    if axis not in profiles.PERSONALITY:
        raise ConfigError(f"unknown personality axis {axis!r}")
    return (axis, 1 if args.signature_sign >= 0 else -1)


def signature_text(signature, stages, ctx):
    axis, sign = signature
    windows = ", ".join(f"{STAGE_KO[s]} {ctx.config.style_window_cp(s)}cp" for s in stages)
    if axis is None:
        return f"없음(성향 0). 근소한 후보 폭 {windows}"
    return f"`{axis}` {'+' if sign > 0 else '−'}2.00, 근소한 후보 폭 {windows}"


def interval(value, se):
    if value is None:
        return "-"
    if se is None:
        return f"{value:+.0f}"
    return f"{value:+.0f} [{value - elo.Z95 * se:+.0f}, {value + elo.Z95 * se:+.0f}]"


def probe_rule_text(probe, stop, where="프로필별 측정값"):
    """Korean description of the probe rule; `where` names the report
    section that lists the skipped rungs."""
    if stop < 0:
        return f"모든 칸에 탐색 대국 {probe}판(건너뛰는 칸 없음)"
    return (
        f"아래 칸부터 칸마다 탐색 대국 {probe}판. "
        f"득점률 {stop * 100:.0f}% 이하인 칸에서 탐색 끝(위 칸은 더 강하다고 보고 건너뜀, 건너뛴 칸은 '{where}'에 적음). "
        "본 대국 상대는 득점률이 50%에 가장 가까운 탐색 칸과 득점률이 가리키는 쪽의 이웃 칸"
        "(50%를 넘으면 탐색이 이어지므로 위쪽 이웃도 탐색한 칸). "
        "사다리 끝에서는 반대쪽 이웃, 탐색 대국이 없는 이웃(맨 아래 칸보다 약한 경우 등)은 탐색 없이 본 대국"
    )


def chain_steps(outcome, upto=None):
    """(low, high, fitted Elo or None, direct stats) of each chain link of
    the outcome, only links whose high rung is in `upto` when given."""
    fit = outcome["fit"]
    steps = []
    for low, high in chain_links(outcome["needed"]):
        if upto is not None and high not in upto:
            continue
        a, b = rung_label(high), rung_label(low)
        direct = next((m["stats"] for m in outcome["matches"] if m["kind"] == "chain" and m["a"] == a and m["b"] == b), None)
        diff = se = None
        if a in fit["ratings"] and b in fit["ratings"]:
            diff, se = elo.rating_difference(fit, a, b)
        steps.append((low, high, diff, se, direct))
    return steps


def wide_steps(outcome, upto=None):
    """Chain links whose fitted step is wider than MAX_STEP_ELO."""
    return [(low, high, diff) for low, high, diff, _, _ in chain_steps(outcome, upto) if diff is not None and diff > MAX_STEP_ELO]


def flat_steps(outcome, upto=None):
    """Chain links whose upper rung did not come out stronger (fitted step
    <= 0). The ladder logic (probe stop, bracketing rungs) assumes every
    rung is stronger than the one below; a family whose pack steps do not
    add strength breaks that, and the pack ladder does not suit it."""
    return [(low, high, diff) for low, high, diff, _, _ in chain_steps(outcome, upto) if diff is not None and diff <= 0]


def flat_step_hint(steps, context="stage"):
    """Korean advice for ladder steps that do not go up."""
    if not steps:
        return ""
    names = ", ".join(f"{rung_label(a)} → {rung_label(b)} ({elo_gap:+.0f} Elo)" for a, b, elo_gap in steps)
    text = f"위 칸이 아래 칸보다 강하지 않은 곳이 있습니다: {names}. 사다리는 칸마다 강해진다고 가정하므로 이 측정은 믿을 수 없습니다."
    if context == "stage":
        text += " 이 가문은 예산 배율만 쓰는 사다리(`--ladder budget`)로 다시 잽니다."
    return text


def ladder_lines(outcome, context="stage"):
    rows = []
    for low, high, diff, se, direct in chain_steps(outcome):
        if diff is None or direct is None:
            continue
        rows.append(
            (
                f"{rung_label(low)} → {rung_label(high)}",
                direct["games"],
                measure.fmt_pct(direct["score"]),
                elo.format_elo(direct),
                interval(diff, se),
            )
        )
    lines = measure.markdown_table(["사다리 칸", "판 수", "위 칸의 득점률", "맞대결 Elo 차 [95% 구간]", "전체 맞춤 Elo 차"], rows or [("-", 0, "-", "-", "-")])
    wide = wide_steps(outcome)
    if wide:
        lines += ["", wide_step_hint(wide, context)]
    flat = flat_steps(outcome)
    if flat:
        lines += ["", flat_step_hint(flat, context)]
    return lines


def beyond_lines(outcome):
    if not outcome.get("beyond"):
        return []
    top = outcome["rungs"][-1]
    return [
        "",
        f"사다리 꼭대기 `{rung_label(top)}`에도 탐색 대국에서 앞선 프로필이 있습니다: "
        + ", ".join(outcome["beyond"])
        + ". 그 거리는 사다리 밖으로 외삽한 값이므로 `--rung-max`를 올려 다시 재야 합니다.",
    ]


def match_lines(outcome, targets):
    rows = []
    for target in targets:
        for match in outcome["matches"]:
            if match["a"] != target.label:
                continue
            s = match["stats"]
            if not s["games"]:
                continue
            rows.append(
                (
                    target.label,
                    match["b"],
                    "본 대국" if match["kind"] == "full" else "탐색 대국",
                    s["games"],
                    f"+{s['wins']} ={s['draws']} -{s['losses']}",
                    measure.fmt_pct(s["score"]),
                    elo.format_elo(s),
                )
            )
    return measure.markdown_table(["각성 프로필", "상대", "종류", "판 수", "승무패", "득점률", "Elo 차 [95% 구간]"], rows)


def skipped_text(outcome, target):
    skipped = outcome["skipped"][target.label]
    if not skipped:
        return "-"
    return ", ".join(rung_label(r) for r in skipped)


def calibration_skips(outcome, targets):
    """Skipped rungs of one calibration step, per flaw ("-" for none)."""
    parts = [f"{FLAW_KO.get(t.flaw, t.flaw)}: {skipped_text(outcome, t)}" for t in targets if outcome["skipped"][t.label]]
    return "; ".join(parts) or "-"


def ladder_part(ctx, args, rungs, stages):
    """The stage ladder measurement: header rows, report body, games, exit code."""
    flaws = [f.strip() for f in args.flaws.split(",") if f.strip()]
    overrides = {2: args.mult2, 3: args.mult3}
    packs = {2: args.pack2, 3: args.pack3}
    targets = []
    for stage in stages:
        mult = overrides.get(stage)
        for flaw in flaws:
            if flaw not in profiles.FLAWS:
                raise ConfigError(f"unknown flaw {flaw!r}")
            targets.append(
                Target(
                    ctx,
                    stage,
                    flaw,
                    pack=packs.get(stage),
                    mult_permille=None if mult is None else int(round(mult * 1000)),
                    signature=signature_of(args),
                )
            )
    # The spec's extension rule: double the full matches while the interval
    # of a stage's mean straddles one end of its target range.
    games = args.games
    while True:
        # The probes do not change when the full matches are extended, so
        # their log is printed once.
        outcome = measure_targets(ctx, targets, rungs, games, args.probe, args.probe_stop, log=games == args.games)
        more = None
        for stage in stages:
            mean, se = mean_gap(outcome, [t for t in targets if t.stage == stage])
            low, high = gap_interval(mean, se)
            lines_judged = (TARGET_GAP[stage] - TOLERANCE[stage], TARGET_GAP[stage] + TOLERANCE[stage])
            step = measure.extended_games(games, low, high, lines_judged, ctx.openings, args.max_games)
            if step is not None:
                more = step
        if more is None:
            break
        games = more

    extra = [
        ("가문", ctx.family_name()),
        ("사다리", ladder_text(args.ladder, rungs)),
        (
            "칸마다 판 수",
            f"본 대국 {games}판({args.games}판에서 시작, 차수 평균의 95% 구간이 목표 범위의 끝에 걸치면 두 배씩 "
            f"최대 {measure.max_match_games(ctx.openings, args.max_games):,}판), 탐색 대국 {args.probe}판",
        ),
        ("탐색 규칙", probe_rule_text(args.probe, args.probe_stop)),
        ("완료 조건", f"사다리 한 칸 {MAX_STEP_ELO:.0f} Elo 이하, 칸마다 {REQUIRED_GAMES}판 이상, 리그 예산, 약점 세 가지의 평균"),
        (
            "재능 예산 배율",
            ", ".join(
                f"{STAGE_KO[s]} {next(t for t in targets if t.stage == s).effective_permille / 1000:g}배"
                for s in stages
            ),
        ),
        ("간판 성향", signature_text(signature_of(args), stages, ctx)),
    ]
    lines = ["## 결론", ""]
    summary_rows = []
    verdicts = []
    for stage in stages:
        group = [t for t in targets if t.stage == stage]
        mean, se = mean_gap(outcome, group)
        goal = TARGET_GAP[stage]
        tol = TOLERANCE[stage]
        low, high = gap_interval(mean, se)
        straddling = measure.extension_verdict(games, low, high, (goal - tol, goal + tol), ctx.openings, args.max_games)
        undecided = bool(straddling) and games < args.max_games
        ok = mean is not None and abs(mean - goal) <= tol and not undecided
        # The spec's completion conditions, with the ladder steps this
        # stage's targets actually stand on.
        top = max(rungs.index(r) for t in group for r in outcome["chosen"][t.label])
        gaps = completion_gaps(
            games,
            ctx.base_budget,
            ctx.league_base_budget,
            flaws,
            wide_steps(outcome, rungs[: top + 1]),
            flat_steps(outcome, rungs[: top + 1]),
        )
        verdicts.append(ok and not gaps)
        if mean is None:
            word = "측정 없음"
        elif undecided:
            word = f"판정 보류 ({straddling})"
        else:
            word = ("통과" if ok else "목표 밖") + (f" ({straddling}, 그 값으로 판정)" if straddling else "")
            if gaps:
                if ok:
                    word = f"값은 목표 안이지만 부분 실행 (완료 조건 미충족: {', '.join(gaps)})"
                else:
                    word += f", 부분 실행 (완료 조건 미충족: {', '.join(gaps)})"
        summary_rows.append((STAGE_KO[stage], f"{goal:+.0f} ± {tol:.0f}", interval(mean, se), word))
        lines.append(
            f"- {STAGE_KO[stage]} 각성: 만점 선수 대비 **{interval(mean, se)}** Elo (약점 {len(group)}가지의 평균). "
            f"목표 {goal:+.0f} ± {tol:.0f}: {word}."
        )
    lines += [
        "- 값은 사다리의 모든 대국을 한꺼번에 맞춘 최대가능도 레이팅에서 나온 차이이고, 대괄호는 95% 구간입니다.",
        "",
        "## 차수별 판정",
        "",
    ]
    lines += measure.markdown_table(["각성", "목표 (만점 선수 대비)", "측정 [95% 구간]", "판정"], summary_rows)
    lines += ["", "## 프로필별 측정값", ""]
    lines += measure.markdown_table(
        ["각성", "약점", "가문 팩", "예산 배율", "만점 선수 대비 Elo [95% 구간]", "본 대국 상대", "탐색을 건너뛴 칸"],
        [
            (
                STAGE_KO[t.stage],
                FLAW_KO.get(t.flaw, t.flaw),
                t.profile["talent"]["pack_level"],
                f"{t.effective_permille / 1000:g}배",
                interval(*outcome["gaps"][t.label]),
                ", ".join(rung_label(r) for r in outcome["chosen"][t.label]),
                skipped_text(outcome, t),
            )
            for t in targets
        ],
    )
    lines += beyond_lines(outcome)
    lines += ["", "## 사다리", ""]
    lines += ladder_lines(outcome)
    lines += ["", "## 대국 결과", ""]
    lines += match_lines(outcome, targets)
    lines.append("")
    printed = [f"stage {row[0]}: {row[2]}  target {row[1]}  {row[3]}" for row in summary_rows]
    # The chain matches as far as they were played, for the limit
    # measurement to read at that size.
    counts = {link: games for link in chain_links(outcome["needed"])}
    return {
        "extra": extra,
        "lines": lines,
        "games": outcome["games"],
        "code": 0 if all(verdicts) else 1,
        "printed": printed,
        "chain_counts": counts,
        "referee_rungs": rungs,
    }


def limit_part(ctx, args, shared=None):
    """The limit measurement (spec "한계 측정") on the pack ladder's chain.
    `shared` maps chain links the stage ladder has already played to their
    game count; those links are read at that size (no new games)."""
    rungs = limit_rungs(args.rung_step)
    start = rungs.index((LIMIT_PACK, 1000))
    run = ctx.run_name(RUN)
    shared = shared or {}
    state = {}

    def measure_at(index, games):
        needed = rungs[: index + 1]
        counts = {link: max(games, shared.get(link, 0)) for link in chain_links(needed)}
        ctx.run(chain_jobs(ctx, needed, games, counts), run)
        with ctx.store() as store:
            run_id = store.get_run(run)["id"]
            matches, rows = chain_matches(store, run_id, needed, games, counts)
        fit = fit_matches(matches)
        state["outcome"] = {"fit": fit, "matches": matches, "needed": needed, "games": rows}
        diff, se = gap_of(fit, rung_label(rungs[index]))
        low = lower_bound(diff, se)
        print(
            f"limit {rung_label(rungs[index])} at {games} games per link: gap {interval(diff, se)} "
            f"(95% lower bound {'-' if low is None else format(low, '+.0f')}, need {LIMIT_FLOOR:+.0f})",
            flush=True,
        )
        return diff, se

    history = limit_search(rungs, start, args.games, measure_at, ctx.openings, args.max_games)
    last = history[-1]
    conclusion, shown = limit_conclusion(last, ctx.openings, args.max_games)
    league = ctx.base_budget == ctx.league_base_budget
    if not league:
        conclusion += (
            f" 다만 리그 예산이 아니므로(B {ctx.base_budget:,}, 리그 {ctx.league_base_budget:,}) "
            "부분 실행이고 완료 조건은 아직 미충족입니다."
        )
    outcome = state["outcome"]
    extra = [
        (
            "한계 측정 사슬",
            ladder_text("pack", outcome["needed"])
            + f", 사슬 칸마다 {last['games']}판({args.games}판에서 시작; 차수 측정에서 더 둔 칸은 그 판 수까지 씀, "
            "사슬 대국만 맞춘 레이팅)",
        ),
    ]
    actions = {"step": "한 칸 위로", "stop": "멈춤"}
    lines = [
        "## 한계 측정",
        "",
        f"- 방법: 명세의 한계 측정은 가문 팩을 모두 켜고(팩 {LIMIT_PACK}단계) 예산 {LIMIT_MULT / 1000:g}배인 선수를 "
        "만점 선수와 비교합니다. 팩 사다리의 사슬(만점 선수 → 팩 1·2·3단계 → 팩 3에 예산을 올린 칸)을 "
        f"팩 3 1배에서 시작해 예산 {args.rung_step:g}배씩 한 칸씩 늘리고, 칸마다 {args.games}판에서 시작합니다. "
        f"가장 높은 칸의 만점 선수 대비 차의 95% 하한이 {LIMIT_FLOOR:.0f} 이상이면 멈춥니다. "
        f"점 추정이 {LIMIT_FLOOR:.0f} 이상인데 구간이 {LIMIT_FLOOR:.0f}에 걸치면 먼저 사슬의 판 수를 두 배로 늘리고"
        f"(최대 {measure.max_match_games(ctx.openings, args.max_games):,}판), "
        f"{LIMIT_MULT / 1000:g}배 칸에서는 구간이 걸치는 동안 두 배씩 늘린 뒤 그 값으로 판정합니다(명세의 측정 규칙). "
        "값은 사슬 대국만 맞춘 최대가능도 레이팅입니다.",
        "- 32배보다 낮은 칸에서 멈추면, 예산을 더 줘도 약해지지 않는다는 가정 아래의 하한입니다. "
        "또 여러 칸에서 차례로 하한을 보므로 실제 신뢰 수준은 95%보다 조금 낮습니다.",
        f"- 가장 높게 잰 칸: `{rung_label(last['rung'])}`, 만점 선수 대비 **{interval(last['gap'], last['se'])}** Elo "
        f"(사슬 칸마다 {last['games']}판).",
        f"- 결론: {conclusion}",
        "",
    ]
    lines += measure.markdown_table(
        ["순서", "가장 높은 칸", "사슬 칸마다 판 수", "만점 선수 대비 Elo [95% 구간]", "95% 하한", "다음"],
        [
            (
                i + 1,
                rung_label(h["rung"]),
                h["games"],
                interval(h["gap"], h["se"]),
                "-" if h["low"] is None else f"{h['low']:+.0f}",
                f"판 수 두 배({h['value']}판)" if h["action"] == "extend" else actions[h["action"]],
            )
            for i, h in enumerate(history)
        ],
    )
    lines += ["", "### 한계 측정 사슬", ""]
    lines += ladder_lines(outcome, "limit")
    lines.append("")
    passed = shown and league
    word = "shown" if shown else ("failed" if last["value"] == "failed" else "not shown")
    printed = [
        f"limit: {rung_label(last['rung'])} {interval(last['gap'], last['se'])} at {last['games']} games  "
        f"{word} >= {LIMIT_FLOOR:.0f}" + ("" if league else "  (partial run: not the league budget)")
    ]
    return {
        "extra": extra,
        "lines": lines,
        "games": outcome["games"],
        "code": 0 if passed else 1,
        "printed": printed,
        "referee_rungs": outcome["needed"],
    }


def error_lines(ctx):
    with ctx.store() as store:
        run = store.get_run(ctx.run_name(RUN))
        if run is None:
            return []
        errors = measure.error_summary(store, run["id"])
    return [
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]


def run_measurement(ctx, args, rungs, stages):
    """Stage ladder and/or limit measurement into one report."""
    parts = []
    if stages:
        parts.append(ladder_part(ctx, args, rungs, stages))
    if args.limit:
        shared = parts[0]["chain_counts"] if parts else None
        parts.append(limit_part(ctx, args, shared))
    games = {}
    for part in parts:
        for game in part["games"]:
            games[game["id"]] = game
    if stages:
        title = measure.tool_title(ctx, "마일스톤 2 알파베타 재능 검증 리포트", "재능 검증 리포트")
    else:
        title = measure.tool_title(ctx, "마일스톤 2 알파베타 한계 측정 리포트", "한계 측정 리포트")
    extra = [("가문", ctx.family_name())] if not stages else []
    for part in parts:
        extra += part["extra"]
    extra.append(("심판", referee_text([r for part in parts for r in part["referee_rungs"]])))
    lines = measure.header_lines(title, ctx, len(games), extra=extra)
    for part in parts:
        lines += part["lines"]
    lines += error_lines(ctx)
    lines += measure.cost_lines(list(games.values()))
    measure.write_report(ctx.report_path, lines)
    for part in parts:
        for line in part["printed"]:
            print(line)
    return 0 if all(part["code"] == 0 for part in parts) else 1


def run_calibration(ctx, args, rungs):
    stage = args.calibrate
    if stage not in (2, 3):
        raise ConfigError("--calibrate takes stage 2 or 3 (stage 1 has no budget multiplier)")
    flaws = [f.strip() for f in args.flaws.split(",") if f.strip()]
    goal = args.target if args.target is not None else TARGET_GAP[stage]
    low_bound = int(round(args.min_mult * 1000))
    high_bound = int(round(args.max_mult * 1000))
    current = ctx.config.talent_permille(ctx.family_name(), stage)
    if args.start_mult is not None:
        current = int(round(args.start_mult * 1000))
    current = max(low_bound, min(high_bound, current))
    history = []
    all_games = {}
    tried = set()
    for _ in range(args.max_iter):
        tried.add(current)
        pack = {2: args.pack2, 3: args.pack3}.get(stage)
        targets = [
            Target(ctx, stage, flaw, pack=pack, mult_permille=current, signature=signature_of(args)) for flaw in flaws
        ]
        outcome = measure_targets(ctx, targets, rungs, args.games, args.probe, args.probe_stop)
        for game in outcome["games"]:
            all_games[game["id"]] = game
        mean, se = mean_gap(outcome, targets)
        history.append({"mult": current, "gap": mean, "se": se, "outcome": outcome, "targets": targets})
        print(f"multiplier {current / 1000:g}: gap {interval(mean, se)} (target {goal:+.0f})")
        if mean is None or abs(mean - goal) <= args.stop_within:
            break
        slope = args.slope
        known = [h for h in history if h["gap"] is not None]
        if len(known) >= 2:
            a, b = sorted(known, key=lambda h: abs(h["gap"] - goal))[:2]
            span = math.log2(b["mult"]) - math.log2(a["mult"])
            if span != 0:
                measured = (b["gap"] - a["gap"]) / span
                if measured >= 20.0:
                    slope = measured
        step = (goal - mean) / slope
        proposal = current * (2.0 ** max(-2.0, min(2.0, step)))
        proposal = int(round(proposal / 10.0)) * 10
        proposal = max(low_bound, min(high_bound, proposal))
        if proposal in tried:
            break
        current = proposal

    known = [h for h in history if h["gap"] is not None]
    best = min(known, key=lambda h: abs(h["gap"] - goal)) if known else None
    below = [h for h in known if h["gap"] <= goal]
    above = [h for h in known if h["gap"] >= goal]
    interpolated = None
    if below and above:
        a = max(below, key=lambda h: h["gap"])
        b = min(above, key=lambda h: h["gap"])
        if a["mult"] != b["mult"] and a["gap"] != b["gap"]:
            x = math.log2(a["mult"]) + (goal - a["gap"]) * (math.log2(b["mult"]) - math.log2(a["mult"])) / (b["gap"] - a["gap"])
            interpolated = 2.0 ** x

    games = list(all_games.values())
    lines = measure.header_lines(
        measure.tool_title(
            ctx,
            f"마일스톤 2 알파베타 재능 예산 배율 맞추기 ({STAGE_KO[stage]} 각성)",
            f"재능 예산 배율 맞추기 ({STAGE_KO[stage]} 각성)",
        ),
        ctx,
        len(games),
        extra=[
            ("가문", ctx.family_name()),
            ("목표", f"만점 선수 대비 {goal:+.0f} Elo (허용 ±{TOLERANCE[stage]:.0f})"),
            ("약점", ", ".join(FLAW_KO.get(f, f) for f in flaws)),
            ("사다리", ladder_text(args.ladder, rungs)),
            ("칸마다 판 수", f"본 대국 {args.games}판, 탐색 대국 {args.probe}판"),
            ("탐색 규칙", probe_rule_text(args.probe, args.probe_stop, "측정 순서")),
            ("심판", referee_text(rungs)),
            ("간판 성향", signature_text(signature_of(args), [stage], ctx)),
        ],
    )
    lines += ["## 결론", ""]
    if best is None:
        lines += ["측정된 값이 없습니다.", ""]
    else:
        lines.append(
            f"- 잰 배율 가운데 목표에 가장 가까운 값은 **{best['mult'] / 1000:g}배**입니다 "
            f"(만점 선수 대비 {interval(best['gap'], best['se'])} Elo)."
        )
        if interpolated is not None:
            lines.append(f"- 목표 양쪽의 두 측정값을 log2(배율)로 보간하면 약 **{interpolated / 1000:.2f}배**입니다.")
        if best["mult"] <= low_bound and best["gap"] > goal + TOLERANCE[stage]:
            lines.append("- 배율을 하한까지 내려도 목표보다 강합니다. 명세대로 배율 대신 가문 팩의 세기를 낮춰야 합니다.")
        if best["mult"] >= high_bound and best["gap"] < goal - TOLERANCE[stage]:
            lines.append("- 배율을 상한까지 올려도 목표에 못 미칩니다. 가문 팩을 고치거나 목표를 줄이는 제안이 필요합니다.")
        lines.append(
            f"- 확정하려면 `config/league.toml`의 `[talent.budget_mult.{ctx.family_name()}]` `stage{stage}` 값을 바꾸고 "
            "사다리 측정(`tools/m2_talent.py`)을 400판 이상으로 다시 돌립니다."
        )
        lines.append("")
    lines += ["## 측정 순서", ""]
    lines += measure.markdown_table(
        ["순서", "예산 배율", "만점 선수 대비 Elo [95% 구간]", "목표와의 차"]
        + [FLAW_KO.get(f, f) for f in flaws]
        + ["탐색을 건너뛴 칸"],
        [
            [i + 1, f"{h['mult'] / 1000:g}배", interval(h["gap"], h["se"]), "-" if h["gap"] is None else f"{h['gap'] - goal:+.0f}"]
            + [interval(*h["outcome"]["gaps"][t.label]) for t in h["targets"]]
            + [calibration_skips(h["outcome"], h["targets"])]
            for i, h in enumerate(history)
        ],
    )
    if history:
        last = history[-1]
        lines += beyond_lines(last["outcome"])
        lines += ["", "## 사다리 (마지막 측정 기준)", ""]
        lines += ladder_lines(last["outcome"])
        lines += ["", "## 대국 결과 (마지막 측정 기준)", ""]
        lines += match_lines(last["outcome"], last["targets"])
        lines.append("")
    lines += measure.cost_lines(games)
    measure.write_report(ctx.report_path, lines)
    if best is not None:
        print(f"closest: multiplier {best['mult'] / 1000:g} with gap {interval(best['gap'], best['se'])}")
    return 0


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=400)
    parser.add_argument("--stages", default="1,2,3", help="awakening stages to measure ('none': only --limit)")
    parser.add_argument("--flaws", default=",".join(profiles.REAL_FLAWS), help="flaws to average over")
    parser.add_argument("--probe", type=int, default=40, help="games of a probe match")
    parser.add_argument(
        "--probe-stop",
        type=float,
        default=PROBE_STOP,
        help="stop probing higher rungs after a probe score at or below this (negative: probe every rung)",
    )
    parser.add_argument("--max-games", type=int, default=measure.MAX_MATCH_GAMES, help="upper limit when the matches are extended")
    parser.add_argument(
        "--signature-axis",
        default="aggression",
        help="personality axis raised to +-2.00 by the signature style ('none': neutral personality)",
    )
    parser.add_argument("--signature-sign", type=int, default=1, help="+1 or -1")
    parser.add_argument(
        "--ladder",
        choices=LADDERS,
        default=None,
        help="pack: perfect player with family pack 0..3, then pack 3 with larger budgets; "
        "budget: perfect player with budget multipliers only (default: pack for alpha-beta and baseline, "
        "budget for the families of milestone 3, whose pack steps are not shown to add strength yet)",
    )
    parser.add_argument("--rung-step", type=float, default=2.0, help="budget factor between budget rungs")
    parser.add_argument(
        "--rung-max",
        type=float,
        default=None,
        help="largest budget multiplier of the ladder (default by ladder and highest stage, see DEFAULT_RUNG_MAX)",
    )
    parser.add_argument(
        "--limit",
        action="store_true",
        help="limit measurement: extend the pack-3 chain until pack 3 is shown >= 600 Elo above the perfect player, up to x32",
    )
    parser.add_argument("--pack2", type=int, default=None, choices=(0, 1, 2, 3),
                        help="family pack strength of stage 2 (default: configuration [talent.pack_level])")
    parser.add_argument("--pack3", type=int, default=None, choices=(0, 1, 2, 3),
                        help="family pack strength of stage 3 (default: configuration [talent.pack_level])")
    parser.add_argument("--mult2", type=float, default=None, help="talent budget multiplier of stage 2 (default: configuration)")
    parser.add_argument("--mult3", type=float, default=None, help="talent budget multiplier of stage 3 (default: configuration)")
    parser.add_argument("--calibrate", type=int, default=None, metavar="STAGE", help="search the multiplier of this stage")
    parser.add_argument("--target", type=float, default=None, help="target gap in Elo (calibration)")
    parser.add_argument("--start-mult", type=float, default=None, help="first multiplier tried (calibration)")
    parser.add_argument("--min-mult", type=float, default=1.0)
    parser.add_argument("--max-mult", type=float, default=32.0)
    parser.add_argument("--max-iter", type=int, default=5)
    parser.add_argument("--slope", type=float, default=150.0, help="assumed Elo per budget doubling for the first step")
    parser.add_argument("--stop-within", type=float, default=20.0, help="stop when this close to the target")
    args = parser.parse_args(argv)
    if args.family is not None:
        args.family = args.family.strip() or None
    if args.ladder is None:
        args.ladder = default_ladder(args.family)
    if args.calibrate and args.limit:
        raise ConfigError("--limit cannot be combined with --calibrate")
    stages = [] if args.calibrate else parse_stages(args.stages)
    if not args.calibrate and not stages and not args.limit:
        raise ConfigError("nothing to measure: give --stages or --limit")
    if args.probe_stop >= 0.5:
        # At 50% or above a target could stop on a rung it beats and be
        # matched against an unprobed neighbour above.
        raise ConfigError("--probe-stop must be below 0.5 (negative: probe every rung)")
    if args.rung_step <= 1.0:
        raise ConfigError("--rung-step must be greater than 1")
    if args.games < 2 or args.games % 2:
        raise ConfigError("--games must be even and at least 2")
    if (stages or args.calibrate) and (args.probe < 2 or args.probe % 2 or args.probe > args.games):
        raise ConfigError("--probe must be even, at least 2 and not more than --games")
    if args.calibrate:
        tool = "talent-calibration"
    elif not stages:
        tool = "talent-limit"
    else:
        tool = "talent"
    if args.db is None:
        # All modes share one database, so calibration and the limit
        # measurement reuse ladder games (runs carry the family in their
        # name, so families do not mix).
        args.db = os.path.join(ROOT, "data", measure.milestone_of(args.family), "talent.sqlite")
    ctx = measure.Context(args, tool)
    rungs = None
    top_stage = args.calibrate or (max(stages) if stages else None)
    if top_stage is not None:
        top = args.rung_max if args.rung_max is not None else DEFAULT_RUNG_MAX[args.ladder].get(top_stage, 32.0)
        rungs = ladder_rungs(args.ladder, args.rung_step, top)
        if len(rungs) < 2:
            raise ConfigError("the ladder needs at least two rungs; check --rung-step and --rung-max")
    if args.calibrate:
        return run_calibration(ctx, args, rungs)
    return run_measurement(ctx, args, rungs, stages)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
