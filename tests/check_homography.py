"""Homography checks: known points round-trip within 1 cm. No camera needed."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.homography import Homography

# A 3.5 m x 10 m lane patch seen at an angle (far edge narrower, as in perspective).
PIX = [(500, 300), (780, 300), (1000, 700), (300, 700)]
GND = [(0, 10), (3.5, 10), (3.5, 0), (0, 0)]
H = Homography.from_points(PIX, GND)

for p, g in zip(PIX, GND):
    out = H.to_ground(p)
    assert abs(out[0] - g[0]) < 0.01 and abs(out[1] - g[1]) < 0.01, (p, g, out)
print("1. four reference points map to their ground points within 1 cm  OK")

for p in [(640, 500), (420, 350), (900, 650)]:
    back = H.to_pixel(H.to_ground(p))
    assert abs(back[0] - p[0]) < 0.01 and abs(back[1] - p[1]) < 0.01
print("2. interior pixels round-trip pixel->metres->pixel  OK")

assert abs(H.distance_m(PIX[3], PIX[2]) - 3.5) < 0.01
assert abs(H.distance_m(PIX[3], PIX[0]) - 10.0) < 0.01
print("3. distances along lane width (3.5 m) and length (10 m) correct  OK")

# Independent check: a point we can compute by hand lies at the lane's centre line.
mid = H.to_ground(((500 + 780) / 2, 300))
assert abs(mid[0] - 1.75) < 0.01 and abs(mid[1] - 10) < 0.01
print("4. midpoint of the far edge lands at (1.75, 10)  OK")

try:
    Homography.from_points([(0, 0), (1, 1), (2, 2), (5, 0)], GND)
    raise SystemExit("degenerate points should have raised")
except ValueError:
    print("5. collinear reference points rejected  OK")

cfg = {"homography": {"pixels": PIX, "metres": GND}}
assert abs(Homography.from_config(cfg).to_ground(PIX[1])[0] - 3.5) < 0.01
print("6. loads from a site config dict  OK")
print("\nAll homography checks passed.")
