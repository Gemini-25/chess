#!/usr/bin/env python3
"""Commentary events of a broadcast database, counted per kind
(spec "해설 (5)", docs/m5-spectator.md 12.2 and 16.1).

The eleven event kinds of part 1 are counted as the design says: the
confirmed runner events in `events` (blunder, sacrifice, reversal) plus the
eight derived kinds in `derived_events`. Progress lines (game_start,
book_end, plan_pick, plan_overruled, result) are not events and are not
counted.

Checks (exit code 1 when one fails):

    repeat_template   no game uses the same template twice
    repeat_text       no game shows the same line twice
    repeat_sentence   no game shows the same sentence twice, inside one
                      line or across lines (split after . ! ?; spec: "한 판
                      안에서 같은 문구가 두 번 나오지 않는다")
    no_commentary     every stored game has its commentary lines
    skipped           no line was dropped because the templates ran out
    regenerated       the stored events and lines are what the commentary
                      code makes again from the stored game (same game,
                      same text). Lines made with another template file
                      (the stored digest differs) cannot be compared and
                      fail the check: --remake makes them again in a copy.
                      With --no-regenerate the last two are not checked
    expected_kinds    the kinds this league should all but surely produce
                      (--expect; by default the design's eight for the
                      default exhibition league and none for --quick or
                      div1 leagues; the luck kinds brilliancy, upset and
                      giant_kill are only counted)

Read-only: the database is opened with mode=ro, so the tool can run while
the spectator plays. It counts computed games, broadcast or not, so it
refuses a league whose broadcast is not finished unless --spoilers is given
(like scripts/cec_viewer.py, docs/m5-spectator.md 7.9). Terminal text is
English; the report (--report) is Korean.

--remake OUT copies the database to OUT (a new file) and makes the derived
events and lines of every game there again with the current template file,
the way the broadcast room does (its context and its save_commentary), then
checks OUT. The engine is not run: the games are the stored ones. The
room keeps the lines of games already broadcast, so a template change
reaches a finished league only this way.

    python3 tools/m5_events.py --db data/watch/exhibition.sqlite
    python3 tools/m5_events.py --db FILE --report reports/m5-events.md --json out.json
    python3 tools/m5_events.py --db FILE --remake COPY --report out.md
"""

import argparse
import contextlib
import json
import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEAGUE = os.path.join(ROOT, "league")
if LEAGUE not in sys.path:
    sys.path.insert(0, LEAGUE)

from cec.commentary.detect import DERIVED_KINDS, EVENT_KINDS, RUNNER_KINDS  # noqa: E402

KIND_KO = {
    "blunder": "블런더",
    "sacrifice": "희생",
    "reversal": "역전",
    "brilliancy": "묘수",
    "dream": "동상이몽",
    "budget_crisis": "예산 위기",
    "plan_change": "계획 변경",
    "upset": "이변",
    "giant_kill": "거인 사냥",
    "rival_meet": "맞수 대결",
    "succession": "세대교체",
}
# The kinds the default exhibition league should all but surely produce
# (docs/m5-spectator.md 16.1); the others depend on luck.
EXPECTED = ("blunder", "sacrifice", "reversal", "dream", "budget_crisis", "plan_change", "rival_meet",
            "succession")
LUCK = ("brilliancy", "upset", "giant_kill")
CHECKS = ("repeat_template", "repeat_text", "repeat_sentence", "no_commentary", "skipped", "regenerated",
          "expected_kinds")
CHECK_KO = {
    "repeat_template": "한 판 안에서 같은 템플릿 두 번",
    "repeat_text": "한 판 안에서 같은 줄 두 번",
    "repeat_sentence": "한 판 안에서 같은 문장 두 번",
    "no_commentary": "해설 줄이 없는 판",
    "skipped": "템플릿이 모자라 못 낸 줄(skipped)",
    "regenerated": "저장된 이벤트·해설 = 다시 만든 것",
    "expected_kinds": "이 리그에서 꼭 나와야 하는 종류",
}
SOURCE_PREFIX = "exhibition:"
DIVISION = re.compile(r"/d(\d+)/")
ROUND = re.compile(r"/r(\d+)/")
SLOT = re.compile(r"/r(\d+)/d(\d+)/b(\d+)/g(\d+)$")


