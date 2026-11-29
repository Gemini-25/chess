"""Player profiles: the JSON documents handed to the engine.

A profile uses integers only (interface contract item 2):

    {"name": "...", "family": "alphabeta",
     "abilities":   {calc, vision, focus, mental, opening, endgame,
                     positional, memory, diligence: 1..20, missing = 10},
     "personality": {aggression, materialism, structure, trade, contempt,
                     budget_habit: -200..200 in hundredths, missing = 0},
     "talent":      {"stage": 0..3, "pack_level": 0..3,
                     "flaw": "none"|"glass_mental"|"endgame"|"budget_binge",
                     "style_window_cp": 20..50},
     "referee": true|false,
     "eval_weights": {"<group>": permille, ...}}

The runner never changes what a profile means; it only reads the few values
that budgets depend on (family, calc, talent stage and flaw). A profile that
the engine would have to repair (a value out of range or of the wrong type,
a missing family) is refused by `validate_profile` before a game starts, so
the stored profile always is the profile that was played.

`apply_signature_style` is the one place where the runner writes into a
profile: the signature style of an awakened talent (spec "천재의 탄생 >
강해지는 방식").
"""

import copy
import hashlib
import json
import os

from .config import ConfigError

ABILITIES = (
    "calc",
    "vision",
    "focus",
    "mental",
    "opening",
    "endgame",
    "positional",
    "memory",
    "diligence",
)
# Abilities with a measurable effect in phase 1 (diligence is display only).
MEASURED_ABILITIES = ABILITIES[:-1]
PERSONALITY = ("aggression", "materialism", "structure", "trade", "contempt", "budget_habit")
FLAWS = ("none", "glass_mental", "endgame", "budget_binge")
REAL_FLAWS = FLAWS[1:]
DEFAULT_FAMILY = "alphabeta"
# Evaluation groups of `eval_weights` (engine interface, section 4).
EVAL_GROUPS = (
    "material",
    "piece_square",
    "mobility",
    "king_safety",
    "king_attack",
    "pawn_structure",
    "passed_pawns",
    "rooks",
    "minors",
    "space",
    "threats",
    "tempo",
)
AXIS_LIMIT = 200
STYLE_WINDOWS = (20, 25, 30, 35)
# Key under which `apply_signature_style` keeps the personality the player
# had before the awakening (the engine ignores unknown keys).
BASE_PERSONALITY_KEY = "base_personality"


