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


# accumulated delay weights the split
# zero delay, given or not, is the unweighted split, to the tenth of a second
for dd, lims, cyc in ((D, LIM, 90), (d, lim, 100)):
    zero = {a: ApproachDemand(x.clearance_s, x.rate_per_min, 0.0) for a, x in dd.items()}
    r0, r1 = advise(dd, lims, cyc), advise(zero, lims, cyc)
    assert r0.green == r1.green and r0.reason == r1.reason, (r0, r1)
    assert set(r1.weight.values()) == {1.0}, r1.weight
assert advise(D, LIM, 90).green == {"n": 45.0, "e": 45.0}
# equal need, n has waited longer -> n gets more, total exact
rec = advise({"n": ApproachDemand(10.0, 6.0, delay_s=120.0), "e": D["e"]}, LIM, 90)
assert rec.green["n"] > rec.green["e"] and total(rec) == 90, rec.green
assert rec.weight == {"n": 3.0, "e": 1.0} and "most on n" in rec.reason, rec
# equal delay on both cancels out
rec = advise({a: ApproachDemand(10.0, 6.0, 90.0) for a in "ne"}, LIM, 90)
assert rec.green == {"n": 45.0, "e": 45.0}, rec.green
# the 6.3 example: minor road, 2 cars waiting 90 s each, beats a main road of
# 10 cars that just arrived
minor = ApproachDemand(2 + 2 * 2.0, 0.0, delay_s=180.0)
main = ApproachDemand(2 + 10 * 2.0, 0.0, delay_s=0.0)
rec = advise({"n": minor, "e": main}, {a: GreenLimits(5, 80) for a in "ne"}, 60)
unweighted = advise({"n": ApproachDemand(6.0, 0.0), "e": main},
                    {a: GreenLimits(5, 80) for a in "ne"}, 60)
assert unweighted.green["n"] < unweighted.green["e"], unweighted.green
assert rec.green["n"] > rec.green["e"], rec.green
# huge delay still leaves the others their minimums (n 15, e 20) ...
rec = advise({**d, "w": ApproachDemand(5, 3, delay_s=1e6)}, lim, 100)
assert rec.green == {"n": 15.0, "e": 20.0, "w": 65.0} and total(rec) == 100, rec.green
assert all(lim[a].min_green <= g <= lim[a].max_green for a, g in rec.green.items())
# ... and never passes max green (w capped at 40 here)
lim40 = {**lim, "w": GreenLimits(10, 40)}
rec = advise({**d, "w": ApproachDemand(5, 3, delay_s=1e6)}, lim40, 100)
assert rec.green["w"] == 40.0 and total(rec) == 100, rec.green
assert all(lim[a].min_green <= g <= lim[a].max_green for a, g in rec.green.items())
# delay with a coordinated platoon: both apply, the reason says both
rec = advise({"n": D["n"], "e": ApproachDemand(10.0, 6.0, 300.0)}, LIM, 90,
             neighbour_arrivals={"n": 30.0}, neighbours_at=T0, now=T0)
assert rec.source == "coordinated" and "raised n" in rec.reason and "most on e" in rec.reason
print("ok: delay weighting", rec.green, rec.reason)


# demand_from_monitor reads delay from a real DemandMonitor
from aicam.advisory import demand_from_monitor
from aicam.demand import DemandMonitor
from aicam.detection import Detection
from aicam.tracking import Tracker
from aicam.zones import Zone, ZoneMap

zm = ZoneMap([Zone("n1", "n", "through", ((0, 0), (100, 0), (100, 700), (0, 700))),
              Zone("e1", "e", "through", ((200, 0), (300, 0), (300, 700), (200, 700)))],
             (1280, 720))
mon, tk = DemandMonitor(zm), Tracker()
for i in range(300):                         # 10 s: one car waits on n, e is empty
    dets = [Detection("car", 0.9, 30, 370, 70, 400)]
    tk.update(dets, i / 30)
    mon.update(dets, i / 30)
dm = demand_from_monitor(mon, ["n", "e"])
assert abs(dm["n"].delay_s - 9.9) < 0.2 and dm["e"].delay_s == 0.0, dm
rec = advise(dm, LIM, 90)
assert rec.green["n"] > rec.green["e"] and rec.weight["n"] > 1, rec
print("ok: delay from DemandMonitor", {a: round(x.delay_s, 1) for a, x in dm.items()}, rec.green)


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
rejects("delay_s", {**D, "n": ApproachDemand(0, 0, -5.0)}, LIM, 90)
rejects("delay_scale_s", D, LIM, 90, delay_scale_s=0)
rejects("unknown approaches", D, LIM, 90, neighbour_arrivals={"s": 5.0})
rejects("neighbour_arrivals", D, LIM, 90, neighbour_arrivals={"n": -2.0})
rejects("neither", D, LIM, 90, neighbour_arrivals={"n": 5.0}, now=T0)
print("ok: bad input raises")