def connect(path):
    if not os.path.isfile(path):
        raise SystemExit(f"error: database {path} does not exist")
    import pathlib

    uri = pathlib.Path(path).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=30.0)
    db.row_factory = sqlite3.Row
    return db


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def find_league(db, name=None):
    """The league row (ex_leagues joined with runs): `name`, else the league
    bc_meta points at, else the newest one."""
    if not _has_table(db, "ex_leagues"):
        raise SystemExit("error: not a broadcast database (no ex_leagues table)")
    if name is None:
        row = db.execute("SELECT value FROM bc_meta WHERE key = 'active_source'").fetchone() if _has_table(
            db, "bc_meta") else None
        if row is not None and str(row[0]).startswith(SOURCE_PREFIX):
            name = str(row[0])[len(SOURCE_PREFIX):]
    query = ("SELECT l.id AS league_id, l.name AS name, l.run_id AS run_id, l.seed AS seed, "
             "l.definition AS definition, l.engine_binary AS engine_binary, r.name AS run_name, "
             "r.base_budget AS run_budget, r.config_json AS config_json FROM ex_leagues l JOIN runs r ON r.id = l.run_id")
    if name is not None:
        row = db.execute(query + " WHERE l.name = ?", (name,)).fetchone()
        if row is None:
            raise SystemExit(f"error: no exhibition league {name!r} in the database")
    else:
        row = db.execute(query + " ORDER BY l.id DESC LIMIT 1").fetchone()
        if row is None:
            raise SystemExit("error: the database has no exhibition league")
    out = dict(row)
    out["definition"] = json.loads(out["definition"])
    budget = out["definition"].get("base_budget")
    if not budget:
        budget = (json.loads(out["config_json"] or "{}").get("budget") or {}).get("base_budget")
    out["base_budget"] = budget or out.get("run_budget")
    out["players"] = db.execute("SELECT COUNT(*) FROM ex_players WHERE league_id = ?", (out["league_id"],)).fetchone()[0]
    out["divisions"] = len(out["definition"].get("divisions") or [])
    out["matches"] = db.execute("SELECT COUNT(*) FROM ex_matches WHERE league_id = ?", (out["league_id"],)).fetchone()[0]
    out["rounds"] = db.execute("SELECT MAX(round) FROM ex_matches WHERE league_id = ?",
                               (out["league_id"],)).fetchone()[0] or 0
    out["planned_games"] = 2 * out["matches"]
    # The game numbers (the rating order of the source): rounds, then
    # division and board, then game 1 and 2.
    out["planned"] = sorted(
        (r["round"], r["division"], r["board"], game_no)
        for r in db.execute("SELECT round, division, board FROM ex_matches WHERE league_id = ?", (out["league_id"],))
        for game_no in (1, 2)
    )
    state = db.execute("SELECT phase FROM bc_state WHERE source = ?", (SOURCE_PREFIX + out["name"],)).fetchone() \
        if _has_table(db, "bc_state") else None
    out["phase"] = state[0] if state is not None else None
    return out


def _division(job_id):
    match = DIVISION.search(job_id or "")
    return int(match.group(1)) if match else 0


def _round(job_id):
    match = ROUND.search(job_id or "")
    return int(match.group(1)) if match else 0


def _slot_key(job_id):
    match = SLOT.search(job_id or "")
    return tuple(int(x) for x in match.groups()) if match else None


