"""Milestone 2 formal measurements, one step after the other, resumable.

Started by scripts/m2-measure.sh or scripts/m2-measure.ps1:

    scripts/m2-measure.sh --dry-run                 # show the plan and what is done
    scripts/m2-measure.sh                           # everything that is left
    scripts/m2-measure.sh --steps repro,stability   # only these steps
    scripts/m2-measure.sh --quick --out /tmp/m2q    # every step at toy size

Steps, in this order (bcal only when asked for with --steps):

    openings            an opening set of >= 800 openings checked by the current
                        referee at the current B (verified, or generated and verified)
    repro               tools/m2_repro.py --games 100
    stability           tools/m2_stability.py (5,000 games)
    stockfish-external  tools/m2_stockfish_external.py (1,000 games; Stockfish + python-chess)
    band                tools/m2_band.py --games 240
    sensitivity         tools/m2_sensitivity.py --games 400
    talent              tools/m2_talent.py --games 400 --limit
    referee             tools/m2_referee.py --games 200 (last: it replays adjudicated
                        games of the other databases)
    bcal                tools/m2_bcal.py --b-list 5000,10000,20000,40000 --games 200 (Stockfish)

Every tool resumes its own run (finished games are skipped). On top of that a
step that ended is marked with <logs>/<step>.done and skipped next time, as
long as its command, the engine binary and the opening set are the same; that
holds for a step whose tool reported a failed criterion too. --redo STEP runs
it again (cheap: its games are already stored).

The formal mode writes what the tools write by default: data/m2/<tool>.sqlite
and reports/m2-<tool>.md (tracked by git: a step that runs rewrites its
report); logs and markers go to data/m2/logs/. An opening set is verified
into a scratch file and replaces the set only when enough openings are left.
The quick mode writes only below --out (an empty folder, or one an earlier
quick run made): a copy of the configuration and the test profiles, its own
opening set, databases, reports and logs.

Exit code: 0 when every step passed (or finished, for the tools without a
verdict), 1 when a step ended in an error, 3 when there was no error but a
step failed its criterion, was partial or was skipped (formal mode only; the
quick mode is partial by design).
"""

import argparse
import glob
import json
import os
import re
import shutil
import sys
import time

import cec_common as c

TAG = "m2-measure"
MIN_OPENINGS = 800
GENERATED_SET = os.path.join("data", "openings-960.json")
GENERATE_COUNT = 960
QUICK_B = 1000
QUICK_OPENINGS = 8
# Marks a folder made by --quick, so that a later quick run may write into it.
QUICK_MARKER = ".cec-m2-quick"
# Concurrent games of stockfish-external: two engines a game, real-clock and
# movetime games among them (its own default is 2 as well).
STOCKFISH_EXTERNAL_JOBS = 2

DEFAULT_STEPS = ["openings", "repro", "stability", "stockfish-external", "band", "sensitivity", "talent", "referee"]
ALL_STEPS = DEFAULT_STEPS + ["bcal"]

# name: (tool, database name or None, report name, needs Stockfish, needs python-chess)
TOOLS = {
    "repro": ("m2_repro.py", "repro", "m2-repro.md", False, False),
    "stability": ("m2_stability.py", "stability", "m2-stability.md", False, False),
    "stockfish-external": ("m2_stockfish_external.py", None, "m2-stockfish-external.md", True, True),
    "band": ("m2_band.py", "band", "m2-band.md", False, False),
    "sensitivity": ("m2_sensitivity.py", "sensitivity", "m2-sensitivity.md", False, False),
    "talent": ("m2_talent.py", "talent", "m2-talent.md", False, False),
    "referee": ("m2_referee.py", "referee", "m2-referee.md", False, False),
    "bcal": ("m2_bcal.py", "bcal", "m2-bcal.md", True, False),
}

VERDICTS = {0: "pass", 1: "fail or partial (read the report)", 3: "partial (clean, fewer games than required)"}
# These tools write their report and return 0 whatever the values are.
NO_VERDICT = ("band", "sensitivity", "bcal")


def formal_args(step, jobs):
    j = str(jobs)
    return {
        "repro": ["--games", "100", "--jobs", str(max(2, jobs))],
        "stability": ["--jobs", j],
        "stockfish-external": ["--jobs", str(min(jobs, STOCKFISH_EXTERNAL_JOBS))],
        "band": ["--games", "240", "--jobs", j],
        "sensitivity": ["--games", "400", "--jobs", j],
        "talent": ["--games", "400", "--limit", "--jobs", j],
        "referee": ["--games", "200", "--jobs", j],
        "bcal": ["--b-list", "5000,10000,20000,40000", "--games", "200", "--jobs", j],
    }[step]


