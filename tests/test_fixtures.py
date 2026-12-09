from collections import Counter
from itertools import combinations

import pytest

from app.fixtures import (
    DEFAULT_DIVISIONS,
    Player,
    allocate_courts,
    assign_division,
    generate_americano,
    rounds_from_dict,
    rounds_to_dict,
    seed,
)


def players(n: int, start: int = 0) -> list[Player]:
    return [Player(start + i, f"P{start + i}", round(0.5 + (i * 6.5 / max(n - 1, 1)), 2), "certain") for i in range(n)]


def test_every_player_gets_a_new_partner_each_round():
    rounds = generate_americano(players(8), courts=["3", "5"], rounds=7)
    seen = Counter()
    for rd in rounds:
        for m in rd.matches:
            seen.update(m.pairs())
    assert max(seen.values()) == 1
    # 7 rounds × 4 pairs = 28 = C(8,2): everyone partnered everyone exactly once
    assert len(seen) == len(list(combinations(range(8), 2)))
    assert {m.court for rd in rounds for m in rd.matches} == {"3", "5"}


def test_rest_rotates_fairly_with_uneven_field():
    rounds = generate_americano(players(10), courts=["1", "2"], rounds=5)
    rests = Counter(p.id for rd in rounds for p in rd.resting)
    assert all(len(rd.resting) == 2 for rd in rounds)
    assert max(rests.values()) - min(rests.values()) <= 1


def test_courts_cap_the_field():
    rounds = generate_americano(players(16), courts=["1", "2"], rounds=1)
    assert len(rounds[0].matches) == 2
    assert len(rounds[0].resting) == 8


@pytest.mark.parametrize("drop", [0, 4, 9])
def test_redraw_keeps_prior_rounds_and_avoids_repeat_partners(drop):
    field = players(10)
    full = generate_americano(field, ["1", "2"], rounds=5)
    prior = rounds_from_dict(rounds_to_dict(full[:2]))  # two rounds played, as the app stores them
    remaining = [p for p in field if p.id != drop]  # one withdrawal, now 9 → 8 play, 1 rests
    redrawn = generate_americano(remaining, ["1", "2"], rounds=5, prior=prior)
    assert [rd.number for rd in redrawn] == [3, 4, 5]
    seen = Counter()
    for rd in prior + redrawn:
        for m in rd.matches:
            seen.update(m.pairs())
    assert max(seen.values()) == 1  # still no repeated partnership across all five rounds
    assert all(drop not in {p.id for m in rd.matches for p in m.home + m.away} for rd in redrawn)


def test_confidence_pulls_toward_median():
    field = [Player(1, "a", 7, "guessing"), Player(2, "b", 3, "certain"), Player(3, "c", 3, "certain")]
    seeded = {p.id: p.level for p in seed(field)}
    assert seeded[1] == 5.0  # 0.5*7 + 0.5*3
    assert seeded[2] == 3.0


def test_rejects_small_fields():
    with pytest.raises(ValueError):
        generate_americano(players(3), courts=["1"], rounds=1)
    with pytest.raises(ValueError):
        generate_americano(players(4), courts=[], rounds=1)


def test_division_assignment():
    assert assign_division(1.2, DEFAULT_DIVISIONS) == "Beginner"
    assert assign_division(2.5, DEFAULT_DIVISIONS) == "Intermediate"
    assert assign_division(7.0, DEFAULT_DIVISIONS) == "Advanced"
    assert assign_division(3.0, []) == "Open"


def test_court_allocation_is_proportional_and_capped():
    out = allocate_courts({"Beginner": 8, "Intermediate": 16, "Advanced": 3}, ["1", "2", "3", "4", "5", "6"])
    assert out["Advanced"] == []                      # fewer than four players
    assert len(out["Beginner"]) == 2 and len(out["Intermediate"]) == 4
    assert sorted(out["Beginner"] + out["Intermediate"]) == ["1", "2", "3", "4", "5", "6"]
    tight = allocate_courts({"A": 4, "B": 4, "C": 4}, ["7"])
    assert sum(len(v) for v in tight.values()) == 1   # one court, biggest division wins it