def games_of(db, run_id, planned=()):
    """Stored games of the run. `pending` marks a game whose commentary the
    room cannot make yet: a game numbered before it is not computed (the
    live Elo before the game and the first-win history need them, 12.2)."""
    rows = db.execute(
        "SELECT id, job_id, white_name, black_name, result, termination, plies FROM games WHERE run_id = ? "
        "ORDER BY id", (run_id,)
    )
    games = [dict(r, division=_division(r["job_id"]), round=_round(r["job_id"])) for r in rows]
    stored = {_slot_key(g["job_id"]) for g in games}
    frontier = next((key for key in planned if key not in stored), None)
    for game in games:
        key = _slot_key(game["job_id"])
        game["pending"] = frontier is not None and key is not None and key > frontier
    return games


def count_events(db, games):
    """{kind: {"count", "games", "by_division": {d: n}, "lines"}} over the
    eleven kinds, plus the unconfirmed runner candidates (information)."""
    ids = {g["id"]: g for g in games}
    kinds = {k: {"count": 0, "games": set(), "by_division": {}, "lines": 0} for k in EVENT_KINDS}
    candidates = {k: 0 for k in ("blunder", "sacrifice")}

    def add(kind, game_id):
        entry = kinds[kind]
        entry["count"] += 1
        entry["games"].add(game_id)
        division = ids[game_id]["division"]
        entry["by_division"][division] = entry["by_division"].get(division, 0) + 1

    placeholders = ",".join("?" * len(RUNNER_KINDS))
    for row in db.execute(f"SELECT game_id, kind, confirmed FROM events WHERE kind IN ({placeholders})", RUNNER_KINDS):
        if row["game_id"] not in ids:
            continue
        if row["confirmed"]:
            add(row["kind"], row["game_id"])
        elif row["kind"] in candidates:
            candidates[row["kind"]] += 1
    if _has_table(db, "derived_events"):
        for row in db.execute("SELECT game_id, kind FROM derived_events"):
            if row["game_id"] in ids and row["kind"] in kinds:
                add(row["kind"], row["game_id"])
    if _has_table(db, "commentary"):
        for row in db.execute("SELECT game_id, kind FROM commentary"):
            if row["game_id"] in ids and row["kind"] in kinds:
                kinds[row["kind"]]["lines"] += 1
    for entry in kinds.values():
        entry["games"] = len(entry["games"])
    return kinds, candidates


def sentences_of(text):
    """The sentences of a shown line (split after . ! ?)."""
    from cec.commentary import template_sentences

    return template_sentences(text or "")


def check_repeats(db, games):
    """(template repeats, line repeats, sentence repeats, games without
    lines, games still waiting for earlier games, line count): the repeats
    are lists of {"job_id", "value", "times"}, the games lists of job ids."""
    ids = {g["id"]: g for g in games}
    per_game = {}
    if _has_table(db, "commentary"):
        for row in db.execute("SELECT game_id, template, text FROM commentary ORDER BY game_id, seq"):
            if row["game_id"] in ids:
                per_game.setdefault(row["game_id"], []).append((row["template"], row["text"]))
    templates, texts, sentences = [], [], []
    for game_id, lines in per_game.items():
        job_id = ids[game_id]["job_id"]
        for values, bucket in (([t for t, _ in lines], templates), ([x for _, x in lines], texts),
                               ([s for _, x in lines for s in sentences_of(x)], sentences)):
            seen = {}
            for value in values:
                seen[value] = seen.get(value, 0) + 1
            bucket.extend({"job_id": job_id, "value": value, "times": n} for value, n in seen.items() if n > 1)
    missing = [g["job_id"] for g in games if g["id"] not in per_game and not g.get("pending")]
    pending = [g["job_id"] for g in games if g["id"] not in per_game and g.get("pending")]
    return templates, texts, sentences, missing, pending, sum(len(v) for v in per_game.values())


# -- regenerating the commentary (the room's path, offline) ---------------------------