def quick_args(step, jobs, out):
    j = str(min(jobs, 2))
    b = ["--base-budget", str(QUICK_B)]
    if step == "repro":
        return ["--games", "2", "--jobs", "2"] + b
    if step == "stability":
        return ["--games", "6", "--jobs", j] + b
    if step == "stockfish-external":
        return ["--games", "4", "--jobs", j, "--stockfish-nodes", "2000", "--max-plies", "120"] + b
    if step == "band":
        return ["--games", "6", "--jobs", j] + b
    if step == "sensitivity":
        return ["--abilities", "vision", "--games", "2", "--side-games", "2", "--max-games", "2", "--jobs", j] + b
    if step == "talent":
        return ["--stages", "1", "--flaws", "glass_mental", "--probe", "2", "--games", "2", "--max-games", "2",
                "--limit", "--jobs", j] + b
    if step == "referee":
        # Only the databases of this quick run, never data/m2/.
        sources = sorted(
            p for p in glob.glob(os.path.join(out, "data", "m2", "*.sqlite"))
            if os.path.basename(p) != "referee.sqlite"
        )
        extra = ["--sources", ",".join(sources)] if sources else ["--skip-flips"]
        return ["--games", "2", "--max-games", "2", "--resign-sample", "3", "--draw-sample", "2", "--jobs", j] + b + extra
    if step == "bcal":
        return ["--b-list", "500,1000", "--elos", "1500,1900", "--sf-nodes", "2000", "--games", "4", "--jobs", j]
    raise KeyError(step)


