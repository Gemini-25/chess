"""Korean helpers of the commentary: particles, style and family words
(docs/m5-spectator.md 12.3).

Particles follow the last spoken syllable of a value: a Hangul syllable by
its final consonant, a digit by how it is read (3 -> 삼), a Latin letter by
its English name (N -> 엔). `으로/로` takes 로 after ㄹ as well.
"""

from ..families import FAMILY_KO, PLAN_KO

# (with a final consonant, without one)
PARTICLES = {
    "이": ("이", "가"),
    "은": ("은", "는"),
    "을": ("을", "를"),
    "와": ("과", "와"),
    "으로": ("으로", "로"),
}

# Final consonant index of the last syllable of a digit's reading
# (0: none, 8: ㄹ). 0 영, 1 일, 2 이, 3 삼, 4 사, 5 오, 6 육, 7 칠, 8 팔, 9 구.
_DIGIT_FINAL = {"0": 21, "1": 8, "2": 0, "3": 16, "4": 0, "5": 0, "6": 1, "7": 8, "8": 8, "9": 0}
# Round numbers: 10 십 (ㅂ), 100 백 (ㄱ), 1000 천 (ㄴ), 10000 만 (ㄴ).
_TENS_FINAL = {1: 17, 2: 1, 3: 4, 4: 4}
# Latin letters read by their English names: l, m, n, r end in a consonant.
_LETTER_FINAL = {"l": 8, "m": 16, "n": 4, "r": 8}
RIEUL = 8


def final_consonant(text):
    """Index of the final consonant (jongseong) of the last spoken syllable
    of `text`: 0 when it ends in a vowel, None when nothing can be read."""
    text = str(text)
    i = len(text) - 1
    while i >= 0 and not text[i].isalnum():
        i -= 1
    if i < 0:
        return None
    ch = text[i]
    if "가" <= ch <= "힣":
        return (ord(ch) - 0xAC00) % 28
    if ch.isdigit():
        if ch != "0":
            return _DIGIT_FINAL[ch]
        start = i
        while start > 0 and text[start - 1].isdigit():
            start -= 1
        digits = text[start:i + 1]
        if start > 0 and text[start - 1] == ".":
            return _DIGIT_FINAL["0"]  # a decimal digit is read alone: 영
        zeros = len(digits) - len(digits.rstrip("0"))
        if zeros == len(digits):
            return _DIGIT_FINAL["0"]  # the number zero
        return _TENS_FINAL[min(zeros, 4)]
    if ch.isascii() and ch.isalpha():
        return _LETTER_FINAL.get(ch.lower(), 0)
    return None


def particle(text, kind):
    """`text` followed by the right form of particle `kind` (이, 은, 을,
    와, 으로)."""
    with_final, without = PARTICLES[kind]
    final = final_consonant(text)
    if final is None:
        # Unreadable: the form that is right after a vowel reads best.
        return f"{text}{without}"
    if kind == "으로":
        return f"{text}{'로' if final in (0, RIEUL) else '으로'}"
    return f"{text}{with_final if final else without}"


# -- style and family words ------------------------------------------------------

# (axis, threshold in stored units (x100), tag and word for +, tag and word for -)
STYLE_AXES = (
    ("aggression", ("aggressive", "공격적인"), ("cautious", "수비적인")),
    ("materialism", ("materialist", "기물을 아끼는"), ("gambler", "기물을 던지는")),
    ("structure", ("closed", "닫힌 판을 좋아하는"), ("open", "열린 판을 좋아하는")),
    ("trade", ("trader", "교환을 즐기는"), ("complicator", "복잡한 판을 즐기는")),
    ("contempt", ("contempt", "무승부를 싫어하는"), None),
    ("budget_habit", ("saver", "예산을 아끼는"), ("spender", "예산을 일찍 쓰는")),
)
STYLE_THRESHOLD = 100
BALANCED = "균형 잡힌"

FAMILY_TRAIT = {
    "alphabeta": "정확한 정통파",
    "human": "사람처럼 고르는 인간형",
    "knowledge": "아는 것이 많은 지식형",
    "mcts": "독특한 수의 직관파",
    "planner": "계획을 세우는 계획형",
    "baseline": "기준점",
}


def style_tags(personality):
    """Style tags of a player (axis value at least +-1.0, stored +-100)."""
    out = []
    for axis, plus, minus in STYLE_AXES:
        value = int((personality or {}).get(axis, 0) or 0)
        if value >= STYLE_THRESHOLD:
            out.append(plus[0])
        elif value <= -STYLE_THRESHOLD and minus is not None:
            out.append(minus[0])
    return out


def style_word(personality):
    """One style word: the strongest axis at +-1.0 or beyond, else 균형 잡힌.
    Ties go to the axis listed first."""
    best = None
    for axis, plus, minus in STYLE_AXES:
        value = int((personality or {}).get(axis, 0) or 0)
        if value >= STYLE_THRESHOLD:
            word = plus[1]
        elif value <= -STYLE_THRESHOLD and minus is not None:
            word = minus[1]
        else:
            continue
        if best is None or abs(value) > best[0]:
            best = (abs(value), word)
    return best[1] if best else BALANCED


def family_word(family):
    return FAMILY_KO.get(family, str(family or ""))


def family_trait(family):
    return FAMILY_TRAIT.get(family, family_word(family))


def plan_word(plan):
    return PLAN_KO.get(plan, str(plan or ""))


def target_word(target):
    """`plantarget` in words: sq:g8 -> g8, file:e -> e파일, wing:q -> 퀸사이드."""
    target = str(target or "-")
    if target.startswith("sq:"):
        return target[3:]
    if target.startswith("file:"):
        return f"{target[5:]}파일"
    if target == "wing:q":
        return "퀸사이드"
    if target == "wing:k":
        return "킹사이드"
    return None


# A referee score this large is a forced mate (uci.MATE_CP - n), not pawns.
MATE_THRESHOLD_CP = 30000


def is_mate_cp(cp):
    return cp is not None and abs(int(cp)) >= MATE_THRESHOLD_CP


def pawns_text(cp):
    """Centipawns as pawns with one decimal ("1.5"); None for a mate score
    (a template with that value is then not used)."""
    if is_mate_cp(cp):
        return None
    return f"{abs(int(cp)) / 100:.1f}"


def move_number(ply):
    return f"{(int(ply) + 1) // 2}수째"
