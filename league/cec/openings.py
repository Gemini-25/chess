"""Opening set generation with the referee (spec "경기 운영 > 오프닝 모음").

An opening is a line of 4, 6 or 8 plies from the chess starting position:
both sides have made the same number of moves (two to four each), so White
is to move. At each ply the referee scores every legal move (a search of the
position after the move with the referee budget of `child_factor` x B
nodes); one of the moves within `candidate_window_cp` of the best is picked
by the seed. The final position is searched with `final_factor` x B nodes
and the opening is kept when that score is within `keep_abs_cp`. Equal
positions (same placement, side to move, castling rights and en passant
square) are kept once.

Attempt `i` of a set is a pure function of (seed, i) and of the referee, so
the set is the same for any number of workers: attempts are merged in index
order until enough openings are kept.

A set is only valid for the referee that made it. `verify_set` searches the
final position of every opening again with the referee in use and drops the
openings that are no longer within `keep_abs_cp`; the measurement tools
refuse a set that was neither generated nor verified with the current engine
binary (`measure.opening_set_problems`).

Command line (from the league/ directory):

    python -m cec openings --count 240 --seed 2026 --out ../data/openings-provisional.json
    python -m cec openings --verify [--file ../data/openings-provisional.json]
"""

import argparse
import concurrent.futures
import json
import multiprocessing
import os
import sys
import time

from . import profiles
from .build import engine_build_info
from .config import Config, ConfigError
from .game import STARTPOS_FEN, _base_referee_profile, _configure_cec
from .seeds import DetRng, derive_seed
from .uci import MATE_CP, UciEngine, watch_parent


def position_key(fen):
    """What makes two openings "the same position"."""
    return " ".join(fen.split()[:4])


class OpeningGenerator:
    """Owns one referee process and a cache of scored positions."""

    def __init__(self, config, base_budget=None, referee_profile=None):
        self.config = config
        self.base_budget = int(base_budget or config.base_budget)
        settings = config.openings
        self.min_plies = int(settings.get("min_plies", 4))
        self.max_plies = int(settings.get("max_plies", 8))
        self.window = int(settings.get("candidate_window_cp", 30))
        self.keep_abs = int(settings.get("keep_abs_cp", 50))
        self.child_nodes = int(settings.get("child_factor", 8)) * self.base_budget
        self.final_nodes = int(settings.get("final_factor", 8)) * self.base_budget
        # Both sides make the same number of moves (spec: "백·흑 각 2~4번").
        self.lengths = [n for n in range(self.min_plies, self.max_plies + 1) if n % 2 == 0]
        if not self.lengths:
            raise ConfigError("openings: no even ply count between min_plies and max_plies")
        self.profile = profiles.referee_profile_for(
            referee_profile or _base_referee_profile(config), []
        )
        cfg = config.engine
        self.engine = UciEngine(
            [config.engine_path],
            name="referee",
            startup_timeout=float(cfg.get("startup_timeout_s", 20.0)),
            command_timeout=float(cfg.get("command_timeout_s", 20.0)),
        )
        self.engine.start()
        _configure_cec(self.engine, config, self.profile, 0, self.base_budget, 0, {})
        self._scored = {}
        self.searches = 0

    def close(self):
        self.engine.close()

    def parameters(self):
        return {
            "base_budget": self.base_budget,
            "min_plies": self.min_plies,
            "max_plies": self.max_plies,
            "candidate_window_cp": self.window,
            "keep_abs_cp": self.keep_abs,
            "child_nodes": self.child_nodes,
            "final_nodes": self.final_nodes,
            "referee_hash": profiles.profile_hash(self.profile),
        }

    def _search(self, moves, nodes):
        """Score of the position after `moves` for the side to move."""
        timeout = float(self.config.engine.get("watchdog_base_s", 30.0)) + nodes / max(
            1, int(self.config.engine.get("watchdog_min_nps", 20000))
        )
        self.engine.new_game()
        self.engine.set_position(None, moves)
        outcome = self.engine.go(f"nodes {nodes}", timeout)
        self.searches += 1
        if outcome.cp is None:
            raise ConfigError("the referee returned no score")
        return outcome.cp

    def score_moves(self, moves):
        """[(move, score for the mover)] for every legal move, in the
        referee's (sorted) move order. Cached per line."""
        key = tuple(moves)
        if key in self._scored:
            return self._scored[key]
        self.engine.set_position(None, moves)
        legal = self.engine.legal()
        scored = []
        for move in legal:
            line = list(moves) + [move]
            self.engine.set_position(None, line)
            status = self.engine.status()
            if status == "checkmate":
                value = MATE_CP
            elif status != "ongoing":
                value = 0
            else:
                value = -self._search(line, self.child_nodes)
            scored.append((move, value))
        self._scored[key] = scored
        return scored

    def final_score(self, moves):
        """(status, referee score from White's view) of the position after
        `moves`, searched with the final budget."""
        self.engine.set_position(None, moves)
        status = self.engine.status()
        if status != "ongoing":
            return status, None
        side = self.engine.fen().split()[1]
        score = self._search(moves, self.final_nodes)
        return status, score if side == "w" else -score

    def attempt(self, seed, index):
        """Builds candidate opening `index`. Returns a dict with `kept`
        False when the line ended early or its score is out of range."""
        rng = DetRng(derive_seed(seed, "opening", index))
        length = rng.choice(self.lengths)
        moves = []
        for _ in range(length):
            scored = self.score_moves(moves)
            if not scored:
                return {"index": index, "kept": False, "reason": "terminal", "moves": " ".join(moves)}
            best = max(value for _, value in scored)
            candidates = [move for move, value in scored if value >= best - self.window]
            moves.append(rng.choice(candidates))
        self.engine.set_position(None, moves)
        if self.engine.status() != "ongoing":
            return {"index": index, "kept": False, "reason": "terminal", "moves": " ".join(moves)}
        fen = self.engine.fen()
        side = fen.split()[1]
        score = self._search(moves, self.final_nodes)
        ref_cp = score if side == "w" else -score
        return {
            "index": index,
            "kept": abs(ref_cp) <= self.keep_abs,
            "reason": "ok" if abs(ref_cp) <= self.keep_abs else "score",
            "moves": " ".join(moves),
            "plies": length,
            "fen": fen,
            "key": position_key(fen),
            "ref_cp": ref_cp,
        }


