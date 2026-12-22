"""Signal timing config checks: load the example, reject bad input, feed advise()."""
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.advisory import ApproachDemand, GreenLimits, advise, load_timing
from aicam.zones import ZoneMap

path = Path(__file__).resolve().parent.parent / "config" / "int-04.example.json"
cfg = json.loads(path.read_text())

t = load_timing(cfg)
assert t.cycle_s == 90 and t.intergreen_s == 8
assert t.limits == {"e": GreenLimits(10, 60), "n": GreenLimits(10, 50)}
ZoneMap.from_file(path)  # zone loading ignores the new section
print("ok: example config loads timing")

assert load_timing({k: v for k, v in cfg.items() if k != "timing"}) is None
print("ok: missing section means None")


def rejects(mutate, word):
    c = copy.deepcopy(cfg)
    mutate(c)
    try:
        load_timing(c)
    except ValueError as e:
        assert word in str(e), (word, str(e))
        return
    raise AssertionError(f"accepted bad config ({word})")


A = lambda c: c["timing"]["approaches"]
rejects(lambda c: A(c).pop("n"), "missing ['n']")
rejects(lambda c: A(c).update(s={"min_green": 5, "max_green": 20}), "no zone for ['s']")
rejects(lambda c: A(c)["e"].update(min_green=70), "over max_green")
rejects(lambda c: A(c)["e"].update(min_green=-1), "min_green")
rejects(lambda c: A(c)["e"].update(max_green=-1), "max_green")
rejects(lambda c: A(c)["e"].pop("max_green"), "required")
rejects(lambda c: A(c)["e"].update(min_green="ten"), "min_green")
rejects(lambda c: A(c)["e"].update(min_green=True), "min_green")
rejects(lambda c: c["timing"].update(cycle_s=0), "cycle_s")
rejects(lambda c: c["timing"].pop("cycle_s"), "required")
rejects(lambda c: c["timing"].update(intergreen_s=-2), "intergreen_s")
rejects(lambda c: c["timing"].update(intergreen_s=90), "no green")
rejects(lambda c: c["timing"].update(cycle_s=25), "over the 25")  # 10 + 10 + 8 > 25
rejects(lambda c: A(c)["e"].update(max_green=30) or A(c)["n"].update(max_green=30),
        "under the 90")  # 30 + 30 + 8 < 90
rejects(lambda c: A(c)["e"].update(max_green=85), "longer than the 90")  # 85 + 8 > 90
rejects(lambda c: c["timing"].update(approaches={}), "non-empty")
rejects(lambda c: A(c).update(e=[]), "must be an object")
rejects(lambda c: c.update(timing=[]), "object")
print("ok: bad timing raises")

# Maximums plus intergreen exactly equal to the cycle is a valid, if rigid, timing.
c = copy.deepcopy(cfg)
A(c)["e"]["max_green"] = 42
A(c)["n"]["max_green"] = 40   # 42 + 40 + 8 == 90
assert load_timing(c) is not None
print("ok: max greens that exactly fill the cycle load")

# advise() fed straight from the loaded timing
D = {"e": ApproachDemand(20, 10), "n": ApproachDemand(10, 5)}
r = advise(D, t.limits, t.cycle_s, intergreen_s=t.intergreen_s)
assert abs(sum(r.green.values()) - (t.cycle_s - t.intergreen_s)) < 1e-6
assert all(t.limits[a].min_green <= g <= t.limits[a].max_green for a, g in r.green.items())
assert r.source == "local" and r.green["e"] > r.green["n"]
print("ok: advise() runs from loaded timing", r.green)
