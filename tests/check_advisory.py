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


# Spillback override (ARCHITECTURE.md 6.3): queue length is an interrupt.
base = advise(D, LIM, 90)
# No queue data, or queue data with no limit, or a queue under the line: unchanged.
Dq = {"n": D["n"], "e": ApproachDemand(10.0, 6.0, queue_m=55.0)}
for rec in (advise(Dq, LIM, 90), advise(D, LIM, 90, spillback_m={"e": 60.0}),
            advise({**Dq, "e": ApproachDemand(10.0, 6.0, queue_m=40.0)}, LIM, 90,
                   spillback_m={"e": 60.0})):
    assert rec.green == base.green and rec.reason == base.reason and rec.override == [], rec
print("ok: no override without a queue past the line", base.green)

# A queue at 55 of 60 m takes its max green, ahead of an equal weighted share.
rec = advise(Dq, LIM, 90, spillback_m={"e": 60.0})
assert rec.override == ["e"] and rec.green == {"n": 30.0, "e": 60.0}, rec
assert "spillback override on e (queue 55 m of 60 m)" in rec.reason, rec.reason
assert rec.as_dict()["override"] == ["e"]
# ...even against a starved, heavily weighted other approach: an interrupt, not a score.
rec = advise({"n": ApproachDemand(30.0, 12.0, 600.0), "e": Dq["e"]}, LIM, 90,
             spillback_m={"e": 60.0})
assert rec.green == {"n": 30.0, "e": 60.0}, rec.green
print("ok: spillback queue overrides the weighted split", rec.green, rec.reason)

# Others keep their minimum: a short cycle caps the override below max green.
rec = advise(Dq, LIM, 50, spillback_m={"e": 60.0})
assert rec.green == {"n": 10.0, "e": 40.0}, rec.green
# A low max green caps it from above; the others absorb the rest.
rec = advise(Dq, {"n": GreenLimits(10, 60), "e": GreenLimits(10, 25)}, 80,
             spillback_m={"e": 60.0})
assert rec.green == {"n": 55.0, "e": 25.0}, rec.green
print("ok: override clamped by others' min and its own max", rec.green)

# Two overriding approaches share by how full their storage is; the third
# keeps its minimum, and the weighted split still covers it.
L3 = {a: GreenLimits(10, 60) for a in "nes"}
D3 = {"n": ApproachDemand(10.0, 6.0, queue_m=100.0), "e": ApproachDemand(10.0, 6.0, queue_m=48.0),
      "s": ApproachDemand(20.0, 20.0, 300.0)}
rec = advise(D3, L3, 100, intergreen_s=10, spillback_m={"n": 100.0, "e": 60.0})
assert rec.override == ["e", "n"], rec.override
assert rec.green["s"] == 10.0 and total(rec) == 90, rec.green
assert abs(rec.green["n"] - 80 * 1.0 / 1.8) < 0.11 and abs(rec.green["e"] - 80 * 0.8 / 1.8) < 0.11, rec.green
print("ok: two overrides split by storage fill", rec.green)

# Totals and clamps hold over a sweep of awkward inputs.
for cyc in (40, 57.3, 90, 133.7, 170):
    for q in (0.0, 47.9, 48.0, 75.0, 500.0):
        for ig in (0, 7.5):
            if cyc - ig < 30 or cyc - ig > 180:
                continue
            D4 = {"n": ApproachDemand(10.0, 6.0, queue_m=q), "e": ApproachDemand(3.0, 1.0, 90.0, q / 2),
                  "s": ApproachDemand(0.0, 0.0)}
            r = advise(D4, L3, cyc, intergreen_s=ig, spillback_m={"n": 60.0, "e": 30.0})
            assert abs(total(r) - (cyc - ig)) < 1e-6, (cyc, q, ig, r.green)
            assert all(9.999 <= g <= 60.001 for g in r.green.values()), r.green
print("ok: totals exact and clamps hold under override")

# demand_from_monitor fills queue_m when the monitor can measure it.
from aicam.homography import Homography
H = Homography.from_points([(0, 0), (1000, 0), (1000, 1000), (0, 1000)],
                           [(0, 100), (100, 100), (100, 0), (0, 0)])
