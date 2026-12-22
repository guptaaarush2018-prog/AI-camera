"""Advisory checks: local split, neighbour platoon, stale data, clamps, bad input."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.advisory import ApproachDemand, GreenLimits, advise
from aicam.mqtt import build_message, encode
from aicam.neighbours import Link, NeighbourState, expected_arrivals

T0 = 1753180800.0
LIM = {"n": GreenLimits(10, 60), "e": GreenLimits(10, 60)}
D = {"n": ApproachDemand(clearance_s=10.0, rate_per_min=6.0),
     "e": ApproachDemand(clearance_s=10.0, rate_per_min=6.0)}


def total(rec):
    return round(sum(rec.green.values()), 6)


# local only: no neighbour input, equal demand -> equal split, sums to the cycle
rec = advise(D, LIM, 90)
assert rec.source == "local" and "no neighbour" in rec.reason, rec
assert rec.green == {"n": 45.0, "e": 45.0}, rec.green
assert advise(D, LIM, 90, neighbour_arrivals={}).source == "local"
# intergreen comes off the top; the greens fill what is left
rec = advise(D, LIM, 90, intergreen_s=10)
assert rec.green == {"n": 40.0, "e": 40.0} and total(rec) == 80, rec.green
print("ok: local-only split", rec.green)

# a neighbour platoon raises one approach
st = NeighbourState(clock=lambda: T0 + 1)
links = [Link("INT-03", "e", "n", 1.0)]
assert st.ingest(encode(build_message("INT-03", T0, 1, {"e": {"q": 8, "r": 30.0, "c": 18.0}})))
arr = expected_arrivals(st, links)
rec = advise(D, LIM, 90, neighbour_arrivals=arr, neighbours_at=T0 + 1, now=T0 + 1.5)
assert rec.source == "coordinated" and "raised n" in rec.reason, rec
assert rec.green["n"] > rec.green["e"] and total(rec) == 90, rec.green
print("ok: neighbour platoon raises n", rec.green, rec.reason)

# a neighbour rate below ours changes nothing but is still coordinated
rec2 = advise(D, LIM, 90, neighbour_arrivals={"n": 1.0}, neighbours_at=T0, now=T0)
assert rec2.source == "coordinated" and rec2.green == {"n": 45.0, "e": 45.0}, rec2

# stale: by timestamps passed in, and by NeighbourState's own cutoff
rec = advise(D, LIM, 90, neighbour_arrivals=arr, neighbours_at=T0 + 1, now=T0 + 10)
assert rec.source == "local" and "ignored" in rec.reason and rec.green["n"] == 45.0, rec
late = NeighbourState(clock=lambda: T0 + 10)
assert late.ingest(encode(build_message("INT-03", T0, 1, {"e": {"q": 8, "r": 30.0, "c": 18.0}})))
assert expected_arrivals(late, links) == {}
assert advise(D, LIM, 90, neighbour_arrivals=expected_arrivals(late, links)).source == "local"
print("ok: stale neighbour ignored ->", rec.reason)

# clamps hold and the total stays exact
lim = {"n": GreenLimits(15, 30), "e": GreenLimits(20, 70), "w": GreenLimits(10, 70)}
d = {"n": ApproachDemand(60, 30), "e": ApproachDemand(0, 0), "w": ApproachDemand(5, 3)}
rec = advise(d, lim, 100)
assert rec.green["n"] == 30.0 and rec.green["e"] >= 20.0, rec.green
assert all(lim[a].min_green <= g <= lim[a].max_green for a, g in rec.green.items())
assert total(rec) == 100, rec.green
# no demand anywhere: even split within bounds
rec = advise({a: ApproachDemand(0, 0) for a in lim}, lim, 75)
assert total(rec) == 75 and "evenly" in rec.reason, rec
assert all(lim[a].min_green <= g <= lim[a].max_green for a, g in rec.green.items())
# awkward numbers still sum to the cycle to 0.1 s
rec = advise({"a": ApproachDemand(7, 1), "b": ApproachDemand(3, 2), "c": ApproachDemand(1, 5)},
             {k: GreenLimits(5, 80) for k in "abc"}, 97.3)
assert total(rec) == 97.3, rec.green
print("ok: clamps hold, totals exact", rec.green)


def rejects(word, *a, **kw):
    try:
        advise(*a, **kw)
    except ValueError as e:
        assert word in str(e), (word, str(e))
        return
    raise AssertionError(f"accepted bad input ({word})")


rejects("no approaches", {}, {}, 90)
rejects("do not match", D, {"n": LIM["n"]}, 90)
rejects("cycle_s", D, LIM, 0)
rejects("cycle_s", D, LIM, float("nan"))
rejects("leaves no green", D, LIM, 90, intergreen_s=90)
rejects("over max_green", D, {"n": GreenLimits(50, 40), "e": LIM["e"]}, 90)
rejects("minimum greens", D, LIM, 15)
rejects("maximum greens", D, LIM, 200)
rejects("clearance_s", {**D, "n": ApproachDemand(-1, 0)}, LIM, 90)
rejects("rate_per_min", {**D, "n": ApproachDemand(0, True)}, LIM, 90)
rejects("unknown approaches", D, LIM, 90, neighbour_arrivals={"s": 5.0})
rejects("neighbour_arrivals", D, LIM, 90, neighbour_arrivals={"n": -2.0})
rejects("neither", D, LIM, 90, neighbour_arrivals={"n": 5.0}, now=T0)
print("ok: bad input raises")