def _room_games(store, league, games, config_path=None):
    """(job_id, game, record, ctx) of every stored game the room has made
    (or would make) the commentary of, in game-number order, with the
    context the broadcast room gives it (docs/m5-spectator.md 12.2: the
    live Elo before the game and the first-win history from the games
    numbered before it). A game of another league yields ctx None; a game
    still waiting for earlier games (`pending`) is left out."""
    from cec import commentary, exhibition
    from cec.broadcast import visibility as gate
    from cec.config import Config
    from cec.source import GameResult

    data = exhibition.load_league(store, league["name"])
    config = Config.load(config_path)
    league_cfg, _changed = exhibition.league_config(config, data["config_json"], data["definition"].get("base_budget"))
    source = exhibition.ExhibitionSource(data, league_cfg)
    info = source.describe()
    players = {p.key: gate.public_player(p) for p in source.players(info.season)}
    slots = {}
    for index in range(1, source.round_count + 1):
        for slot in source.round(index).games():
            slots[slot.job_id] = (index, slot)
    stored = {g["job_id"]: g for g in games}
    results = []
    for job_id, game in stored.items():
        if job_id not in slots:
            continue
        index, slot = slots[job_id]
        results.append(GameResult(
            job_id=job_id, number=slot.number, round=index, match=job_id.rsplit("/", 1)[0],
            white=slot.white, black=slot.black, result=game["result"], termination=game["termination"],
            plies=game["plies"],
        ))
    for job_id, game in sorted(stored.items(), key=lambda kv: slots[kv[0]][1].number if kv[0] in slots else 0):
        if job_id not in slots:
            yield job_id, game, None, None
            continue
        if game.get("pending"):
            continue
        _index, slot = slots[job_id]
        number = slot.number
        earlier = [r for r in results if r.number < number]
        book = source.ratings(earlier)
        ctx = commentary.GameContext(
            white=players.get(slot.white) or {"key": slot.white, "name": slot.white},
            black=players.get(slot.black) or {"key": slot.black, "name": slot.black},
            elo=(book.rating(slot.white), book.rating(slot.black)),
            budgets=source.job_budgets(slot.job),
            seed=int(slot.job.get("seed") or 0),
            opening_fen=(slot.job.get("opening") or {}).get("fen"),
            first_win=lambda winner, loser, n=number: source.first_win(winner, loser, n, results),
        )
        yield job_id, game, store.load_game(game["id"]), ctx


def regenerate(db_path, league, games, config_path=None):
    """Makes the derived events and lines of every stored game again the way
    the broadcast room does and compares them with the stored ones. The
    lines of a game stored with another template file (its digest differs
    from the current file's) are not compared: the game is counted in
    `stale`.

    Returns {"checked", "skipped", "skipped_games", "mismatches": [...],
    "digest", "stored_digests", "pending", "uncommented", "stale",
    "stale_games"}."""
    from cec import commentary
    from cec.broadcast import state as statemod
    from cec.store import Store

    templates = commentary.default_templates()
    out = {"checked": 0, "skipped": 0, "skipped_games": [], "mismatches": [], "digest": templates.digest,
           "stored_digests": set(), "pending": sum(1 for g in games if g.get("pending")), "uncommented": 0,
           "stale": 0, "stale_games": []}
    with contextlib.closing(Store(db_path, readonly=True)) as store:
        for job_id, game, record, ctx in _room_games(store, league, games, config_path):
            if ctx is None:
                out["mismatches"].append({"job_id": job_id, "what": "not a game of the league"})
                continue
            attached = statemod.attach_commentary(store, game["id"], {"events": record.get("events") or []})
            if "cm_lines" not in attached:
                # No lines and no derived events: the no_commentary check
                # reports the game; there is nothing to compare.
                out["uncommented"] += 1
                continue
            made = commentary.generate(record, ctx, templates)
            out["checked"] += 1
            if made["skipped"]:
                out["skipped"] += made["skipped"]
                out["skipped_games"].append(job_id)
            stored_lines = attached.get("cm_lines") or []
            digests = {(line.get("data") or {}).get("templates") for line in stored_lines}
            out["stored_digests"] |= digests
            stored_derived = [
                {"kind": r["kind"], "ply": r["ply"], "at_ply": r["at_ply"], "after_end": bool(r["after_end"]),
                 "side": r["side"], "data": json.loads(r["data_json"] or "{}")}
                for r in store.db.execute("SELECT * FROM derived_events WHERE game_id = ? ORDER BY seq",
                                          (game["id"],))
            ]
            derived = [
                {"kind": i["kind"], "ply": i["ply"], "at_ply": i["at_ply"], "after_end": i["after_end"],
                 "side": i["side"], "data": json.loads(json.dumps(i["data"] or {}))}
                for i in commentary.detect.derived_events(made["items"])
            ]
            if derived != stored_derived:
                out["mismatches"].append({"job_id": job_id, "what": "derived events",
                                          "stored": len(stored_derived), "made": len(derived)})
            if stored_lines and digests != {templates.digest}:
                out["stale"] += 1
                out["stale_games"].append(job_id)
                continue
            keys = ("seq", "ply", "at_ply", "after_end", "kind", "side", "template", "text")
            mine = [{k: line[k] for k in keys} | {"data": json.loads(json.dumps(line["data"]))}
                    for line in made["lines"]]
            theirs = [{k: line[k] for k in keys} | {"data": line["data"]} for line in stored_lines]
            if mine != theirs:
                first = next((i for i, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs)))
                out["mismatches"].append({"job_id": job_id, "what": "lines", "stored": len(theirs), "made": len(mine),
                                          "first_difference": first})
    out["stored_digests"] = sorted(d for d in out["stored_digests"] if d)
    return out


