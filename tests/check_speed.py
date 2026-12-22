"""Metric speed checks: tracker + homography + DemandMonitor. No camera needed.

Drives a synthetic car along the lane at a known speed in metres, renders each
ground position to pixels through the same homography, and checks the tracker
reads the speed back in m/s, whatever part of the image the car is in.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.demand import DemandMonitor
from aicam.detection import Detection
from aicam.homography import Homography
from aicam.tracking import Tracker
from aicam.zones import Zone, ZoneMap

FPS = 30.0
# Same 3.5 m x 10 m lane patch as check_homography / config/int-04.example.json.
PIX = [(500, 300), (780, 300), (1000, 700), (300, 700)]
GND = [(0, 10), (3.5, 10), (3.5, 0), (0, 0)]
H = Homography.from_points(PIX, GND)
LANE = ZoneMap([Zone("eb-through", "e", "through", tuple(PIX))], frame_size=(1280, 720))


def det_at(h, ground_m, w=40, hgt=30):
    """A car whose tyres are at `ground_m` (metres), as the camera would box it."""
    cx, by = h.to_pixel(ground_m)
    return Detection("car", 0.9, round(cx - w / 2), round(by - hgt),
                     round(cx + w / 2), round(by))


def drive(tracker, h, y0, v, frames, x=1.75, monitor=None):
    """Car at lane centre moving toward the camera at v m/s; last detection."""
    for i in range(frames):
        t = i / FPS
        d = det_at(h, (x, y0 - v * t))
        tracker.update([d], t)
        if monitor is not None:
            monitor.update([d], t)
    return d


# 1. Known speed, read back within 5%, near and far.
for y0, where in [(4.0, "near the stop line"), (9.5, "far up the lane")]:
    tr = Tracker(homography=H)
    d = drive(tr, H, y0, 5.0, 20)
    assert d.extra["speed_unit"] == "m/s"
    assert abs(d.extra["speed"] - 5.0) / 5.0 < 0.05, (where, d.extra["speed"])
print("1. 5 m/s car reads within 5% in m/s, near and far  OK")

# 2. Without a homography, the same motion stays in px/s and differs by position,
#    which is exactly why pixels cannot be reported as a speed.
px = []
for y0 in (4.0, 9.5):
    tr = Tracker()
    d = drive(tr, H, y0, 5.0, 20)
    assert d.extra["speed_unit"] == "px/s"
    px.append(d.extra["speed"])
assert px[0] > 1.5 * px[1], px
print(f"2. no homography: px/s kept ({px[0]:.0f} near vs {px[1]:.0f} far)  OK")

# 3. Calibrated on 1280x720, run at 640x360: scaled homography gives the same m/s.
small = Homography.from_points([(x / 2, y / 2) for x, y in PIX], GND)
scaled = H.scaled((1280, 720), (640, 360))
tr = Tracker(homography=scaled)
d = drive(tr, small, 6.0, 8.0, 20)  # small boxes, ~2 px/frame
assert abs(d.extra["speed"] - 8.0) / 8.0 < 0.05, d.extra["speed"]
print("3. homography scaled to display size keeps m/s  OK")

# 4. A stopped car is queued; a moving one is not (metric threshold).
tr, mon = Tracker(homography=H), DemandMonitor(LANE)
drive(tr, H, 3.0, 0.0, 15, monitor=mon)
assert mon.demand["eb-through"].queue == 1, mon.demand["eb-through"].queue
assert mon.demand["eb-through"].present == 1
tr, mon = Tracker(homography=H), DemandMonitor(LANE)
drive(tr, H, 8.0, 5.0, 15, monitor=mon)
assert mon.demand["eb-through"].present == 1 and mon.demand["eb-through"].queue == 0
print("4. stopped car counts as queued, 5 m/s car does not  OK")

# 5. A car creeping at 0.5 m/s is still queued under the 1 m/s default, and an
#    override in m/s is honoured.
tr, mon = Tracker(homography=H), DemandMonitor(LANE)
drive(tr, H, 3.0, 0.5, 30, monitor=mon)
assert mon.demand["eb-through"].queue == 1
tr, mon = Tracker(homography=H), DemandMonitor(LANE, stopped_below={"m/s": 0.2})
drive(tr, H, 3.0, 0.5, 30, monitor=mon)
assert mon.demand["eb-through"].queue == 0
print("5. creeping car queued at default 1 m/s, not with a 0.2 m/s override  OK")

print("all speed checks passed")
