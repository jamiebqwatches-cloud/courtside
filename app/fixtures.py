"""Fixture generation for social padel formats.

Americano: every player partners a different person each round; pairs are then
matched against pairs of similar combined strength so courts stay competitive.
Players arrive on Playtomic's 0–7 scale. A hesitant self-rating is pulled gently
toward the field median so one over-confident guess does not distort a court.

Events can run several divisions at once (Beginner / Intermediate / Advanced…),
each on its own share of the club's courts with an independent rotation.

Pure functions only, no database and no Flask, so this module is trivially testable
and can be lifted into the club's existing tournament software as-is.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from statistics import median

# Every level in the system is on Playtomic's 0.00–7.00 scale, so a player who
# types their app rating and one who self-assesses end up directly comparable.
LEVEL_MIN, LEVEL_MAX = 0.0, 7.0

# The self-assessment picker for players without the app. Each option maps to
# a point on the same 0–7 scale; the titles only exist to help someone choose.
SELF_LEVELS: dict[int, tuple[float, str, str]] = {
    1: (0.5, "Just starting", "First few sessions. Still learning the walls and the scoring."),
    2: (1.5, "Beginner", "Can rally and serve. Working on positioning and the lob."),
    3: (2.5, "Intermediate", "Comfortable in doubles. Uses the glass, plays the net."),
    4: (3.5, "Upper intermediate", "Consistent, tactical. Bandeja and víbora in the locker."),
    5: (4.5, "Advanced", "Controls points. Smashes to win, defends off the back glass."),
    6: (5.5, "Expert", "Plays leagues or ranked tournaments. Few weak shots."),
    7: (6.5, "Pro", "Regional or national competitor. Coaches other people."),
}

CONFIDENCE: dict[str, tuple[str, float]] = {
    # key: (label, how much we trust the rating, 0..1)
    "guessing": ("Guessing", 0.5),
    "fairly": ("Fairly sure", 0.8),
    "certain": ("Certain", 1.0),
}

# Default divisions offered when an organiser turns them on. Upper bound is
# exclusive except for the last, which runs to 7.0 inclusive.
DEFAULT_DIVISIONS: list[dict] = [
    {"name": "Beginner", "min": 0.0, "max": 2.5},
    {"name": "Intermediate", "min": 2.5, "max": 4.0},
    {"name": "Advanced", "min": 4.0, "max": 7.0},
]
OPEN_DIVISION = "Open"


@dataclass(frozen=True)
class Player:
    id: int
    name: str
    level: float
    confidence: str = "fairly"


@dataclass
class Match:
    court: str
    home: tuple[Player, Player]
    away: tuple[Player, Player]

    @property
    def balance(self) -> float:
        """Absolute strength gap between the two pairs. 0 is perfectly even."""
        return abs(sum(p.level for p in self.home) - sum(p.level for p in self.away))

    def pairs(self) -> list[frozenset[int]]:
        return [frozenset(p.id for p in self.home), frozenset(p.id for p in self.away)]


@dataclass
class Round:
    number: int
    matches: list[Match]
    resting: list[Player] = field(default_factory=list)


# ------------------------------------------------------------------ seeding

def effective_level(level: float, confidence: str, field_median: float) -> float:
    trust = CONFIDENCE.get(confidence, CONFIDENCE["fairly"])[1]
    return round(trust * level + (1 - trust) * field_median, 2)


def seed(players: list[Player]) -> list[Player]:
    """Replace each self-rating with a confidence-weighted one; strongest first."""
    if not players:
        return []
    med = median(p.level for p in players)
    seeded = [
        Player(p.id, p.name, effective_level(p.level, p.confidence, med), p.confidence)
        for p in players
    ]
    return sorted(seeded, key=lambda p: (-p.level, p.name.lower()))


# ---------------------------------------------------------------- divisions

def assign_division(level: float, divisions: list[dict]) -> str:
    """Name of the division whose [min, max) range holds the level. The last
    division's upper bound is inclusive so 7.00 lands somewhere."""
    if not divisions:
        return OPEN_DIVISION
    for i, d in enumerate(divisions):
        last = i == len(divisions) - 1
        if d["min"] <= level < d["max"] or (last and level == d["max"]):
            return d["name"]
    # outside every range: nearest edge
    return min(divisions, key=lambda d: min(abs(level - d["min"]), abs(level - d["max"])))["name"]