# -- parallel generation --------------------------------------------------------

_WORKER = {}


def _worker_init(config, base_budget, referee_profile):
    # A worker whose parent was killed must not stay behind with its engine.
    watch_parent()
    _WORKER["generator"] = OpeningGenerator(config, base_budget, referee_profile)


def _worker_attempt(seed, index):
    return _WORKER["generator"].attempt(seed, index)


def generate_set(
    config,
    count,
    seed,
    workers=1,
    base_budget=None,
    referee_profile=None,
    progress=None,
    partial_path=None,
    max_attempts=None,
):
    """Generates `count` openings. Returns {"meta": ..., "openings": [...]}.

    `partial_path` names a file in which finished attempts are kept, so an
    interrupted generation continues where it stopped.
    """
    count = int(count)
    workers = max(1, int(workers or 1))
    max_attempts = int(max_attempts or max(200, count * 30))
    probe = OpeningGenerator(config, base_budget, referee_profile)
    parameters = probe.parameters()
    parameters["seed"] = int(seed)

    done = {}
    if partial_path and os.path.exists(partial_path):
        try:
            with open(partial_path, "r", encoding="utf-8") as handle:
                header = json.loads(handle.readline() or "{}")
                if header == parameters:
                    for line in handle:
                        line = line.strip()
                        if line:
                            item = json.loads(line)
                            done[item["index"]] = item
        except (OSError, ValueError, KeyError):
            done = {}
    partial = None
    if partial_path:
        partial = open(partial_path, "w", encoding="utf-8", newline="\n")
        partial.write(json.dumps(parameters, sort_keys=True) + "\n")
        for index in sorted(done):
            partial.write(json.dumps(done[index], sort_keys=True) + "\n")
        partial.flush()

    openings = []
    seen = set()
    stats = {"attempts": 0, "duplicate": 0, "score": 0, "terminal": 0}

    def merge(item):
        stats["attempts"] += 1
        if not item["kept"]:
            stats[item["reason"]] = stats.get(item["reason"], 0) + 1
            return
        if item["key"] in seen:
            stats["duplicate"] += 1
            return
        seen.add(item["key"])
        openings.append(
            {
                "id": len(openings),
                "fen": item["fen"],
                "moves": item["moves"],
                "plies": item["plies"],
                "ref_cp": item["ref_cp"],
                "attempt": item["index"],
            }
        )

    def record(item):
        done[item["index"]] = item
        if partial is not None:
            partial.write(json.dumps(item, sort_keys=True) + "\n")
            partial.flush()

    executor = None
    try:
        if workers > 1:
            probe.close()
            probe = None
            executor = concurrent.futures.ProcessPoolExecutor(
                max_workers=workers,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_worker_init,
                initargs=(config, base_budget, referee_profile),
            )
        next_index = 0
        block = max(1, workers * 4)
        while len(openings) < count:
            if next_index >= max_attempts:
                raise ConfigError(
                    f"only {len(openings)} openings after {max_attempts} attempts; "
                    "widen the candidate window or the score range"
                )
            indices = list(range(next_index, min(max_attempts, next_index + block)))
            next_index = indices[-1] + 1
            missing = [i for i in indices if i not in done]
            if executor is not None:
                futures = [executor.submit(_worker_attempt, seed, i) for i in missing]
                for future in futures:
                    record(future.result())
            else:
                for i in missing:
                    record(probe.attempt(seed, i))
            for i in indices:
                if len(openings) < count:
                    merge(done[i])
            if progress is not None:
                progress(len(openings), count, stats)
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
        if probe is not None:
            probe.close()
        if partial is not None:
            partial.close()

    build = engine_build_info(config.engine_path, config.root)
    meta = dict(parameters)
    meta.update(
        {
            "count": len(openings),
            "attempts": stats["attempts"],
            "rejected_duplicate": stats["duplicate"],
            "rejected_score": stats["score"],
            "rejected_terminal": stats["terminal"],
            "engine_build": build["label"],
            "engine_binary": build["binary_sha256"],
            "referee_family": profiles.family_of(
                profiles.referee_profile_for(referee_profile or _base_referee_profile(config), [])
            ),
        }
    )
    return {"meta": meta, "openings": openings}


