"""Log-only advisory checks: interval on source time, line format, off switches."""
import copy
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.advisory import load_timing
from aicam.advisory_log import AdvisoryLogger, make_advisory_logger
from aicam.detection import Frame

path = Path(__file__).resolve().parent.parent / "config" / "int-04.example.json"
cfg = json.loads(path.read_text())


class FakeMonitor:
    """DemandMonitor's read side, with numbers set by hand."""

    def __init__(self, start: float = 1000.0):
        self.start = start
        self.clear = {"e": 20.0, "n": 10.0}
        self.rates = {"e": 10.0, "n": 5.0}
        self.queue = {"e": None, "n": None}

    def clearance_seconds(self, a): return self.clear[a]
    def rate(self, a): return self.rates[a]
    def delay(self, a): return 0.0
    def queue_m(self, a): return self.queue[a]


def run(logger, times):
    for i, t in enumerate(times):
        logger(Frame(image=None, index=i, timestamp=t))


# Interval: frame timestamps are the clock. 10 fps from t=1000 for 35 s.
mon = FakeMonitor()
out = io.StringIO()
log = make_advisory_logger(cfg, mon, ["e", "n"], every_s=10, out=out)
assert isinstance(log, AdvisoryLogger)
run(log, [1000 + i / 10 for i in range(351)])
lines = out.getvalue().splitlines()
assert [l.split()[1] for l in lines] == ["t=10.0s", "t=20.0s", "t=30.0s"], lines
print("ok: one line per interval of source time")

# A stall skips missed intervals instead of logging a burst.
out2 = io.StringIO()
log2 = AdvisoryLogger(mon, ["e", "n"], load_timing(cfg), every_s=10, out=out2)
run(log2, [1000, 1005, 1047, 1049, 1050])
assert [l.split()[1] for l in out2.getvalue().splitlines()] == ["t=47.0s", "t=50.0s"], \
    out2.getvalue()
print("ok: a gap logs once, then resumes on the grid")

# Line format: source, cycle, greens summing to cycle minus intergreen, reason.
l = lines[0]
assert l.startswith("advice t=10.0s local cycle 90s: e "), l
greens = {p.split()[0]: float(p.split()[1].rstrip("s"))
          for p in l.split(": ", 1)[1].split(" (")[0].split(", ")}
assert set(greens) == {"e", "n"} and abs(sum(greens.values()) - 82) < 1e-6, greens
assert greens["e"] > greens["n"]
assert "(no neighbour links" in l and l.endswith(")")
print("ok: line format", l)

# The spillback limits from the config reach advise(): e at 70 of 80 m overrides.
mon.queue["e"] = 70.0
l = log.line(1100)
assert "spillback override on e" in l and " e 60.0s" in l, l
mon.queue["e"] = None
print("ok: spillback limits passed through")

# advise() refusing is logged, not raised.
mon.clear["e"] = -1
l = log.line(1100)
assert l.startswith("advice t=100.0s none: ") and "clearance_s" in l, l
mon.clear["e"] = 20.0
print("ok: a ValueError becomes a 'none' line")

# Off switches: no timing section, or an interval of 0.
assert make_advisory_logger({k: v for k, v in cfg.items() if k != "timing"},
                            mon, ["e", "n"]) is None
assert make_advisory_logger(cfg, mon, ["e", "n"], every_s=0) is None
bad = copy.deepcopy(cfg)
bad["timing"]["cycle_s"] = 0
try:
    make_advisory_logger(bad, mon, ["e", "n"])
    raise AssertionError("bad timing accepted")
except ValueError:
    pass
print("ok: no timing section or 0 s means no processor; bad timing raises")
