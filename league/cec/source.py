"""The content-source contract of the spectator (docs/m5-spectator.md 5.1).

The spectator does not know where its rounds come from. A source gives the
season, its competitions, rounds and games, and computes standings, ratings
and what is at stake from the results it is handed; what is shown when is
decided by the spectator's gate (broadcast/visibility.py). A source never
reads the broadcast state and never opens a database connection of its
own: `bind(writer)` hands it the writer thread (writer.run(fn) runs
fn(store) there).

Milestone 1 of the spectator uses the exhibition league (exhibition.py);
the tournament manager of milestone 4 implements the same contract.
"""

import abc
import dataclasses
from typing import Any

# Competition formats the contract already has room for (milestone 4).
FORMATS = ("league", "swiss", "knockout", "groups_knockout", "team_league", "team_groups_knockout", "allstar")
# Player states of the awakening story.
STATES = ("rising", "peak", "declining", "normal")


@dataclasses.dataclass(frozen=True)
class Zone:
    kind: str  # "champion" | "promotion" | "relegation" | "qualification"
    ranks: tuple  # 1-based ranks inside the zone


@dataclasses.dataclass(frozen=True)
class Division:
    number: int
    name: str
    size: int
    zones: tuple = ()


@dataclasses.dataclass(frozen=True)
class Competition:
    key: str
    name: str
    format: str
    rounds: int  # nominal count: rounds that depend on results are not counted
    divisions: tuple = ()


@dataclasses.dataclass(frozen=True)
class SourceInfo:
    name: str
    season: int
    competitions: tuple
    label: str = ""


@dataclasses.dataclass(frozen=True)
class PlayerInfo:
    key: str
    name: str
    family: str
    personality: dict
    abilities: dict
    stage: int
    state: str
    awakened_since: Any
    division: int
    history_declared: bool = False
    # Only the source reads this (profile text and so on); never sent.
    private: dict = dataclasses.field(default_factory=dict, compare=False, repr=False)

    @property
    def awakened(self):
        return self.stage >= 1


@dataclasses.dataclass(frozen=True)
class GameSlot:
    job_id: str  # unique across seasons, starts with "s<season>/"
    number: int  # global game number: the rating order
    white: str
    black: str
    job: dict  # the runner job (without record_lines)
    game_no: int = 1  # 1-based game number inside its match
    conditional: bool = False
    depends_on: tuple = ()


@dataclasses.dataclass(frozen=True)
class Match:
    key: str
    division: int
    board: int
    players: tuple  # (player key, player key): White and Black of game 1
    games: tuple  # GameSlot, in playing order
    opening: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class Fixture:
    key: str
    kind: str  # "single" | "team"
    sides: tuple
    matches: tuple
    scoring: str = "match_points"


@dataclasses.dataclass(frozen=True)
class Round:
    index: int
    label: str
    competition: str
    stage: str
    fixtures: tuple

    def matches(self):
        return [match for fixture in self.fixtures for match in fixture.matches]

    def games(self):
        return [game for match in self.matches() for game in match.games]


@dataclasses.dataclass(frozen=True)
class GameResult:
    job_id: str
    number: int
    round: int
    match: str
    white: str
    black: str
    result: str  # "1-0" | "0-1" | "1/2-1/2"
    termination: str
    plies: int


class NotReady:
    """The round needs results that are not computed yet."""

    def __init__(self, reason=""):
        self.reason = reason


class NoMoreRounds:
    """The season has no more rounds."""


@dataclasses.dataclass
class LeagueTable:
    kind = "league"
    divisions: list  # [{"number", "name", "rows": [...], "cross": {...}, "zones": [...]}]
    counted: int  # results counted


@dataclasses.dataclass
class Stakes:
    players: tuple  # player keys with something at stake
    reasons: tuple  # "champion", "promotion", "relegation", ...

    @property
    def count(self):
        return len(self.players)


class RatingBook:
    """Live Elo after a list of results applied in game-number order."""

    def __init__(self, start, k, players, results):
        self.start = float(start)
        self.k = float(k)
        self.current = {key: self.start for key in players}
        self._before = {}
        self._change = {}
        self.history = {key: [] for key in players}
        from .elo import expected_score

        for result in sorted(results, key=lambda r: r.number):
            white = self.current.setdefault(result.white, self.start)
            black = self.current.setdefault(result.black, self.start)
            self._before[result.job_id] = (white, black)
            expected = expected_score(white - black)
            score = {"1-0": 1.0, "0-1": 0.0}.get(result.result, 0.5)
            change = self.k * (score - expected)
            self._change[result.job_id] = change
            self.current[result.white] = white + change
            self.current[result.black] = black - change
            self.history.setdefault(result.white, []).append((result.job_id, self.current[result.white]))
            self.history.setdefault(result.black, []).append((result.job_id, self.current[result.black]))

    def rating(self, key):
        return self.current.get(key, self.start)

    def before(self, job_id, white=None, black=None):
        """The (White, Black) ratings before a game; a game that is not in
        the book yet gets the current ratings of its players."""
        if job_id in self._before:
            return self._before[job_id]
        return (self.rating(white), self.rating(black))

    def change(self, job_id):
        """Rating change of White in a counted game (None if not counted)."""
        return self._change.get(job_id)


class RoundSource(abc.ABC):
    key = ""
    run_name = ""

    @abc.abstractmethod
    def bind(self, writer):
        """Gives the source the writer thread (its only database access)."""

    @abc.abstractmethod
    def describe(self):
        """SourceInfo."""

    @abc.abstractmethod
    def players(self, season):
        """[PlayerInfo] of a season."""

    @abc.abstractmethod
    def round(self, index, computed):
        """Round `index` (1-based), NotReady or NoMoreRounds. `computed`:
        every stored GameResult of earlier rounds, broadcast or not."""

    def more_games(self, fixture, computed):
        """Games that results call for (tie-breaks, armageddon)."""
        return []

    @abc.abstractmethod
    def standings(self, competition, results):
        """Pure function of `results` (the spectator passes broadcast
        results only)."""

    @abc.abstractmethod
    def ratings(self, results):
        """RatingBook after `results`."""

    def stakes(self, round_, standings):
        """{match key: Stakes} from the shown standings."""
        return {}

    def first_win(self, winner, loser, before, results):
        """`winner` never beat `loser` in a game numbered below `before`."""
        for result in results:
            if result.number >= before:
                continue
            if result.white == winner and result.black == loser and result.result == "1-0":
                return False
            if result.black == winner and result.white == loser and result.result == "0-1":
                return False
        return True

    def start(self):
        """"시즌 시작" (the exhibition does nothing)."""