def verify_set(opening_set, config, base_budget=None, referee_profile=None, progress=None):
    """Checks an existing set with the referee in use.

    The final position of every opening is searched again with the final
    budget. An opening outside `keep_abs_cp`, with an odd number of plies
    or with a ply count outside the configured range is dropped; the others
    keep their ids and get the new score. Returns (new set, report), where
    the report lists what was dropped and the largest score change.
    """
    generator = OpeningGenerator(config, base_budget, referee_profile)
    kept = []
    dropped = []
    largest_change = 0
    try:
        for index, opening in enumerate(opening_set["openings"]):
            moves = (opening.get("moves") or "").split()
            reason = None
            ref_cp = None
            if len(moves) not in generator.lengths:
                reason = f"{len(moves)} plies"
            else:
                status, ref_cp = generator.final_score(moves)
                if status != "ongoing":
                    reason = status
                elif abs(ref_cp) > generator.keep_abs:
                    reason = f"referee score {ref_cp:+d}"
            if reason is None:
                if opening.get("ref_cp") is not None:
                    largest_change = max(largest_change, abs(ref_cp - opening["ref_cp"]))
                item = dict(opening)
                item["ref_cp"] = ref_cp
                kept.append(item)
            else:
                dropped.append({"id": opening.get("id"), "moves": opening.get("moves"), "reason": reason})
            if progress is not None:
                progress(index + 1, len(opening_set["openings"]), len(kept))
        parameters = generator.parameters()
    finally:
        generator.close()
    build = engine_build_info(config.engine_path, config.root)
    meta = dict(opening_set.get("meta") or {})
    meta.update(
        {
            "count": len(kept),
            "verified_build": build["label"],
            "verified_binary": build["binary_sha256"],
            "verified_final_nodes": parameters["final_nodes"],
            "verified_referee_hash": parameters["referee_hash"],
            "verified_dropped": len(dropped),
            "referee_family": profiles.family_of(
                profiles.referee_profile_for(referee_profile or _base_referee_profile(config), [])
            ),
        }
    )
    report = {"kept": len(kept), "dropped": dropped, "largest_change_cp": largest_change}
    return {"meta": meta, "openings": kept}, report


