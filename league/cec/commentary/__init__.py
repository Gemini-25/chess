"""Rule-based Korean commentary (docs/m5-spectator.md 12).

    items = detect.detect(record, ctx)          every event and progress item
    out = generate(record, ctx)                 {"items", "lines", "skipped"}

Lines are made in the order their items become known (at_ply, ply, kind).
The caps, the no-repeat rule and the tags only look at the lines made
before and at the moves up to the item's `at_ply`, so a game cut at ply k
gives exactly the lines of the whole game with at_ply <= k that do not
depend on the result. The template is drawn with
DetRng(derive_seed(game seed, "commentary", ply, kind)): the same game always
gets the same text, live and in the replay.
"""

import hashlib
import os
import re
import tomllib

from ..seeds import DetRng, derive_seed
from . import detect, korean
from .detect import DERIVED_KINDS, EVENT_KINDS, PROGRESS_KINDS, GameContext  # noqa: F401

TEMPLATES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates_ko.toml")
PLACEHOLDER = re.compile(r"\{(\w+)(?::(이|은|을|와|으로))?\}")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
NAMES = (
    "mover", "opponent", "winner", "loser", "white", "black", "leader", "family", "trait", "style", "loss",
    "material", "swing", "lead", "plan", "old_plan", "target", "best", "san", "move_no", "remaining_pct",
    "elo_gap", "stage", "ending", "mate_in",
)
PLAYER_NAMES = ("mover", "opponent", "winner", "loser", "white", "black")
ROLES = PLAYER_NAMES
STYLE_TAGS = (
    "aggressive", "cautious", "materialist", "gambler", "closed", "open", "trader", "complicator", "contempt",
    "saver", "spender",
)
# Minimum template counts per kind (12.3).
MIN_COUNT = {
    "blunder": 10, "plan_change": 10, "sacrifice": 8, "reversal": 8, "brilliancy": 6, "dream": 6,
    "budget_crisis": 6, "upset": 6, "giant_kill": 6, "rival_meet": 6, "succession": 4, "game_start": 4,
    "book_end": 4, "plan_pick": 4, "plan_overruled": 4, "result": 4,
}
# Lines shown in the bigger style.
BIG = frozenset(("sacrifice", "reversal", "brilliancy", "upset", "giant_kill", "succession", "rival_meet"))
LEAD_BIG_CP = 300
ENDGAME_MATERIAL = 26  # pieces other than pawns and kings, both sides, in pawns
PLAN_SPACING = 12
BALANCED_LINES = 1  # lines per game that may call a player "균형 잡힌"

ENDING_KO = {
    "checkmate": "체크메이트",
    "stalemate": "스테일메이트",
    "draw_insufficient": "기물 부족",
    "draw_50move": "50수 규칙",
    "draw_repetition": "세 번 반복",
    "adjudication_resign": "기권 판정",
    "adjudication_draw": "무승부 판정",
    "move_cap": "최대 수 도달",
    "illegal_move": "불법수",
    "budget": "예산 초과",
    "no_response": "응답 없음",
    "crash": "엔진 멈춤",
    "protocol": "통신 오류",
}


class TemplateError(Exception):
    pass


class Template:
    __slots__ = ("kind", "id", "text", "tags", "names", "has_style")

    def __init__(self, kind, raw):
        self.kind = kind
        self.id = str(raw.get("id") or "")
        self.text = str(raw.get("text") or "")
        self.tags = tuple(str(t) for t in raw.get("tags") or ())
        self.names = tuple(m.group(1) for m in PLACEHOLDER.finditer(self.text))
        self.has_style = "style" in self.names

    def render(self, values):
        def one(match):
            value = values[match.group(1)]
            return korean.particle(value, match.group(2)) if match.group(2) else str(value)

        return PLACEHOLDER.sub(one, self.text)