def remake(db_path, out_path, league_name=None, config_path=None, log=print):
    """Copies the database to `out_path` (which must not exist) and makes the
    derived events and lines of every game there again with the current
    template file, through the room's own context and save_commentary.
    Returns the number of games remade."""
    from cec import commentary
    from cec.broadcast import state as statemod
    from cec.store import Store

    if os.path.exists(out_path):
        raise SystemExit(f"error: {out_path} exists; --remake writes a new file")
    with contextlib.closing(connect(db_path)) as source:
        league = find_league(source, league_name)
        games = games_of(source, league["run_id"], league["planned"])
        target = sqlite3.connect(out_path)
        try:
            source.backup(target)
        finally:
            target.close()
    templates = commentary.default_templates()
    count = 0
    with contextlib.closing(Store(out_path)) as store:
        for job_id, _game, record, ctx in _room_games(store, league, games, config_path):
            if ctx is None:
                continue
            made = commentary.generate(record, ctx, templates)
            statemod.save_commentary(store, league["run_id"], job_id, commentary.detect.derived_events(made["items"]),
                                     made["lines"])
            count += 1
    log(f"remade the commentary of {count} games in {out_path} with templates {templates.digest}")
    return count


# -- the summary ---------------------------------------------------------------------------


def default_expect(league):
    """The kinds the league should all but surely produce: the design's
    eight for the default exhibition league (the full variant), none for
    the --quick and div1 leagues (no planners, awakened pairs or first
    wins to count on)."""
    return EXPECTED if (league.get("definition") or {}).get("variant", "full") == "full" else ()


