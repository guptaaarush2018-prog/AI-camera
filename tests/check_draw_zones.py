"""draw_zones stop-line logic, without a window: the pure functions only."""
import copy
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
sys.path.insert(0, str(root / "tools"))
from aicam.demand import load_spillback
from draw_zones import add_stop_line, add_stop_point, merge_config, render

cfg = json.loads((root / "config" / "int-04.example.json").read_text())

# two clicks, a third is rejected, identical points are rejected
p = add_stop_point([], (10.2, 20))
p = add_stop_point(p, (300, 20))
assert p == [(10, 20), (300, 20)]
for bad in (lambda: add_stop_point(p, (5, 5)), lambda: add_stop_point([(1, 1)], (1, 1))):
    try:
        bad()
        raise AssertionError("should have raised")
    except ValueError:
        pass

# existing limit_m kept, other sections untouched, round-trips through the real loader
out = add_stop_line(cfg, "e", (100, 600), (900, 610))
assert out["spillback"]["e"]["limit_m"] == 80
assert out["spillback"]["e"]["stop_line"] == [[100, 600], [900, 610]]
assert out["spillback"]["n"] == cfg["spillback"]["n"]
assert {k: v for k, v in out.items() if k != "spillback"} == {k: v for k, v in cfg.items() if k != "spillback"}
assert cfg["spillback"]["e"]["stop_line"] == [[640, 690], [1280, 690]]   # input not mutated
sb = load_spillback(out)
assert sb["e"].stop_line == ((100.0, 600.0), (900.0, 610.0)) and sb["e"].limit_m == 80.0

# a new approach needs limit_m; a given one replaces the old; bad input rejected
fresh = {"zones": cfg["zones"]}
for args in (("e", (1, 1), (2, 2)), ("e", (1, 1), (1, 1), 50), ("zz", (1, 1), (2, 2), 50),
             ("e", (1, 1), (2, 2), 0), ("e", (1, 1), (2, 2), True)):
    try:
        add_stop_line(fresh, *args)
        raise AssertionError(f"should have raised: {args}")
    except ValueError:
        pass
new = add_stop_line(fresh, "e", (1, 1), (2, 2), 55)
assert load_spillback(new)["e"].limit_m == 55.0
assert add_stop_line(out, "e", (1, 1), (2, 2), 70)["spillback"]["e"]["limit_m"] == 70.0

# merge keeps the old file's other sections and untouched spillback, replaces zones
drawn = {"site": "X", "frame_size": [1280, 720], "pcu": {}, "zones": cfg["zones"][:1],
         "spillback": {"e": out["spillback"]["e"]}}
m = merge_config(drawn, copy.deepcopy(cfg))
assert m["timing"] == cfg["timing"] and m["neighbours"] == cfg["neighbours"]
assert m["spillback"]["n"] == cfg["spillback"]["n"] and m["spillback"]["e"]["stop_line"] == [[100, 600], [900, 610]]
assert m["zones"] == cfg["zones"][:1] and m["site"] == "X"
assert merge_config(drawn, None)["spillback"] == drawn["spillback"]

# render draws stop lines (and skips the _comment entry) without error
import numpy as np
img = np.zeros((720, 1280, 3), dtype=np.uint8)
r = render(img, [], [], cfg["spillback"], "line")
assert r.shape == img.shape and r.any()
print("ok: draw_zones stop-line logic")