mon2 = DemandMonitor(zm, homography=H, stop_lines={"n": ((0, 700), (100, 700))})
mon2.update([Detection("car", 0.9, 30, 120, 70, 150)], 0.0)    # ground at y=150: 55 m back
dm = demand_from_monitor(mon2, ["n", "e"])
assert abs(dm["n"].queue_m - 55.0) < 1e-6 and dm["e"].queue_m is None, dm
rec = advise(dm, LIM, 90, spillback_m={"n": 60.0})
assert rec.override == ["n"] and rec.green["n"] == 60.0, rec
print("ok: queue_m from DemandMonitor triggers the override", rec.green)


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
rejects("queue_m", {**D, "n": ApproachDemand(0, 0, 0, -1.0)}, LIM, 90, spillback_m={"n": 60})
rejects("queue_m", {**D, "n": ApproachDemand(0, 0, 0, float("inf"))}, LIM, 90)
rejects("spillback_m[n]", D, LIM, 90, spillback_m={"n": 0})
rejects("spillback_m[n]", D, LIM, 90, spillback_m={"n": -10})
rejects("unknown approach", D, LIM, 90, spillback_m={"s": 60})
rejects("override_at", D, LIM, 90, override_at=0)
rejects("override_at", D, LIM, 90, override_at=1.5)
print("ok: bad input raises")

# Three or more approaches: the greens still fill the cycle when the busy ones
# hit their max (the old fix-and-repeat split could stop 42 s short here).
L3 = {"a": GreenLimits(10, 40), "b": GreenLimits(10, 30), "c": GreenLimits(10, 20)}
D3 = {"a": ApproachDemand(0.0, 0.0), "b": ApproachDemand(0.1, 0.0),
      "c": ApproachDemand(60.0, 0.0)}
rec = advise(D3, L3, 82)
assert total(rec) == 82 and rec.green == {"a": 32.0, "b": 30.0, "c": 20.0}, rec.green
L4 = {a: GreenLimits(10, 40 if a in "ab" else 20) for a in "abcd"}
D4 = {a: ApproachDemand(1.0 if a in "ab" else 100.0, 0.0) for a in "abcd"}
rec = advise(D4, L4, 100)
assert total(rec) == 100 and rec.green == {"a": 30.0, "b": 30.0, "c": 20.0, "d": 20.0}, rec.green
print("ok: split fills the cycle with three or four approaches", rec.green)

# Downstream hold: the neighbour queue that e's green feeds is near its storage.
# n may take up to 80 s here, so all of e's spare green has somewhere to go.
LH = {"n": GreenLimits(10, 80), "e": GreenLimits(10, 60)}
base = advise(D, LH, 90)
rec = advise(D, LH, 90, downstream_fill={"e": 0.9}, neighbours_at=T0, now=T0 + 1)
assert rec.held == ["e"] and rec.source == "coordinated", rec
assert rec.green == {"n": 80.0, "e": 10.0} and total(rec) == 90, rec.green
assert "holding e (90% of storage)" in rec.reason, rec.reason
# below the threshold, or with no fill for the approach: the plain split
for fill in ({"e": 0.79}, {}, {"n": 0.0}):
    r = advise(D, LH, 90, downstream_fill=fill, neighbours_at=T0, now=T0)
    assert r.green == base.green and not r.held, (fill, r.green)
print("ok: full downstream queue holds e to min green", rec.green, rec.reason)

# stale: the same fill, 10 s old, changes nothing and the advice is local
rec = advise(D, LH, 90, downstream_fill={"e": 0.95}, neighbours_at=T0, now=T0 + 10)
assert rec.source == "local" and rec.green == base.green and not rec.held, rec
print("ok: stale downstream data ignored ->", rec.reason)

# A hold beats our own spillback override on the same approach.
Dq = {"n": D["n"], "e": ApproachDemand(10.0, 6.0, queue_m=70.0)}
assert advise(Dq, LH, 90, spillback_m={"e": 80}).override == ["e"]
rec = advise(Dq, LH, 90, spillback_m={"e": 80}, downstream_fill={"e": 1.0},
             neighbours_at=T0, now=T0)