def allocate_courts(counts: dict[str, int], courts: list[str]) -> dict[str, list[str]]:
    """Split the event's courts between divisions in proportion to player
    numbers. Every division with a full court (4+) gets at least one; a division
    with fewer than four players gets none."""
    eligible = {name: n for name, n in counts.items() if n >= 4}
    out: dict[str, list[str]] = {name: [] for name in counts}
    if not eligible or not courts:
        return out
    by_size = sorted(eligible, key=lambda n: -eligible[n])
    share = {name: 0 for name in eligible}
    # one each for as many as the courts allow, biggest first
    for name in by_size[: len(courts)]:
        share[name] = 1
    spare = len(courts) - sum(share.values())
    total = sum(eligible.values())
    cap = {name: max(1, n // 4) for name, n in eligible.items()}
    while spare > 0:
        # whoever is furthest below their proportional share and can still fill a court
        candidates = [n for n in by_size if share[n] < cap[n]]
        if not candidates:
            break
        pick = max(candidates, key=lambda n: eligible[n] / total * len(courts) - share[n])
        share[pick] += 1
        spare -= 1
    it = iter(courts)
    for name in by_size:
        out[name] = [next(it) for _ in range(share[name])]
    return out


# --------------------------------------------------------------- americano

def _partners_for_offset(players: list[Player], k: int) -> list[tuple[Player, Player]]:
    """Circle-method pairing: fix the first player, rotate the rest by k."""
    n = len(players)
    fixed, ring = players[0], players[1:]
    ring = ring[k:] + ring[:k]
    row = [fixed] + ring
    return [(row[i], row[n - 1 - i]) for i in range(n // 2)]


def _min_repeat_matching(players: list[Player], played: Counter) -> tuple[int, list[tuple[Player, Player]]]:
    """Exact minimum-cost perfect matching where cost = times a pair has
    already partnered. Bitmask DP; a round's active field is at most a few
    courts' worth of players so this is instant."""
    n = len(players)
    cost = [[played[frozenset((players[i].id, players[j].id))] for j in range(n)] for i in range(n)]
    full = (1 << n) - 1
    # mask -> (cost, i, j): cheapest way to pair up everyone in `mask`, last pair added (i, j)
    best: dict[int, tuple[int, int, int]] = {0: (0, -1, -1)}
    for mask in range(full):
        if mask not in best:
            continue
        base = best[mask][0]
        i = next(b for b in range(n) if not mask & (1 << b))  # always pair the lowest free player
        for j in range(i + 1, n):
            if mask & (1 << j):
                continue
            nm = mask | (1 << i) | (1 << j)
            c = base + cost[i][j]
            if nm not in best or c < best[nm][0]:
                best[nm] = (c, i, j)
    pairs: list[tuple[Player, Player]] = []
    mask = full
    while mask:
        _, i, j = best[mask]
        pairs.append((players[i], players[j]))
        mask &= ~((1 << i) | (1 << j))
    return best[full][0], pairs


def _best_pairs(players: list[Player], round_index: int, played: Counter) -> list[tuple[Player, Player]]:
    """Partners for this round. With a stable field the circle method already
    gives everyone a fresh partner, so it's used whenever it is repeat-free;
    it keeps the rotation legible. After a withdrawal it may not be; then an
    exact search finds the pairing with the fewest repeated partnerships."""
    n = len(players)
    if n % 2:
        raise ValueError("even number of players required")
    if n == 2:
        return _partners_for_offset(players, 0)
    circle = _partners_for_offset(players, round_index % (n - 1))
    if sum(played[frozenset((a.id, b.id))] for a, b in circle) == 0:
        return circle
    if n <= 16:
        return _min_repeat_matching(players, played)[1]
    best, best_cost = circle, None
    for step in range(n - 1):
        pairs = _partners_for_offset(players, (round_index + step) % (n - 1))
        cost = sum(played[frozenset((a.id, b.id))] for a, b in pairs)
        if best_cost is None or cost < best_cost:
            best, best_cost = pairs, cost
    return best


def _resting(seeded: list[Player], count: int, rests: Counter, round_index: int) -> list[Player]:
    """Who sits out: fewest rests so far first, then cycling through the
    seeding from the bottom so a fresh field still rotates evenly."""
    if count <= 0:
        return []
    n = len(seeded)
    order = sorted(range(n), key=lambda i: (rests[seeded[i].id], -((i + round_index * count) % n)))
    return [seeded[i] for i in order[:count]]


def generate_americano(
    players: list[Player],
    courts: list[str],
    rounds: int,
    prior: list[Round] | None = None,
) -> list[Round]:
    """Rounds len(prior)+1 … rounds for `players` on `courts`.

    `prior` is the rounds already played (the caller keeps them verbatim). Their
    partnerships and rests are honoured when drawing the new rounds, so a late
    withdrawal only redraws what hasn't happened yet.
    """
    if not courts:
        raise ValueError("at least one court")
    seeded = seed(players)
    if len(seeded) < 4:
        raise ValueError("need at least four players")

    prior = prior or []
    played: Counter = Counter()
    rests: Counter = Counter()
    for rd in prior:
        for m in rd.matches:
            played.update(m.pairs())
        rests.update(p.id for p in rd.resting)

    capacity = len(courts) * 4
    out: list[Round] = []
    for r in range(len(prior), rounds):
        playing_n = min(len(seeded) - len(seeded) % 4, capacity)
        rest = _resting(seeded, len(seeded) - playing_n, rests, r)
        rests.update(p.id for p in rest)
        rest_ids = {p.id for p in rest}
        active = [p for p in seeded if p.id not in rest_ids]

        pairs = _best_pairs(active, r, played)
        played.update(frozenset((a.id, b.id)) for a, b in pairs)
        # Rank pairs by combined strength, then face neighbours: 1v2, 3v4 …
        pairs.sort(key=lambda pr: -(pr[0].level + pr[1].level))
        matches = [
            Match(court=courts[i // 2], home=pairs[i], away=pairs[i + 1])
            for i in range(0, len(pairs) - 1, 2)
        ]
        out.append(Round(number=r + 1, matches=matches, resting=rest))
    return out


# ------------------------------------------------------------ serialisation

def _p(pl: Player) -> dict:
    return {"id": pl.id, "name": pl.name, "level": pl.level}


def rounds_to_dict(rounds: list[Round]) -> list[dict]:
    return [
        {
            "number": rd.number,
            "matches": [
                {
                    "court": m.court,
                    "home": [_p(x) for x in m.home],
                    "away": [_p(x) for x in m.away],
                    "balance": round(m.balance, 2),
                }
                for m in rd.matches
            ],
            "resting": [_p(x) for x in rd.resting],
        }
        for rd in rounds
    ]


def rounds_from_dict(data: list[dict]) -> list[Round]:
    def pl(d: dict) -> Player:
        return Player(d["id"], d["name"], d["level"])

    return [
        Round(
            number=rd["number"],
            matches=[
                Match(
                    court=str(m["court"]),
                    home=(pl(m["home"][0]), pl(m["home"][1])),
                    away=(pl(m["away"][0]), pl(m["away"][1])),
                )
                for m in rd["matches"]
            ],
            resting=[pl(x) for x in rd["resting"]],
        )
        for rd in data
    ]


def standings(divisions: list[dict], scores: dict[tuple[str, int, str], tuple[int, int]]) -> list[dict]:
    """Americano table per division. A pair's points go to both its players.
    `scores` maps (division, round, court) -> (home points, away points).
    Sorted by points, then points difference, then name."""
    out = []
    for d in divisions:
        rows: dict[int, dict] = {}
        def row(p: dict) -> dict:
            return rows.setdefault(p["id"], {"id": p["id"], "name": p["name"], "points": 0, "against": 0, "played": 0, "wins": 0})
        for rd in d["rounds"]:
            for m in rd["matches"]:
                for p in m["home"] + m["away"]:
                    row(p)
                sc = scores.get((d["name"], rd["number"], str(m["court"])))
                if sc is None:
                    continue
                home, away = sc
                for p in m["home"]:
                    r = row(p); r["points"] += home; r["against"] += away; r["played"] += 1; r["wins"] += home > away
                for p in m["away"]:
                    r = row(p); r["points"] += away; r["against"] += home; r["played"] += 1; r["wins"] += away > home
            for p in rd["resting"]:
                row(p)
        table = sorted(rows.values(), key=lambda r: (-r["points"], -(r["points"] - r["against"]), -r["wins"], r["name"].lower()))
        for i, r in enumerate(table):
            r["rank"] = i + 1
            r["diff"] = r["points"] - r["against"]
        out.append({"name": d["name"], "table": table})
    return out


def matches_per_player(rounds: list[dict]) -> Counter:
    c: Counter = Counter()
    for rd in rounds:
        for m in rd["matches"]:
            c.update(p["id"] for p in m["home"] + m["away"])
    return c
