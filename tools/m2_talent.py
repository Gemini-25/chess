#!/usr/bin/env python3
"""Talent verification of one family (milestone 2: alpha-beta; milestone 3: --family X).

Ladder mode (default) measures how far each awakened profile stands above
the perfect player (all abilities 20). The rungs of the ladder are the
perfect player with budget multipliers 1, 2, 4, ... so that no step has to
be measured across a gap of several hundred Elo:

  1. every awakened profile plays a short probe against every rung;
  2. the two rungs closest to it get the full match (--games);
  3. neighbouring rungs play each other (--games) up to the highest rung
     that is needed;
  4. one maximum-likelihood rating fit over all those games gives the
     distance to the perfect player with a 95% interval.

A stage is judged on the mean over the three flaws: stage 1 = perfect +-50,
stage 2 = +250 +-75, stage 3 = +600 +-100 Elo. Following the spec's
measurement rule the full matches are doubled while the 95% interval of
that mean straddles one end of the target range, up to 1,600 games and up to
two games per opening of the set.

Every awakened profile carries its signature style (spec "간판 성향"): one
personality axis at +-2.00 (--signature-axis, --signature-sign; default
aggression +2) and the wider root style window of its stage. Target
strength is measured with that cost included.

    .venv/bin/python tools/m2_talent.py --games 400 --jobs 3
    .venv/bin/python tools/m2_talent.py --stages 2 --flaws glass_mental --games 200

Calibration mode searches the talent budget multiplier of one stage that
gives the target gap (secant steps on log2 of the multiplier):

    .venv/bin/python tools/m2_talent.py --calibrate 2 --games 200 --jobs 3

    .venv/bin/python tools/m2_talent.py --family mcts --games 400        (reports/m3-talent-mcts.md)
    .venv/bin/python tools/m2_talent.py --family mcts --calibrate 3 --rung-max 32

Resumable. Writes reports/m2-talent.md (reports/m2-talent-calibration.md in
calibration mode) for alpha-beta, reports/m3-talent[-calibration]-<family>.md
for the families of milestone 3. The talent multipliers are read from
[talent.budget_mult.<family>] of the configuration.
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
DEFAULT_RUNG_MAX = {1: 2.0, 2: 8.0, 3: 32.0}
ANCHOR = "perfect-x1"
STAGE_KO = {1: "1차", 2: "2차", 3: "3차"}
FLAW_KO = {"none": "약점 없음", "glass_mental": "유리 멘탈", "endgame": "종반 약점", "budget_binge": "예산 폭식"}
MAX_STEP_ELO = 200.0


def rung_label(permille):
    return f"perfect-x{permille / 1000:g}"


def build_rungs(step, top):
    rungs = []
    value = 1000
    while value <= int(round(top * 1000)) + 1:
        rungs.append(value)
        value = int(round(value * step))
        if step <= 1.0:
            break
    return rungs


class Target:
    """One awakened profile to measure."""

    def __init__(self, ctx, stage, flaw, pack=None, mult_permille=None, signature=("aggression", 1)):
        self.stage = stage
        self.flaw = flaw
        self.mult_permille = mult_permille
        self.effective_permille = (
            mult_permille if mult_permille is not None else ctx.config.talent_permille(ctx.family_name(), stage)
        )
        # The pack strength comes from the configuration unless given
        # ([talent.pack_level], spec "배율 맞추기").
        configured = ctx.config.pack_level(ctx.family_name(), stage)
        self.pack = configured if pack is None else int(pack)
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


def rung_player(ctx, permille):
    return measure.as_player(ctx.profile("perfect"), name=rung_label(permille), budget_mult_permille=permille)


def target_match(target, rung):
    return f"talent/{target.label}/x{rung}"


def chain_match(low, high):
    return f"talent/chain/x{low}-x{high}"


def stats_of(store, run_id, match, games):
    rows = [g for g in measure.match_games(store, run_id, match) if g["meta"]["pair"] < games // 2]
    return elo.match_stats(measure.match_clusters(rows)), rows


def choose_rungs(rungs, scores):
    """The rung whose probe score is closest to 50% and its neighbour on
    the side the score points to (two adjacent rungs bracket the target)."""
    known = [r for r in rungs if r in scores]
    if not known:
        return list(rungs[:2])
    best = min(known, key=lambda r: (abs(scores[r] - 0.5), r))
    index = rungs.index(best)
    step = 1 if scores[best] > 0.5 else -1
    for neighbour in (index + step, index - step):
        if 0 <= neighbour < len(rungs):
            return sorted((best, rungs[neighbour]))
    return [best]


def measure_targets(ctx, targets, rungs, games, probe):
    """Plays what is needed and returns the fit and all match statistics."""
    common = {"base_budget": ctx.base_budget, "referee_mode": "on_demand"}
    run = ctx.run_name(RUN)

    def target_jobs(target, rung, count):
        return measure.pair_jobs(
            target_match(target, rung), target.player, rung_player(ctx, rung), count, ctx.openings, ctx.run_seed, **common
        )

    # Phase 1: probes against every rung.
    jobs = []
    for target in targets:
        for rung in rungs:
            jobs += target_jobs(target, rung, probe)
    ctx.run(jobs, run)

    chosen = {}
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        for target in targets:
            scores = {}
            for rung in rungs:
                s, _ = stats_of(store, run_id, target_match(target, rung), probe)
                if s["score"] is not None:
                    scores[rung] = s["score"]
            chosen[target.label] = choose_rungs(rungs, scores)

    # Phase 2: full matches against the two nearest rungs, and the chain of
    # neighbouring rungs up to the highest rung in use.
    top = max([r for picks in chosen.values() for r in picks] + [rungs[0]])
    needed = [r for r in rungs if r <= top]
    jobs = []
    for low, high in zip(needed, needed[1:]):
        jobs += measure.pair_jobs(
            chain_match(low, high), rung_player(ctx, high), rung_player(ctx, low), games, ctx.openings, ctx.run_seed, **common
        )
    for target in targets:
        for rung in chosen[target.label]:
            jobs += target_jobs(target, rung, games)
    ctx.run(jobs, run)

    results = []
    matches = []
    all_games = []
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        for low, high in zip(needed, needed[1:]):
            s, rows = stats_of(store, run_id, chain_match(low, high), games)
            matches.append({"a": rung_label(high), "b": rung_label(low), "stats": s, "kind": "chain"})
            all_games += rows
        for target in targets:
            for rung in rungs:
                count = games if rung in chosen[target.label] else probe
                s, rows = stats_of(store, run_id, target_match(target, rung), count)
                kind = "full" if rung in chosen[target.label] else "probe"
                matches.append({"a": target.label, "b": rung_label(rung), "stats": s, "kind": kind})
                all_games += rows
        errors = measure.error_summary(store, run_id)
    for match in matches:
        s = match["stats"]
        if s["games"]:
            results.append((match["a"], match["b"], s["wins"], s["draws"], s["losses"]))
    fit = elo.fit_ratings(results, anchor=ANCHOR, prior_games=0.5)
    gaps = {}
    for target in targets:
        if target.label in fit["ratings"] and ANCHOR in fit["ratings"]:
            diff, se = elo.rating_difference(fit, target.label, ANCHOR)
            gaps[target.label] = (diff, se)
        else:
            gaps[target.label] = (None, None)
    return {
        "fit": fit,
        "gaps": gaps,
        "matches": matches,
        "chosen": chosen,
        "needed": needed,
        "games": all_games,
        "errors": errors,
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


def ladder_lines(outcome):
    fit = outcome["fit"]
    rows = []
    wide = []
    needed = outcome["needed"]
    for low, high in zip(needed, needed[1:]):
        a, b = rung_label(high), rung_label(low)
        if a in fit["ratings"] and b in fit["ratings"]:
            diff, se = elo.rating_difference(fit, a, b)
            direct = next(m["stats"] for m in outcome["matches"] if m["kind"] == "chain" and m["a"] == a and m["b"] == b)
            rows.append((f"{b} → {a}", direct["games"], measure.fmt_pct(direct["score"]), elo.format_elo(direct), interval(diff, se)))
            if diff > MAX_STEP_ELO:
                wide.append(f"{b} → {a} ({diff:.0f} Elo)")
    lines = measure.markdown_table(["사다리 칸", "판 수", "위 칸의 득점률", "맞대결 Elo 차 [95% 구간]", "전체 맞춤 Elo 차"], rows or [("-", 0, "-", "-", "-")])
    if wide:
        lines += ["", "한 칸이 200 Elo를 넘는 곳이 있습니다: " + ", ".join(wide) + ". `--rung-step`을 줄여 다시 재야 합니다."]
    return lines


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


def run_ladder(ctx, args, rungs):
    stages = [int(s) for s in args.stages.split(",") if s.strip()]
    flaws = [f.strip() for f in args.flaws.split(",") if f.strip()]
    overrides = {2: args.mult2, 3: args.mult3}
    packs = {2: args.pack2, 3: args.pack3}
    targets = []
    for stage in stages:
        if stage not in TARGET_GAP:
            raise ConfigError("stages must be 1, 2 or 3")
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
        outcome = measure_targets(ctx, targets, rungs, games, args.probe)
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

    lines = measure.header_lines(
        measure.tool_title(ctx, "마일스톤 2 알파베타 재능 검증 리포트", "재능 검증 리포트"),
        ctx,
        len(outcome["games"]),
        extra=[
            ("가문", ctx.family_name()),
            ("사다리", ", ".join(rung_label(r) for r in rungs) + " (만점 선수의 예산 배율)"),
            (
                "칸마다 판 수",
                f"본 대국 {games}판({args.games}판에서 시작, 차수 평균의 95% 구간이 목표 범위의 끝에 걸치면 두 배씩 "
                f"최대 {measure.max_match_games(ctx.openings, args.max_games):,}판), 탐색 대국 {args.probe}판",
            ),
            (
                "재능 예산 배율",
                ", ".join(
                    f"{STAGE_KO[s]} {next(t for t in targets if t.stage == s).effective_permille / 1000:g}배"
                    for s in stages
                ),
            ),
            ("간판 성향", signature_text(signature_of(args), stages, ctx)),
        ],
    )
    lines += ["## 결론", ""]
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
        verdicts.append(ok)
        if mean is None:
            word = "측정 없음"
        elif undecided:
            word = f"판정 보류 ({straddling})"
        else:
            word = ("통과" if ok else "목표 밖") + (f" ({straddling}, 그 값으로 판정)" if straddling else "")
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
        ["각성", "약점", "가문 팩", "예산 배율", "만점 선수 대비 Elo [95% 구간]", "본 대국 상대"],
        [
            (
                STAGE_KO[t.stage],
                FLAW_KO.get(t.flaw, t.flaw),
                t.profile["talent"]["pack_level"],
                f"{t.effective_permille / 1000:g}배",
                interval(*outcome["gaps"][t.label]),
                ", ".join(rung_label(r) for r in outcome["chosen"][t.label]),
            )
            for t in targets
        ],
    )
    lines += ["", "## 사다리", ""]
    lines += ladder_lines(outcome)
    lines += ["", "## 대국 결과", ""]
    lines += match_lines(outcome, targets)
    errors = outcome["errors"]
    lines += [
        "",
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(outcome["games"])
    measure.write_report(ctx.report_path, lines)
    for row in summary_rows:
        print(f"stage {row[0]}: {row[2]}  target {row[1]}  {row[3]}")
    return 0 if all(verdicts) else 1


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
        targets = [Target(ctx, stage, flaw, pack=pack, mult_permille=current, signature=signature_of(args)) for flaw in flaws]
        outcome = measure_targets(ctx, targets, rungs, args.games, args.probe)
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
            ("칸마다 판 수", f"본 대국 {args.games}판, 탐색 대국 {args.probe}판"),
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
        + [FLAW_KO.get(f, f) for f in flaws],
        [
            [i + 1, f"{h['mult'] / 1000:g}배", interval(h["gap"], h["se"]), "-" if h["gap"] is None else f"{h['gap'] - goal:+.0f}"]
            + [interval(*h["outcome"]["gaps"][t.label]) for t in h["targets"]]
            for i, h in enumerate(history)
        ],
    )
    if history:
        lines += ["", "## 사다리 (마지막 측정 기준)", ""]
        lines += ladder_lines(history[-1]["outcome"])
        lines += ["", "## 대국 결과 (마지막 측정 기준)", ""]
        lines += match_lines(history[-1]["outcome"], history[-1]["targets"])
        lines.append("")
    lines += measure.cost_lines(games)
    measure.write_report(ctx.report_path, lines)
    if best is not None:
        print(f"closest: multiplier {best['mult'] / 1000:g} with gap {interval(best['gap'], best['se'])}")
    return 0


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=400)
    parser.add_argument("--stages", default="1,2,3", help="awakening stages to measure")
    parser.add_argument("--flaws", default=",".join(profiles.REAL_FLAWS), help="flaws to average over")
    parser.add_argument("--probe", type=int, default=40, help="games of a probe match")
    parser.add_argument("--max-games", type=int, default=measure.MAX_MATCH_GAMES, help="upper limit when the matches are extended")
    parser.add_argument(
        "--signature-axis",
        default="aggression",
        help="personality axis raised to +-2.00 by the signature style ('none': neutral personality)",
    )
    parser.add_argument("--signature-sign", type=int, default=1, help="+1 or -1")
    parser.add_argument("--rung-step", type=float, default=2.0, help="budget factor between ladder rungs")
    parser.add_argument("--rung-max", type=float, default=None, help="largest budget multiplier of the ladder")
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
    tool = "talent-calibration" if args.calibrate else "talent"
    if args.db is None:
        # Both modes share one database, so calibration reuses ladder games
        # (runs carry the family in their name, so families do not mix).
        args.db = os.path.join(ROOT, "data", measure.milestone_of(args.family), "talent.sqlite")
    ctx = measure.Context(args, tool)
    if args.games % 2 or args.probe % 2 or args.probe > args.games:
        raise ConfigError("--games and --probe must be even, and --probe must not exceed --games")
    if args.calibrate:
        top_stage = args.calibrate
    else:
        top_stage = max(int(s) for s in args.stages.split(",") if s.strip())
    top = args.rung_max if args.rung_max is not None else DEFAULT_RUNG_MAX.get(top_stage, 32.0)
    rungs = build_rungs(args.rung_step, top)
    if len(rungs) < 2:
        raise ConfigError("the ladder needs at least two rungs; check --rung-step and --rung-max")
    if args.calibrate:
        return run_calibration(ctx, args, rungs)
    return run_ladder(ctx, args, rungs)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