class Templates:
    def __init__(self, by_kind, digest):
        self.by_kind = by_kind
        self.digest = digest

    @classmethod
    def load(cls, path=TEMPLATES_PATH):
        with open(path, "rb") as handle:
            raw = handle.read()
        try:
            data = tomllib.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise TemplateError(f"{path}: {exc}") from exc
        by_kind = {}
        for kind, entries in data.items():
            if not isinstance(entries, list):
                raise TemplateError(f"{path}: [{kind}] must be an array of tables ([[{kind}]])")
            by_kind[kind] = [Template(kind, entry) for entry in entries]
        return cls(by_kind, hashlib.sha256(raw).hexdigest()[:16])

    def problems(self):
        """Everything wrong with the file (the tests require none)."""
        out = []
        ids = set()
        texts = set()
        sentences = {}
        for kind, items in self.by_kind.items():
            if kind not in EVENT_KINDS + PROGRESS_KINDS:
                out.append(f"unknown kind {kind}")
            for t in items:
                if not t.id or t.id in ids:
                    out.append(f"{kind}: missing or repeated id {t.id!r}")
                ids.add(t.id)
                if t.text in texts:
                    out.append(f"{t.id}: the same text appears twice")
                texts.add(t.text)
                # "한 판 안에서 같은 문구가 두 번 나오지 않는다": a sentence in two
                # templates could show twice in one game (two plan changes).
                for sentence in template_sentences(t.text):
                    if sentence in sentences and sentences[sentence] != t.id:
                        out.append(f"{t.id}: the sentence {sentence!r} is also in {sentences[sentence]}")
                    sentences.setdefault(sentence, t.id)
                stripped = PLACEHOLDER.sub("", t.text)
                if "{" in stripped or "}" in stripped:
                    out.append(f"{t.id}: a placeholder is malformed")
                for name in t.names:
                    if name not in NAMES:
                        out.append(f"{t.id}: unknown placeholder {name}")
                if not any(name in PLAYER_NAMES for name in t.names):
                    out.append(f"{t.id}: no player name")
                for tag in t.tags:
                    if not _tag_ok(tag):
                        out.append(f"{t.id}: unknown tag {tag}")
        for kind, need in MIN_COUNT.items():
            items = self.by_kind.get(kind, [])
            if len(items) < need:
                out.append(f"{kind}: {len(items)} templates, at least {need} needed")
            if kind in EVENT_KINDS and sum(1 for t in items if t.has_style) < 3:
                out.append(f"{kind}: fewer than three templates with {{style}}")
        return out


def template_sentences(text):
    """The sentences of a text (split after . ! ?), stripped."""
    return [part.strip() for part in SENTENCE_END.split(text.strip()) if part.strip()]


def _tag_ok(tag):
    if tag in ("phase.endgame", "lead.big", "result.win", "result.draw", "mate"):
        return True
    parts = tag.split(".")
    if parts[0] not in ROLES:
        return False
    if len(parts) == 2:
        return parts[1] in STYLE_TAGS or parts[1] == "awakened"
    return len(parts) == 3 and parts[1] == "family"


_cache = {}


def default_templates():
    if "default" not in _cache:
        _cache["default"] = Templates.load()
    return _cache["default"]


# -- values of a line --------------------------------------------------------------


def _fen_at(record, ctx, ply):
    moves = record.get("moves") or []
    if ply <= 0 or not moves:
        return ctx.opening_fen
    return moves[min(ply, len(moves)) - 1].get("fen") or ctx.opening_fen


def _ref_at(record, ply):
    moves = record.get("moves") or []
    if ply <= 0 or not moves:
        return record.get("start_ref_cp")
    return moves[min(ply, len(moves)) - 1].get("ref_cp")


def _endgame(fen):
    values = {"n": 3, "b": 3, "r": 5, "q": 9}
    placement = (fen or "").split(" ")[0]
    return sum(values.get(ch.lower(), 0) for ch in placement) <= ENDGAME_MATERIAL


def _player_tags(role, player):
    out = [f"{role}.{tag}" for tag in korean.style_tags(player.get("personality"))]
    out.append(f"{role}.family.{player.get('family')}")
    if int(player.get("stage") or 0) >= 1:
        out.append(f"{role}.awakened")
    return out