assert rec.held == ["e"] and rec.override == [] and rec.green["e"] == 10.0, rec
# If the others' max greens cannot use the time, held approaches take the rest.
rec = advise(D, LIM, 90, downstream_fill={"e": 0.9}, neighbours_at=T0, now=T0)
assert rec.green == {"n": 60.0, "e": 30.0} and total(rec) == 90, rec.green
# Both held: nobody else can take the time, so they split it as usual.
rec = advise(D, LH, 90, downstream_fill={"e": 0.9, "n": 0.9}, neighbours_at=T0, now=T0)
assert rec.green == {"n": 45.0, "e": 45.0} and total(rec) == 90, rec.green
print("ok: hold beats override, and the greens still fill the cycle")

# Neighbours' delay `d` is not an input: changing it changes nothing.
from aicam.neighbours import Downstream, downstream_fill
DS = [Downstream("e", "INT-05", "e", 120.0)]
out = []
for d in (0.0, 5000.0):
    s = NeighbourState(clock=lambda: T0 + 1)
    s.ingest(encode(build_message("INT-05", T0, 1, {"e": {"q": 9, "r": 4.0, "c": 20.0,
                                                          "d": d, "m": 108.0}})))
    out.append(advise(D, LH, 90, downstream_fill=downstream_fill(s, DS),
                      neighbours_at=T0 + 1, now=T0 + 1).green)
assert out[0] == out[1] == {"n": 80.0, "e": 10.0}, out
rejects("unknown approaches", D, LIM, 90, downstream_fill={"s": 0.5})
rejects("downstream_fill", D, LIM, 90, downstream_fill={"e": -1.0})
rejects("both", D, LIM, 90, downstream_fill={"e": 0.5}, now=T0)
print("ok: neighbour delay has no effect; bad downstream input raises")

# Min and max both binding on different approaches (backlog item 17).
import itertools, random
def fits(g, lim, cyc):
    assert all(lim[a].min_green - 1e-6 <= g[a] <= lim[a].max_green + 1e-6 for a in g), g
    assert abs(sum(g.values()) - cyc) < 0.051, (g, cyc)

L3 = {"a": GreenLimits(10, 20), "b": GreenLimits(10, 60), "c": GreenLimits(10, 60)}
# a has huge need (pinned at max 20), c tiny (pinned at min 10), b takes the rest
d3 = {"a": ApproachDemand(60.0, 40.0), "b": ApproachDemand(20.0, 6.0), "c": ApproachDemand(1.0, 0.5)}
rec = advise(d3, L3, 90)
assert rec.green["a"] == 20.0 and rec.green["c"] >= 10.0, rec.green
fits(rec.green, L3, 90)
L4 = {"a": GreenLimits(10, 20), "b": GreenLimits(10, 25), "c": GreenLimits(10, 60), "d": GreenLimits(10, 60)}
d4 = {"a": ApproachDemand(60.0, 40.0), "b": ApproachDemand(50.0, 30.0),
      "c": ApproachDemand(8.0, 3.0), "d": ApproachDemand(1.0, 0.5)}
rec = advise(d4, L4, 100, intergreen_s=12)
assert rec.green["a"] == 20.0 and rec.green["b"] == 25.0, rec.green
fits(rec.green, L4, 88)
# Sweep: random limits and demand, every feasible case must stay in bounds and fill the cycle
rng = random.Random(17)
for _ in range(2000):
    n = rng.choice([3, 4])
    names = "abcd"[:n]
    lim = {}
    for a in names:
        lo = rng.choice([5, 10, 15]); lim[a] = GreenLimits(lo, lo + rng.choice([0, 5, 15, 40]))
    cyc = rng.uniform(sum(l.min_green for l in lim.values()), sum(l.max_green for l in lim.values()))
    dem = {a: ApproachDemand(rng.choice([0.0, 1.0, 10.0, 80.0]), rng.choice([0.0, 0.5, 6.0, 40.0]))
           for a in names}
    fits(advise(dem, lim, cyc).green, lim, cyc)
print("ok: min and max both binding: in bounds and filling the cycle (3 and 4 approaches, 2000 random cases)")