def save_set(opening_set, path):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write('{\n"meta": ')
        handle.write(json.dumps(opening_set["meta"], sort_keys=True))
        handle.write(',\n"openings": [\n')
        rows = [json.dumps(o, sort_keys=True) for o in opening_set["openings"]]
        handle.write(",\n".join(rows))
        handle.write("\n]\n}\n")


def load_set(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise ConfigError(f"cannot read openings {path}: {exc}") from exc
    except ValueError as exc:
        raise ConfigError(f"invalid openings file {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("openings"), list):
        raise ConfigError(f"{path} is not an opening set")
    for opening in data["openings"]:
        if not isinstance(opening, dict) or "fen" not in opening:
            raise ConfigError(f"{path}: an opening without a FEN")
    return data


def load_openings(path=None, config=None):
    """The list of openings of a set file (default: the configured set)."""
    if path is None:
        path = (config or Config.load()).openings_path
    return load_set(path)["openings"]


STARTPOS_OPENING = {"id": "startpos", "fen": STARTPOS_FEN, "moves": "", "plies": 0, "ref_cp": None}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate or verify an opening set with the referee.")
    parser.add_argument("--count", type=int, default=200)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--out", default=None, help="output JSON (default: the configured set)")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--base-budget", type=int, default=None)
    parser.add_argument("--config", default=None)
    parser.add_argument("--referee-family", default=None, help="override the referee's family")
    parser.add_argument(
        "--verify",
        action="store_true",
        help="check an existing set with the referee in use instead of generating one",
    )
    parser.add_argument("--file", default=None, help="set to verify (default: the configured set)")
    parser.add_argument("--min-count", type=int, default=200, help="--verify fails below this many openings")
    args = parser.parse_args(argv)

    config = Config.load(args.config)
    if args.referee_family:
        config = config.with_overrides({"referee": {"family": args.referee_family}})
    out = args.out or config.openings_path
    started = time.monotonic()

    if args.verify:
        source = args.file or config.openings_path
        target = args.out or source

        def verify_progress(done, total, kept):
            print(f"\r{done}/{total} checked, {kept} kept {time.monotonic() - started:.0f}s", end="", file=sys.stderr, flush=True)

        checked, report = verify_set(load_set(source), config, base_budget=args.base_budget, progress=verify_progress)
        print(file=sys.stderr)
        # A set that falls below --min-count is not written: verifying in
        # place must never shrink the set that is in use.
        enough = report["kept"] >= args.min_count
        if enough:
            save_set(checked, target)
        print(
            f"verified {source}: {report['kept']} kept, {len(report['dropped'])} dropped, "
            f"largest score change {report['largest_change_cp']} cp; "
            + (f"written to {target}" if enough else f"nothing written, {target} is unchanged")
        )
        for item in report["dropped"][:20]:
            print(f"dropped opening {item['id']} ({item['moves']}): {item['reason']}")
        if not enough:
            print(
                f"error: only {report['kept']} openings are left (at least {args.min_count} are needed); "
                "generate a new set",
                file=sys.stderr,
            )
            return 1
        return 0

    def progress(kept, wanted, stats):
        print(
            f"\r{kept}/{wanted} kept, {stats['attempts']} attempts "
            f"({stats['duplicate']} duplicate, {stats['score']} out of range) "
            f"{time.monotonic() - started:.0f}s",
            end="",
            file=sys.stderr,
            flush=True,
        )

    opening_set = generate_set(
        config,
        args.count,
        args.seed,
        workers=args.jobs,
        base_budget=args.base_budget,
        progress=progress,
        partial_path=out + ".partial",
    )
    print(file=sys.stderr)
    save_set(opening_set, out)
    try:
        os.remove(out + ".partial")
    except OSError:
        pass
    print(f"wrote {len(opening_set['openings'])} openings to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