def line_values(item, record, ctx):
    """(values, tags) of an item: everything a template may use, computed
    from the moves up to the item's at_ply (and the result when after_end)."""
    from ..notation import short_move, parse_fen

    kind, ply, side, data = item["kind"], item["ply"], item["side"], item["data"] or {}
    moves = record.get("moves") or []
    values = {name: None for name in NAMES}
    roles = {"white": ctx.white, "black": ctx.black}
    subject = None
    result = record.get("result") if item["after_end"] else None
    if side in ("w", "b"):
        roles["mover"] = ctx.player(side)
        roles["opponent"] = ctx.player("b" if side == "w" else "w")
        subject = roles["mover"]
    if result in ("1-0", "0-1"):
        winner_side = "w" if result == "1-0" else "b"
        roles["winner"] = ctx.player(winner_side)
        roles["loser"] = ctx.player("b" if winner_side == "w" else "w")
        subject = roles["winner"]
    if subject is None:
        subject = ctx.white
    for role, player in roles.items():
        values[role] = player.get("name") or player.get("key")
    family = korean.family_word(subject.get("family"))
    # A display name that already says the family ("정통파 고수") would read
    # "정통파 정통파 고수": such templates are not used for that player.
    named = family and family in str(subject.get("name") or "")
    values["family"] = None if named else family
    values["trait"] = None if named else korean.family_trait(subject.get("family"))
    values["style"] = korean.style_word(subject.get("personality"))
    values["stage"] = int(subject.get("stage") or 0) or None
    tags = []
    for role, player in roles.items():
        tags += _player_tags(role, player)
    at = item["at_ply"]
    ref = _ref_at(record, at)
    if ref is not None and abs(ref) >= LEAD_BIG_CP:
        tags.append("lead.big")
    if ref is not None and abs(ref) >= 50:
        values["leader"] = (ctx.white if ref > 0 else ctx.black).get("name")
    if ref is not None and side in ("w", "b"):
        own = ref if side == "w" else -ref
        if own > 0:
            values["lead"] = korean.pawns_text(own)  # None when it is a mate
    if _endgame(_fen_at(record, ctx, at)):
        tags.append("phase.endgame")
    if 1 <= ply <= len(moves):
        move = moves[ply - 1]
        values["san"] = move.get("san") or move.get("move")
        values["move_no"] = korean.move_number(ply)
        if ply >= 2:
            best = moves[ply - 2].get("ref_best")
            if best:
                board, _ = parse_fen(_fen_at(record, ctx, ply - 1))
                values["best"] = short_move(board, best)
    if kind == "blunder" and data.get("loss_cp") is not None:
        # A blunder into a forced mate: no "324.5폰"; the mate templates.
        after = data.get("after_cp")
        if korean.is_mate_cp(after) or korean.is_mate_cp(data["loss_cp"]):
            tags.append("mate")
            mate = moves[ply - 1].get("ref_mate") if 1 <= ply <= len(moves) else None
            if mate:
                values["mate_in"] = str(abs(int(mate)))
        else:
            values["loss"] = korean.pawns_text(data["loss_cp"])
    if kind == "sacrifice" and data.get("material_drop") is not None:
        values["material"] = str(int(data["material_drop"]))
    if kind == "reversal" and data.get("swing_cp") is not None:
        mate = any(korean.is_mate_cp(data.get(k)) for k in ("lost_lead_cp", "new_lead_cp", "swing_cp"))
        values["swing"] = None if mate else korean.pawns_text(data["swing_cp"])
    if kind in ("plan_change", "plan_pick", "plan_overruled"):
        values["plan"] = korean.plan_word(data.get("plan")) if data.get("plan") not in (None, "none") else None
        values["old_plan"] = korean.plan_word(data["old_plan"]) if data.get("old_plan") else None
        values["target"] = korean.target_word(data.get("target"))
    if kind == "budget_crisis" and data.get("pct") is not None:
        values["remaining_pct"] = f"{int(data['pct'])}%"
    if kind == "upset" and data.get("gap") is not None:
        values["elo_gap"] = str(int(data["gap"]))
    if kind == "giant_kill":
        values["stage"] = int(data.get("loser_stage") or 0) or None
    if kind == "result":
        values["ending"] = ENDING_KO.get(record.get("termination"), None)
        tags.append("result.win" if result in ("1-0", "0-1") else "result.draw")
        if result not in ("1-0", "0-1"):
            values["winner"] = values["loser"] = None
    for key, value in list(values.items()):
        if value is not None and not isinstance(value, str):
            values[key] = str(value)
    return values, set(tags)