def summarize(db_path, league_name=None, do_regenerate=True, expect=None, config_path=None):
    """`expect` None: default_expect(league)."""
    with contextlib.closing(connect(db_path)) as db:
        league = find_league(db, league_name)
        games = games_of(db, league["run_id"], league["planned"])
        kinds, candidates = count_events(db, games)
        rep_templates, rep_texts, rep_sentences, missing, pending, line_count = check_repeats(db, games)
    if expect is None:
        expect = default_expect(league)
    regen = regenerate(db_path, league, games, config_path) if do_regenerate and games else None
    total = len(games)
    zero = [k for k in EVENT_KINDS if kinds[k]["count"] == 0]
    checks = {
        "repeat_template": {"ok": not rep_templates, "count": len(rep_templates), "items": rep_templates[:20]},
        "repeat_text": {"ok": not rep_texts, "count": len(rep_texts), "items": rep_texts[:20]},
        "repeat_sentence": {"ok": not rep_sentences, "count": len(rep_sentences), "items": rep_sentences[:20]},
        "no_commentary": {"ok": not missing, "count": len(missing), "items": missing[:20]},
    }
    if regen is not None:
        checks["skipped"] = {"ok": regen["skipped"] == 0, "count": regen["skipped"],
                             "items": regen["skipped_games"][:20]}
        checks["regenerated"] = {"ok": not regen["mismatches"] and not regen["stale"],
                                 "count": len(regen["mismatches"]) + regen["stale"],
                                 "items": regen["mismatches"][:20], "checked": regen["checked"],
                                 "stale": regen["stale"], "stale_games": regen["stale_games"][:20]}
    missing_expected = [k for k in expect if kinds.get(k, {}).get("count", 0) == 0]
    checks["expected_kinds"] = {"ok": not missing_expected, "count": len(missing_expected),
                                "items": missing_expected, "expected": list(expect)}
    failures = [name for name, check in checks.items() if not check["ok"]]
    divisions = sorted({g["division"] for g in games})
    games_by_division = {d: sum(1 for g in games if g["division"] == d) for d in divisions}
    return {
        "db": os.path.abspath(db_path),
        "league": {k: league[k] for k in ("name", "run_name", "run_id", "engine_binary", "base_budget", "players",
                                          "divisions", "rounds", "planned_games", "phase", "seed")},
        "games": total,
        "games_by_division": games_by_division,
        "lines": line_count,
        "pending": pending,
        "kinds": {k: dict(v, rate=(v["count"] / total if total else None),
                          share=(v["games"] / total if total else None)) for k, v in kinds.items()},
        "candidates": candidates,
        "zero": zero,
        "checks": checks,
        "failures": failures,
        "regenerate": "done" if regen is not None else ("no games" if not games else "not asked"),
        "templates": None if regen is None else {"current": regen["digest"], "stored": regen["stored_digests"]},
    }


def _num(value):
    return f"{value:,}"


def _rate(value, digits=3):
    return "-" if value is None else f"{value:.{digits}f}"


def _pct(value):
    return "-" if value is None else f"{value * 100:.1f}%"