class Plan:
    def __init__(self, args):
        self.args = args
        self.quick = args.quick
        self.jobs = args.jobs or c.cpu_jobs()
        self.config = c.load_config()
        if self.quick:
            if not args.out:
                raise c.ScriptError("--quick needs --out FOLDER (a scratch folder; nothing else is written)")
            self.out = os.path.abspath(args.out)
            self.check_quick_out()
            self.logs = os.path.join(self.out, "logs")
            self.db_dir = os.path.join(self.out, "data", "m2")
            self.report_dir = os.path.join(self.out, "reports")
            self.config_path = os.path.join(self.out, "config", "league.toml")
            self.base_budget = QUICK_B
        else:
            self.out = c.REPO_ROOT
            self.logs = os.path.join(c.REPO_ROOT, "data", "m2", "logs")
            self.db_dir = os.path.join(c.REPO_ROOT, "data", "m2")
            self.report_dir = os.path.join(c.REPO_ROOT, "reports")
            self.config_path = None
            self.base_budget = self.config.base_budget
        self.engine = self.config.engine_path
        self.openings = None
        self.results = []
        self.not_passed = []

    def check_quick_out(self):
        c.output_dir(self.out, "--out")
        for folder in ("data/m2", "reports", "config", "profiles", "engine", "league", "tools", "docs", "scripts"):
            if c.inside(self.out, os.path.join(c.REPO_ROOT, folder)):
                raise c.ScriptError(f"--out must not be inside {folder}/ of the repository")
        if os.path.realpath(self.out) in (os.path.realpath(c.REPO_ROOT), os.path.realpath(os.path.join(c.REPO_ROOT, "data"))):
            raise c.ScriptError("--out must be a folder of its own")
        # The quick run copies config/ and profiles/ there and writes reports/:
        # never into a folder that holds anything else.
        if os.path.isdir(self.out) and os.listdir(self.out) and not os.path.exists(os.path.join(self.out, QUICK_MARKER)):
            raise c.ScriptError(f"--out {self.out} is not empty and was not made by an earlier quick run; "
                                "give a new or empty folder")

    # -- quick-mode scratch root ------------------------------------------------

    def prepare_quick_root(self):
        """A configuration root below --out: the tools resolve every default
        path (databases, reports, the Stockfish game log) against it."""
        c.ensure_ignored_dir(self.out)
        with open(os.path.join(self.out, QUICK_MARKER), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("made by scripts/m2-measure --quick; a later quick run may write here\n")
        os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
        source = self.config.path or os.path.join(c.REPO_ROOT, "config", "league.toml")
        with open(source, "r", encoding="utf-8") as handle:
            text = handle.read()
        # The copy's league B is the quick B, so the quick opening set (made
        # at that B) passes the tools' opening-set check, which wants the
        # set checked with 8 x the league's B.
        text, count = re.subn(r"(?m)^base_budget\s*=\s*\d+", f"base_budget = {QUICK_B}", text, count=1)
        if count != 1:
            raise c.ScriptError(f"{source}: no base_budget line to set for the quick run")
        with open(self.config_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        profiles = os.path.join(self.out, "profiles", "test")
        os.makedirs(profiles, exist_ok=True)
        for path in glob.glob(os.path.join(c.PROFILES_DIR, "*.json")):
            shutil.copyfile(path, os.path.join(profiles, os.path.basename(path)))
        for folder in (self.db_dir, self.report_dir, os.path.join(self.out, "data")):
            os.makedirs(folder, exist_ok=True)
        # The copied configuration names the engine relative to its own root.
        os.environ["CEC_ENGINE"] = self.engine

    # -- markers ----------------------------------------------------------------

    def marker_path(self, step):
        return os.path.join(self.logs, f"{step}.done")

    def log_path(self, step):
        return os.path.join(self.logs, f"{step}.log")

    def read_marker(self, step):
        try:
            with open(self.marker_path(step), "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    def write_marker(self, step, key, code, verdict, seconds):
        with open(self.marker_path(step), "w", encoding="utf-8", newline="\n") as handle:
            json.dump(
                {"key": key, "exit_code": code, "verdict": verdict, "seconds": round(seconds, 1),
                 "finished": time.strftime("%Y-%m-%d %H:%M:%S")},
                handle, indent=1, sort_keys=True,
            )
            handle.write("\n")

    def record(self, step, status, detail="", seconds=0.0):
        self.results.append((step, status, detail, seconds))
        c.say(TAG, f"{step}: {status}" + (f" ({detail})" if detail else ""))

    def note_not_passed(self, step, why):
        self.not_passed.append((step, why))

    # -- openings ----------------------------------------------------------------

    def runner(self, args, step):
        cmd = [sys.executable, "-m", "cec"] + args
        if self.config_path:
            cmd += ["--config", self.config_path]
        return c.run(TAG, cmd, cwd=c.LEAGUE_DIR, log_path=self.log_path(step), check=False)

    def opening_status(self, path):
        """(count, checked) of a set: checked means made or verified by the
        current engine binary and referee family at the current B."""
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return 0, False
        meta = data.get("meta") or {}
        count = len(data.get("openings") or [])
        final = int(self.config.openings.get("final_factor", 8)) * self.base_budget
        binary = c.file_sha256(self.engine)
        # The referee family as the measurement tools see it
        # (league/cec/measure.py, opening_set_problems).
        try:
            with open(self.config.referee_profile_path, "r", encoding="utf-8-sig") as handle:
                family = json.load(handle).get("family")
        except (OSError, ValueError):
            family = None
        family = self.config.referee.get("family") or family
        if meta.get("verified_binary"):
            checked = meta.get("verified_binary") == binary and meta.get("verified_final_nodes") == final
        else:
            checked = meta.get("engine_binary") == binary and meta.get("final_nodes") == final
        checked = checked and meta.get("referee_family") == family
        return count, checked

    def step_openings(self):
        step = "openings"
        started = time.monotonic()
        minimum = QUICK_OPENINGS if self.quick else MIN_OPENINGS
        if self.quick:
            path = os.path.join(self.out, "data", "openings-quick.json")
            generate = not os.path.exists(path)
            count = QUICK_OPENINGS
        elif self.args.openings:
            path = os.path.abspath(self.args.openings)
            have, _ = self.opening_status(path)
            if have < minimum:
                raise c.ScriptError(f"{path} has {have} openings; the formal measurements need {minimum}")
            generate = False
            count = None
        else:
            path = self.config.openings_path
            have, _ = self.opening_status(path)
            if have < minimum:
                fallback = os.path.join(c.REPO_ROOT, GENERATED_SET)
                c.say(TAG, f"{os.path.relpath(path, c.REPO_ROOT)} has {have} openings (< {minimum}); "
                           f"using {GENERATED_SET} instead")
                path = fallback
            generate = not os.path.exists(path)
            count = GENERATE_COUNT
        self.openings = path
        if self.args.dry_run:
            have, checked = self.opening_status(path)
            state = "missing, will be generated" if generate else f"{have} openings, " + (
                "checked by this binary at this B" if checked else "will be verified")
            self.record(step, "plan", f"{path}: {state}")
            return True
        if generate:
            c.say(TAG, f"generating {count} openings into {path} (resumable: {os.path.basename(path)}.partial)")
            jobs = min(self.jobs, 2) if self.quick else self.jobs
            args = ["openings", "--count", str(count), "--seed", "2026", "--jobs", str(jobs), "--out", path]
            if self.quick:
                args += ["--base-budget", str(self.base_budget)]
            if self.runner(args, step) != 0:
                self.record(step, "error", f"generation failed, see {self.log_path(step)}", time.monotonic() - started)
                return False
        have, checked = self.opening_status(path)
        # The quick mode always runs the verification too, so that both
        # commands of the opening step are exercised.
        if checked and have >= minimum and not self.quick and "openings" not in self.redo:
            self.record(step, "done", f"{have} openings in {path}, checked by this binary at B = {self.base_budget}",
                        time.monotonic() - started)
            return True
        # `cec openings --verify` writes its --out before it checks --min-count,
        # so verify into a scratch file and replace the set only when it holds.
        scratch = os.path.join(self.logs, "openings-verify.json")
        if os.path.exists(scratch):
            os.remove(scratch)
        code = self.runner(
            ["openings", "--verify", "--file", path, "--out", scratch, "--base-budget", str(self.base_budget),
             "--min-count", str(minimum)],
            step,
        )
        have, checked = self.opening_status(scratch)
        if code != 0 or not checked or have < minimum:
            self.record(step, "error", f"the verification kept {have} openings (need {minimum}, exit code {code}); "
                                       f"{path} is unchanged, the verified copy is {scratch}; "
                                       f"see {self.log_path(step)}",
                        time.monotonic() - started)
            if not self.quick:
                c.say(TAG, "generate a new set (docs/run-guide.md 8.1) and pass it with --openings FILE")
            return False
        os.replace(scratch, path)
        have, checked = self.opening_status(path)
        self.write_marker(step, {"set": path, "sha256": c.file_sha256(path)}, 0, "pass", time.monotonic() - started)
        self.record(step, "done", f"{have} openings verified in {path}", time.monotonic() - started)
        if not self.quick and os.path.realpath(path) != os.path.realpath(self.config.openings_path):
            c.say(TAG, f"note: config/league.toml [openings] file still names {self.config.data['openings']['file']}; "
                       f"the measurements here use {path}")
        return True

    # -- measurement tools ---------------------------------------------------------

    def tool_command(self, step, python):
        tool, db, report, _, _ = TOOLS[step]
        if self.quick:
            extra = quick_args(step, self.jobs, self.out) + ["--config", self.config_path]
        else:
            extra = formal_args(step, self.jobs)
        cmd = [python, os.path.join(c.TOOLS_DIR, tool)] + extra + ["--openings", self.openings]
        if db:
            cmd += ["--db", os.path.join(self.db_dir, f"{db}.sqlite")]
        cmd += ["--report", os.path.join(self.report_dir, report)]
        return cmd

    def marker_key(self, step, cmd):
        args = list(cmd[1:])
        if step != "repro" and "--jobs" in args:
            # The number of workers never changes a stored game (repro puts
            # it into its run names, so there it counts).
            at = args.index("--jobs")
            del args[at:at + 2]
        return {
            "args": [c.short(a) for a in args],
            "engine": c.file_sha256(self.engine),
            "openings": c.file_sha256(self.openings) if self.openings and os.path.exists(self.openings) else None,
        }

    def step_tool(self, step):
        tool, _, report, needs_stockfish, needs_chess = TOOLS[step]
        python = sys.executable
        if needs_stockfish:
            stockfish = self.config.stockfish_path
            if not c.stockfish_found(stockfish):
                self.record(step, "skipped", f"Stockfish not found at {stockfish}; give its full path in "
                                             "[stockfish] path of config/league.toml (or CEC_STOCKFISH)")
                self.note_not_passed(step, "skipped")
                return
        if needs_chess:
            python = c.dev_python()
            if python is None:
                self.record(step, "skipped", c.NEEDS_CHESS)
                self.note_not_passed(step, "skipped")
                return
        cmd = self.tool_command(step, python)
        key = self.marker_key(step, cmd)
        marker = self.read_marker(step)
        if marker and marker.get("key") == key and step not in self.redo:
            self.record(step, "done earlier", f"{marker.get('verdict')}, {marker.get('finished')}; --redo {step} to run again")
            if marker.get("exit_code") not in (0, None):
                self.note_not_passed(step, marker.get("verdict"))
            return
        if self.args.dry_run:
            state = "will run" if not marker else "will run again (command, binary or opening set changed)"
            self.record(step, "plan", f"{state}: {c.quote(cmd[1:])}")
            return
        report_path = cmd[cmd.index("--report") + 1]
        before = os.path.getmtime(report_path) if os.path.exists(report_path) else None
        started = time.monotonic()
        code = c.run(TAG, cmd, cwd=c.REPO_ROOT, log_path=self.log_path(step), check=False)
        seconds = time.monotonic() - started
        written = os.path.exists(report_path) and os.path.getmtime(report_path) != before
        if code in VERDICTS and written:
            verdict = "finished (read the report)" if step in NO_VERDICT and code == 0 else VERDICTS[code]
            self.write_marker(step, key, code, verdict, seconds)
            self.record(step, "done", f"{verdict}; report {c.short(report_path)}", seconds)
            if code != 0:
                self.note_not_passed(step, verdict)
        else:
            self.record(step, "error", f"exit code {code}, no new report; see {c.short(self.log_path(step))}", seconds)

    # -- driver ----------------------------------------------------------------------

    def run(self):
        steps = self.args.steps
        self.redo = set(self.args.redo)
        c.say(TAG, f"mode: {'quick (toy sizes)' if self.quick else 'formal'}; jobs {self.jobs}; "
                   f"engine {self.engine}")
        if not os.path.isfile(self.engine):
            raise c.ScriptError(f"engine binary not found: {self.engine}; run scripts/setup first")
        if not self.args.dry_run:
            if self.quick:
                self.prepare_quick_root()
            c.ensure_ignored_dir(self.logs)
        c.say(TAG, f"logs and .done markers: {self.logs}")
        if not self.quick:
            c.say(TAG, "formal mode: every step that runs rewrites its report in reports/ (tracked by git: "
                       "commit or copy a report first to keep it)")
            if "bcal" in steps:
                c.say(TAG, "bcal plays its 800 Stockfish games again (about 4.3 CPU-hours) and replaces "
                           "reports/m2-bcal.md, the measurement behind B = 30,000")
        # Every step needs the opening set, so it is always looked at; this
        # does real work only when the set is missing or not checked.
        if not self.step_openings():
            self.print_summary()
            return 1
        for step in steps:
            if step == "openings":
                continue
            self.step_tool(step)
        self.print_summary()
        if any(status == "error" for _, status, _, _ in self.results):
            return 1
        if self.not_passed and not self.quick and not self.args.dry_run:
            print("Not passed: " + ", ".join(f"{step} ({why})" for step, why in self.not_passed))
            return 3
        return 0

    def print_summary(self):
        print()
        print("Summary:")
        for step, status, detail, seconds in self.results:
            took = f"{seconds / 60:.1f} min" if seconds else ""
            print(f"  {step:<19} {status:<13} {took:>9}  {detail}")


def parse_steps(text, allowed):
    if text == "all":
        return list(ALL_STEPS)
    steps = [s.strip() for s in text.split(",") if s.strip()]
    for step in steps:
        if step not in allowed:
            raise c.ScriptError(f"unknown step {step!r}; steps: {', '.join(ALL_STEPS)}")
    return [s for s in ALL_STEPS if s in steps]


def main():
    parser = argparse.ArgumentParser(
        prog="scripts/m2-measure", description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog="\n".join(__doc__.splitlines()[2:]),
    )
    parser.add_argument("--jobs", type=int, default=None,
                        help="concurrent games (default: logical CPU cores - 1; stockfish-external at most 2)")
    parser.add_argument("--steps", default=",".join(DEFAULT_STEPS),
                        help="comma-separated steps, or 'all' (adds bcal); default: " + ",".join(DEFAULT_STEPS))
    parser.add_argument("--redo", default="", help="comma-separated steps to run again although they are marked done")
    parser.add_argument("--openings", default=None, help="opening set to measure on (default: the configured set)")
    parser.add_argument("--quick", action="store_true", help="every step at toy size into --out (B = 1,000)")
    parser.add_argument("--out", default=None, help="output folder of --quick")
    parser.add_argument("--dry-run", action="store_true", help="print the plan and what is done; run nothing")
    args = parser.parse_args()
    args.steps = parse_steps(args.steps, ALL_STEPS)
    args.redo = parse_steps(args.redo, ALL_STEPS) if args.redo else []
    if args.out and not args.quick:
        raise c.ScriptError("--out belongs to --quick; the formal mode writes data/m2/ and reports/")
    if args.quick and args.openings:
        raise c.ScriptError("--quick makes its own small opening set; leave out --openings")
    if args.jobs is not None and args.jobs < 1:
        raise c.ScriptError("--jobs must be at least 1")
    c.adopt_cargo_target(TAG)
    return Plan(args).run()


if __name__ == "__main__":
    sys.exit(c.main_wrapper(TAG, main))