# -- the caps (12.1) -------------------------------------------------------------------


class _Caps:
    def __init__(self):
        self.count = {}
        self.blunders = {"w": 0, "b": 0}
        self.plan_ply = {}

    def allows(self, item):
        kind, side = item["kind"], item["side"]
        if kind == "blunder":
            return self.blunders.get(side, 0) < 3
        if kind in ("brilliancy", "dream"):
            return self.count.get(kind, 0) < 2
        if kind == "plan_overruled":
            return self.count.get(kind, 0) < 3
        if kind == "plan_change":
            last = self.plan_ply.get(side)
            return self.count.get(kind, 0) < 6 and (last is None or item["ply"] - last >= PLAN_SPACING)
        return True

    def used(self, item):
        kind, side = item["kind"], item["side"]
        self.count[kind] = self.count.get(kind, 0) + 1
        if kind == "blunder":
            self.blunders[side] = self.blunders.get(side, 0) + 1
        if kind in ("plan_change", "plan_pick"):
            self.plan_ply[side] = item["ply"]


def choose(templates, item, values, tags, used, seed):
    """The template for an item, or None when every usable one was used."""
    usable = []
    for t in templates.by_kind.get(item["kind"], []):
        if t.id in used:
            continue
        if any(values.get(name) is None for name in t.names):
            continue
        if not all(tag in tags for tag in t.tags):
            continue
        usable.append(t)
    if not usable:
        return None
    # {style} templates go first, except for a balanced player: "균형 잡힌"
    # at the head of every line of a game reads badly.
    styled = values.get("style") not in (None, korean.BALANCED)

    def rank(t):
        return (len(t.tags), t.has_style and styled)

    best = max(rank(t) for t in usable)
    group = sorted((t for t in usable if rank(t) == best), key=lambda t: t.id)
    rng = DetRng(derive_seed(seed, "commentary", item["ply"], item["kind"]))
    return rng.choice(group)


def generate(record, ctx, templates=None, finished=True):
    """{"items": every item, "lines": commentary lines, "skipped": items
    that got no line because the templates ran out}."""
    templates = templates or default_templates()
    items = detect.detect(record, ctx, finished=finished)
    caps = _Caps()
    used = set()
    lines = []
    skipped = 0
    balanced = 0
    for item in items:
        if not caps.allows(item):
            continue
        values, tags = line_values(item, record, ctx)
        if values.get("style") == korean.BALANCED and balanced >= BALANCED_LINES:
            # "균형 잡힌 …" once per game: it says nothing the second time.
            values["style"] = None
        template = choose(templates, item, values, tags, used, ctx.seed)
        if template is None:
            skipped += 1
            continue
        if template.has_style and values.get("style") == korean.BALANCED:
            balanced += 1
        used.add(template.id)
        caps.used(item)
        lines.append(
            {
                "seq": len(lines),
                "ply": item["ply"],
                "at_ply": item["at_ply"],
                "after_end": item["after_end"],
                "kind": item["kind"],
                "side": item["side"],
                "template": template.id,
                "text": template.render(values),
                "level": "big" if item["kind"] in BIG else "normal",
                "data": {"values": {n: values[n] for n in template.names}, "templates": templates.digest},
            }
        )
    return {"items": items, "lines": lines, "skipped": skipped}