def report_lines(summary):
    league = summary["league"]
    total = summary["games"]
    divisions = sorted(summary["games_by_division"])
    lines = [
        "# 해설 이벤트 집계",
        "",
        f"- 데이터베이스: `{summary['db']}`",
        f"- 리그: `{league['name']}` (실행 이름 `{league['run_name']}`), 선수 {league['players']}명, "
        f"{league['divisions']}개 부, {league['rounds']}라운드, B {_num(int(league['base_budget'] or 0))}",
        f"- 엔진 빌드(바이너리 SHA-256): `{league['engine_binary'][:12]}…`",
        f"- 판: 저장된 판 {_num(total)} / 리그 전체 {_num(league['planned_games'])}"
        + ("" if league["phase"] is None else f" (방송 단계: {league['phase']})"),
        f"- 해설 줄: {_num(summary['lines'])}줄",
    ]
    if summary.get("remade_from"):
        lines.append(f"- 이 파일은 `{summary['remade_from']}`의 판으로 해설을 지금 템플릿 파일로 다시 만든 사본입니다(`--remake`)")
    if summary["pending"]:
        lines.append(f"- 앞 번호 판이 아직 계산되지 않아 해설을 아직 만들 수 없는 판: {_num(len(summary['pending']))}판 "
                     "(리그가 끝나지 않음; 검사에서 뺌)")
    if summary["templates"]:
        stored = ", ".join(f"`{d}`" for d in summary["templates"]["stored"]) or "없음"
        lines.append(f"- 템플릿 파일 요약값: 지금 `{summary['templates']['current']}`, 저장된 줄 {stored}")
    lines += [
        "",
        "## 세는 법",
        "",
        "- 이벤트 열한 종류를 설계 12.2절대로 셉니다. 블런더·희생·역전은 `events`에서 확정된 것(`confirmed = 1`)만, "
        "나머지 여덟 종류(묘수, 동상이몽, 예산 위기, 계획 변경, 이변, 거인 사냥, 맞수 대결, 세대교체)는 `derived_events`에서 셉니다.",
        "- 진행 줄(판 시작, 오프닝 지식 끝, 계획 선택, 계획 접음, 결과)은 이벤트가 아니므로 세지 않습니다.",
        "- 판당은 이벤트 수 ÷ 판 수, 나온 판 비율은 그 종류가 한 번 이상 나온 판 ÷ 판 수입니다. "
        "해설 줄은 상한(12.1절)을 거쳐 실제로 글이 된 줄 수입니다.",
        "",
        "## 종류별 횟수",
        "",
    ]
    head = "| 종류 | 이벤트 | 판당 | 나온 판 | 나온 판 비율 | " + " | ".join(f"{d}부" for d in divisions) + " | 해설 줄 |"
    lines += [head, "|" + "---|" * (6 + len(divisions))]
    for kind in EVENT_KINDS:
        entry = summary["kinds"][kind]
        per_div = " | ".join(_num(entry["by_division"].get(d, 0)) for d in divisions)
        lines.append(
            f"| {KIND_KO[kind]} (`{kind}`) | {_num(entry['count'])} | {_rate(entry['rate'])} | {_num(entry['games'])} "
            f"| {_pct(entry['share'])} | {per_div} | {_num(entry['lines'])} |"
        )
    division_games = ", ".join(f"{d}부 {_num(n)}판" for d, n in summary["games_by_division"].items())
    lines += [
        "",
        f"- 부별 판 수: {division_games}",
        f"- 확정되지 않은 후보(참고): 블런더 {_num(summary['candidates']['blunder'])}건, "
        f"희생 {_num(summary['candidates']['sacrifice'])}건",
        "- 0인 종류: " + (", ".join(f"{KIND_KO[k]}" + (" (운에 달림)" if k in LUCK else "") for k in summary["zero"])
                         or "없음"),
        "",
        "## 규칙 검사",
        "",
        "| 검사 | 결과 | 건수 | 내용 |",
        "|---|---|---|---|",
    ]
    for name in CHECKS:
        check = summary["checks"].get(name)
        if check is None:
            why = "판 없음" if summary.get("regenerate") == "no games" else "`--no-regenerate`"
            lines.append(f"| {CHECK_KO[name]} | 하지 않음 | - | {why} |")
            continue
        detail = ""
        if name == "regenerated":
            detail = f"{_num(check['checked'])}판을 다시 만들어 견줌"
            if check.get("stale"):
                detail += (f"; {_num(check['stale'])}판은 다른 템플릿 파일로 만든 줄이라 줄은 견주지 못함"
                           "(`--remake`로 지금 템플릿 파일로 다시 만든 사본에서 검사)")
        if name == "expected_kinds":
            detail = "기대: " + ", ".join(KIND_KO[k] for k in check["expected"])
        if not check["ok"]:
            shown = []
            for item in check["items"][:5]:
                if isinstance(item, dict):
                    shown.append(f"`{item.get('job_id')}` " + (f"{item.get('value', item.get('what'))}"
                                                                 + (f" ×{item['times']}" if "times" in item else "")))
                else:
                    shown.append(KIND_KO.get(item, f"`{item}`"))
            if shown:
                detail = (detail + "; " if detail else "") + ", ".join(shown)
        verdict = "통과" if check["ok"] else "실패"
        lines.append(f"| {CHECK_KO[name]} | {verdict} | {_num(check['count'])} | {detail} |")
    lines += [
        "",
        "결과: " + ("모든 검사 통과" if not summary["failures"] else
                   "실패한 검사 " + ", ".join(CHECK_KO[n] for n in summary["failures"])),
    ]
    return lines