def canonical_json(obj):
    """Compact JSON with sorted keys: the text that is hashed and sent."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def profile_hash(obj):
    """SHA-256 of the canonical JSON of a profile (or of any player spec)."""
    return hashlib.sha256(canonical_json(obj).encode("ascii")).hexdigest()


def load_profile(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            profile = json.load(handle)
    except OSError as exc:
        raise ConfigError(f"cannot read profile {path}: {exc}") from exc
    except ValueError as exc:
        raise ConfigError(f"invalid profile {path}: {exc}") from exc
    if not isinstance(profile, dict):
        raise ConfigError(f"profile {path} must be a JSON object")
    profile.setdefault("name", os.path.splitext(os.path.basename(path))[0])
    return profile


def save_profile(profile, path):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(profile, handle, indent=2, sort_keys=False, ensure_ascii=False)
        handle.write("\n")


def _int(value, default, low, high):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(low, min(high, value))


def family_of(profile):
    """The family a profile names. A profile without one is refused: the
    engine would play it as `baseline` (engine interface, section 15.1),
    which is never what a budget or an exchange rate was computed for."""
    family = profile.get("family") if isinstance(profile, dict) else None
    if not isinstance(family, str) or not family:
        name = profile.get("name") if isinstance(profile, dict) else None
        raise ConfigError(f"profile {name!r} does not name its family")
    return family


def _check_int(problems, where, value, low, high):
    if isinstance(value, bool) or not isinstance(value, int):
        problems.append(f"{where} is not an integer ({value!r})")
    elif not low <= value <= high:
        problems.append(f"{where} {value} is outside {low}..{high}")


def profile_problems(profile):
    """Everything in `profile` the engine would repair or reject, as a list
    of texts (empty for a clean profile). Mirrors interface contract item 2;
    unknown keys are fine."""
    if not isinstance(profile, dict):
        return ["the profile is not a JSON object"]
    problems = []
    family = profile.get("family")
    if not isinstance(family, str) or not family:
        problems.append("family is missing (it must be a non-empty string)")
    if "name" in profile and not isinstance(profile["name"], str):
        problems.append("name is not a string")
    for block_name, keys, low, high in (
        ("abilities", ABILITIES, 1, 20),
        ("personality", PERSONALITY, -AXIS_LIMIT, AXIS_LIMIT),
        ("eval_weights", EVAL_GROUPS, 0, 4000),
    ):
        if block_name not in profile:
            continue
        block = profile[block_name]
        if not isinstance(block, dict):
            problems.append(f"{block_name} is not an object")
            continue
        for key in keys:
            if key in block:
                _check_int(problems, f"{block_name}.{key}", block[key], low, high)
    if "talent" in profile:
        talent = profile["talent"]
        if not isinstance(talent, dict):
            problems.append("talent is not an object")
        else:
            for key, low, high in (("stage", 0, 3), ("pack_level", 0, 3), ("style_window_cp", 20, 50)):
                if key in talent:
                    _check_int(problems, f"talent.{key}", talent[key], low, high)
            if "flaw" in talent and talent["flaw"] not in FLAWS:
                problems.append(f"talent.flaw {talent['flaw']!r} is unknown")
    if "referee" in profile and not isinstance(profile["referee"], bool):
        problems.append("referee is not true or false")
    return problems


def validate_profile(profile):
    """Raises `ConfigError` unless the engine will take `profile` as it is."""
    problems = profile_problems(profile)
    if problems:
        name = profile.get("name") if isinstance(profile, dict) else None
        raise ConfigError(f"profile {name!r} is not usable: " + "; ".join(problems[:5]))
    return profile


def ability(profile, key):
    """Stored ability level (1..20, missing = 10)."""
    block = profile.get("abilities")
    value = block.get(key) if isinstance(block, dict) else None
    return _int(value, 10, 1, 20)


def personality(profile, key):
    """Stored personality value in hundredths (-200..200, missing = 0)."""
    block = profile.get("personality")
    value = block.get(key) if isinstance(block, dict) else None
    return _int(value, 0, -200, 200)


def talent_stage(profile):
    block = profile.get("talent")
    return _int(block.get("stage"), 0, 0, 3) if isinstance(block, dict) else 0


def pack_level(profile):
    block = profile.get("talent")
    return _int(block.get("pack_level"), 0, 0, 3) if isinstance(block, dict) else 0


def talent_flaw(profile):
    block = profile.get("talent")
    flaw = block.get("flaw") if isinstance(block, dict) else None
    return flaw if flaw in FLAWS else "none"


def is_referee(profile):
    return profile.get("referee") is True


def effective_calc(profile):
    """The calc level budgets use: an awakened player counts as calc 20."""
    return 20 if talent_stage(profile) >= 1 else ability(profile, "calc")


def has_budget_binge(profile):
    return talent_stage(profile) >= 1 and talent_flaw(profile) == "budget_binge"


def effective_budget_habit(profile):
    """Budget habit in hundredths as the engine applies it."""
    if has_budget_binge(profile):
        return -200
    return personality(profile, "budget_habit")


def make_profile(
    name,
    family=DEFAULT_FAMILY,
    level=10,
    abilities=None,
    personality_values=None,
    talent=None,
    referee=False,
):
    """Builds a profile with every ability at `level` plus overrides."""
    profile = {
        "name": name,
        "family": family,
        "abilities": {key: int(level) for key in ABILITIES},
        "personality": {key: 0 for key in PERSONALITY},
    }
    if abilities:
        for key, value in abilities.items():
            if key not in ABILITIES:
                raise ConfigError(f"unknown ability {key!r}")
            profile["abilities"][key] = int(value)
    if personality_values:
        for key, value in personality_values.items():
            if key not in PERSONALITY:
                raise ConfigError(f"unknown personality axis {key!r}")
            profile["personality"][key] = int(value)
    if talent:
        profile["talent"] = dict(talent)
    if referee:
        profile["referee"] = True
    return profile


def with_family(profile, family):
    """A copy of `profile` that plays as another family."""
    result = copy.deepcopy(profile)
    result["family"] = family
    return result


def with_name(profile, name):
    result = copy.deepcopy(profile)
    result["name"] = name
    return result


def talent_block(stage, pack=None, flaw="none", style_window_cp=None):
    """A talent block; by default the pack level equals the stage from
    stage 2 on (the family pack starts at the second awakening)."""
    if flaw not in FLAWS:
        raise ConfigError(f"unknown flaw {flaw!r}")
    stage = int(stage)
    if pack is None:
        pack = stage if stage >= 2 else 0
    if style_window_cp is None:
        style_window_cp = STYLE_WINDOWS[max(0, min(3, stage))]
    return {
        "stage": stage,
        "pack_level": int(pack),
        "flaw": flaw,
        "style_window_cp": int(style_window_cp),
    }


def default_pack_level(stage):
    """Pack level that belongs to an awakening stage: the family pack starts
    at the second awakening and is stronger at the third."""
    stage = int(stage)
    return max(0, min(3, stage)) if stage >= 2 else 0


def referee_pack_level(players):
    """Pack level of the referee for a game between `players` (profiles).

    Spec: "2차 각성 이상인 선수가 낀 판에서는 심판도 알파베타 가문 팩을
    켠다". With a stage >= 2 player the referee therefore always has the
    pack on: at least the level that belongs to that stage, and never less
    than the level the player itself uses. (A talent whose own pack was
    lowered by calibration, even to 0, still meets a referee with the pack.)
    """
    level = 0
    for profile in players:
        if profile is not None and talent_stage(profile) >= 2:
            level = max(level, default_pack_level(talent_stage(profile)), pack_level(profile))
    return level


def referee_profile_for(base_referee, players):
    """The referee profile of one game (see `referee_pack_level`).

    The rule only raises the pack level: a base referee that already carries
    a higher level (a measurement tool's own referee for players that use
    the pack without being awakened) keeps it. The configured referee has no
    pack, so league games are judged exactly as the rule says."""
    level = referee_pack_level(players)
    result = copy.deepcopy(base_referee)
    result["referee"] = True
    if level > pack_level(result):
        talent = dict(result.get("talent") or {})
        talent.setdefault("stage", 0)
        talent.setdefault("flaw", "none")
        talent["pack_level"] = level
        result["talent"] = talent
    return result


def signature_axis(profile):
    """(axis, sign) of the signature style of a profile: the personality
    axis with the largest absolute value. Ties go to the first axis in the
    order of `PERSONALITY`. A profile whose axes are all 0 has no signature
    axis (the spec does not say which way a zero would go): (None, 0)."""
    best, best_value = None, 0
    for key in PERSONALITY:
        value = personality(profile, key)
        if abs(value) > abs(best_value):
            best, best_value = key, value
    if best is None:
        return None, 0
    return best, 1 if best_value > 0 else -1


def apply_signature_style(profile):
    """The profile an awakened talent plays with (spec "간판 성향").

    At awakening stage >= 1 the personality axis with the largest absolute
    value is raised to 2.00 with its sign, and the root style window is the
    one of the stage (25, 30, 35 cp) unless the profile already names one.
    The personality from before is kept under `base_personality`, so that
    `remove_signature_style` can restore it when the player returns to
    normal. A profile at stage 0, or one that was already raised, comes
    back unchanged (a copy).
    """
    result = copy.deepcopy(profile)
    stage = talent_stage(result)
    if stage < 1 or BASE_PERSONALITY_KEY in result:
        return result
    block = result.get("personality")
    block = dict(block) if isinstance(block, dict) else {}
    base = {key: personality(result, key) for key in PERSONALITY}
    axis, sign = signature_axis(result)
    if axis is not None:
        block[axis] = sign * AXIS_LIMIT
    for key in PERSONALITY:
        block.setdefault(key, 0)
    result["personality"] = block
    result[BASE_PERSONALITY_KEY] = base
    talent = dict(result.get("talent") or {})
    talent.setdefault("style_window_cp", STYLE_WINDOWS[stage])
    result["talent"] = talent
    return result


def remove_signature_style(profile):
    """Undoes `apply_signature_style` (the player is ordinary again)."""
    result = copy.deepcopy(profile)
    base = result.pop(BASE_PERSONALITY_KEY, None)
    if isinstance(base, dict):
        result["personality"] = {key: _int(base.get(key), 0, -AXIS_LIMIT, AXIS_LIMIT) for key in PERSONALITY}
    return result


def random_profile(rng, name, family=DEFAULT_FAMILY, talent_permille=400, families=None):
    """A profile drawn from the whole range (stability and repro tests).

    Abilities 1..20, personality -200..200, and with probability
    `talent_permille` an awakening stage 1..3 with a random flaw and pack.
    With `families` (a list of names) the family is drawn from that list
    as well; the draw comes last, so everything else of this profile equals
    the profile drawn with a fixed family from the same generator state.
    The family draw does use one more number, so every later draw from
    `rng` (the second profile, the opening, the tournament and armageddon
    draws of a stability game) differs from a fixed-family run. Without
    `families` no extra number is drawn (the profiles of milestone 2 runs
    stay as they were).
    """
    profile = {
        "name": name,
        "family": family,
        "abilities": {key: rng.randint(1, 20) for key in ABILITIES},
        "personality": {key: rng.randint(-200, 200) for key in PERSONALITY},
    }
    if rng.chance(talent_permille):
        stage = rng.randint(1, 3)
        flaw = rng.choice(FLAWS)
        pack = rng.randint(0, 3) if stage >= 2 else 0
        window = rng.randint(20, 50) if rng.chance(300) else STYLE_WINDOWS[stage]
        profile["talent"] = talent_block(stage, pack, flaw, window)
    if families:
        profile["family"] = rng.choice(list(families))
    return profile


TEST_PLAYER_NAMES = (
    "standard",
    "all5",
    "all15",
    "perfect",
    "attacker",
    "materialist",
    "awakened2",
    "awakened3",
)


def test_profiles(family=DEFAULT_FAMILY):
    """The eight test players of milestone 2 in `family`, plus the referee.

    The referee is always the alpha-beta referee, whatever `family` says
    (spec "심판 엔진": an alpha-beta profile with every ability at 20)."""
    players = {
        "standard": make_profile("standard", family, 10),
        "all5": make_profile("all5", family, 5),
        "all15": make_profile("all15", family, 15),
        "perfect": make_profile("perfect", family, 20),
        "attacker": make_profile("attacker", family, 10, personality_values={"aggression": 200}),
        "materialist": make_profile(
            "materialist", family, 10, personality_values={"materialism": 200}
        ),
        # The two talents carry their signature style: the largest axis of
        # the personality they were born with (aggression +0.80, trade
        # -0.70) is raised to +-2.00.
        "awakened2": apply_signature_style(
            make_profile(
                "awakened2",
                family,
                10,
                personality_values={"aggression": 80, "structure": -30},
                talent=talent_block(2, pack=2, flaw="none"),
            )
        ),
        "awakened3": apply_signature_style(
            make_profile(
                "awakened3",
                family,
                10,
                personality_values={"trade": -70, "contempt": 40},
                talent=talent_block(3, pack=3, flaw="glass_mental"),
            )
        ),
    }
    players["referee"] = make_profile("referee", DEFAULT_FAMILY, 20, referee=True)
    return players


def personality_player(name, family, axis_values, level=10):
    """A player with every ability at `level` and the given personality
    values (hundredths), e.g. {"aggression": 200}."""
    return make_profile(name, family, level, personality_values=dict(axis_values))


def noise_free(profile):
    """A copy with focus and mental at 20: the engine adds no noise then
    (design note docs/m3-families.md 3.3)."""
    result = copy.deepcopy(profile)
    block = dict(result.get("abilities") or {})
    block["focus"] = 20
    block["mental"] = 20
    result["abilities"] = block
    return result