def print_summary(summary):
    league = summary["league"]
    print(f"league {league['name']} (run {league['run_name']}): {summary['games']} of {league['planned_games']} "
          f"games stored, {summary['lines']} commentary lines")
    if summary["pending"]:
        print(f"{len(summary['pending'])} game(s) wait for earlier games before their commentary is made "
              "(not checked)")
    print(f"{'kind':<14} {'events':>7} {'per game':>9} {'games':>6} {'lines':>6}")
    for kind in EVENT_KINDS:
        entry = summary["kinds"][kind]
        print(f"{kind:<14} {entry['count']:>7} {_rate(entry['rate']):>9} {entry['games']:>6} {entry['lines']:>6}")
    print("kinds with zero: " + (", ".join(summary["zero"]) or "none"))
    for name in CHECKS:
        check = summary["checks"].get(name)
        if check is None:
            print(f"check {name}: not run ({summary.get('regenerate')})")
            continue
        extra = ""
        if check.get("stale"):
            extra = (f"; {check['stale']} game(s) have lines of another template file: not compared "
                     "(--remake makes them again in a copy)")
        print(f"check {name}: {'ok' if check['ok'] else 'FAILED'} ({check['count']}{extra})")
    print("all checks passed" if not summary["failures"] else "FAILED: " + ", ".join(summary["failures"]))


def build_parser():
    p = argparse.ArgumentParser(prog="tools/m5_events.py",
                                description="Count the commentary events of a broadcast database per kind and "
                                            "check the no-repeat rule")
    p.add_argument("--db", required=True, help="broadcast database (data/watch/exhibition.sqlite)")
    p.add_argument("--league", default=None, help="exhibition league name (default: the active one)")
    p.add_argument("--config", default=None, help="league.toml (for regenerating the commentary)")
    p.add_argument("--report", default=None, help="write a Korean markdown report here")
    p.add_argument("--json", default=None, help="write the summary as JSON here")
    p.add_argument("--no-regenerate", action="store_true",
                   help="do not make the commentary again (skips the 'skipped' and 'regenerated' checks)")
    p.add_argument("--expect", default=None,
                   help="comma-separated kinds that must appear at least once ('' for none; default: "
                        + ",".join(EXPECTED) + " for the default exhibition league, none for --quick and div1)")
    p.add_argument("--spoilers", action="store_true",
                   help="count a league whose broadcast is not finished (shows computed games not on air yet)")
    p.add_argument("--remake", default=None, metavar="OUT",
                   help="copy the database to OUT (a new file), make every game's commentary there again with the "
                        "current templates, and check OUT")
    return p


def spoiler_guard(db_path, league_name=None, spoilers=False):
    """None when the counts may be shown, else the reason: a broadcast that
    is not finished (docs/m5-spectator.md 7.9)."""
    if spoilers:
        return None
    with contextlib.closing(connect(db_path)) as db:
        league = find_league(db, league_name)
    if league["phase"] in (None, "finished"):
        return None
    return (f"the broadcast of league {league['name']} is not finished (phase {league['phase']}): the counts include "
            "computed games that are not on air yet. Add --spoilers to count anyway.")


def main(argv=None):
    args = build_parser().parse_args(argv)
    expect = None
    if args.expect is not None:
        expect = tuple(k.strip() for k in args.expect.split(",") if k.strip())
        unknown = [k for k in expect if k not in EVENT_KINDS]
        if unknown:
            print(f"error: unknown kinds in --expect: {', '.join(unknown)}", file=sys.stderr)
            return 2
    reason = spoiler_guard(args.db, args.league, args.spoilers)
    if reason:
        print(f"error: {reason}", file=sys.stderr)
        return 2
    db = args.db
    if args.remake:
        remake(args.db, args.remake, args.league, args.config)
        db = args.remake
    summary = summarize(db, args.league, not args.no_regenerate, expect, args.config)
    if args.remake:
        summary["remade_from"] = os.path.abspath(args.db)
    print_summary(summary)
    if args.report:
        folder = os.path.dirname(os.path.abspath(args.report))
        os.makedirs(folder, exist_ok=True)
        with open(args.report, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(report_lines(summary)) + "\n")
        print(f"report written to {args.report}")
    if args.json:
        with open(args.json, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(summary, handle, ensure_ascii=False, indent=1, default=str)
            handle.write("\n")
    return 1 if summary["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
