"""Offline check for the motion detector and the Mac end-to-end path.

Builds a video of a car-sized box driving across a still, textured scene, then
checks that MotionDetector boxes follow it, and that `main.py --detector
motion` runs the whole pipeline over it headless and reports a track. No
camera, no Hailo, no picamera2.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from aicam.detectors.motion_detector import MotionDetector
from aicam.video import VideoPipeline

W, H, FPS, N = 640, 360, 25, 150
CAR_W, CAR_H, CAR_Y = 70, 40, 200
SPEED = 6          # px/frame — a realistic crawl, well under the box's width
START = -CAR_W - 150  # off-screen, so the empty road is seen past warm-up


def background() -> np.ndarray:
    """A still scene with texture, so the subtractor has edges to ignore."""
    rng = np.random.default_rng(0)
    img = np.full((H, W, 3), 90, np.uint8)
    cv2.rectangle(img, (0, 170), (W, 270), (60, 60, 60), -1)      # road
    for x in range(0, W, 60):                                       # lane dashes
        cv2.rectangle(img, (x, 218), (x + 30, 222), (230, 230, 230), -1)
    for _ in range(20):                                             # "buildings"
        x, y = rng.integers(0, W - 40), rng.integers(0, 140)
        colour = tuple(int(c) for c in rng.integers(40, 200, 3))
        cv2.rectangle(img, (x, y), (x + 40, y + 30), colour, -1)
    return img


def car_x(i: int) -> int:
    return START + i * SPEED


def make_video(path: str) -> None:
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), FPS, (W, H))
    assert writer.isOpened(), "OpenCV cannot write MJPG/AVI here"
    bg = background()
    for i in range(N):
        frame = bg.copy()
        x = car_x(i)
        cv2.rectangle(frame, (x, CAR_Y), (x + CAR_W, CAR_Y + CAR_H), (30, 30, 200), -1)
        writer.write(frame)
    writer.release()


tmp = tempfile.mkdtemp()
video = str(Path(tmp) / "car.avi")
make_video(video)
print(f"1. wrote {N} frames of {W}x{H}, car crossing at {SPEED} px/frame  OK")

# 2. Boxes follow the car. Only frames where the car is wholly in view are
#    judged; a car half off the edge is legitimately a smaller box.
pipe = VideoPipeline(video, MotionDetector())
frames = list(pipe.frames())
pipe.stop()
judged = 0
for f in frames:
    x = car_x(f.index)
    if x < 0 or x + CAR_W > W:
        continue
    judged += 1
    assert len(f.detections) == 1, f"frame {f.index}: {len(f.detections)} boxes"
    d = f.detections[0]
    cx, _ = d.center
    assert abs(cx - (x + CAR_W / 2)) <= 8, f"frame {f.index}: centre {cx} vs {x + CAR_W / 2}"
    assert abs(d.y1 - (CAR_Y + CAR_H)) <= 6, f"frame {f.index}: bottom {d.y1}"
    assert d.label == "car"
assert judged > 50, judged
print(f"2. one box per frame, centre within 8 px of the car on {judged} frames  OK")

# 3. Before the car appears, the empty scene produces nothing — texture and
#    lane markings are background, not traffic.
warmup = MotionDetector().warmup
empty = [f for f in frames if car_x(f.index) + CAR_W < 0 and f.index >= warmup]
assert empty and all(not f.detections for f in empty), "false positives on empty road"
print(f"3. no detections on {len(empty)} empty frames after warm-up  OK")

# 4. End to end: main.py with the motion detector, no window, a zone over the
#    road and a homography at 10 px per metre, saving an annotated video.
#    It must exit 0, confirm exactly one car, and see it arrive in the zone.
zones = Path(tmp) / "zones.json"
zones.write_text(json.dumps({
    "site": "TEST", "frame_size": [W, H],
    "homography": {
        "pixels": [[0, 170], [640, 170], [640, 270], [0, 270]],
        "metres": [[0, 10], [64, 10], [64, 0], [0, 0]],
    },
    "zones": [{"name": "eb", "approach": "e", "movement": "through",
               "polygon": [[0, 170], [640, 170], [640, 270], [0, 270]]}],
}))
saved = Path(tmp) / "out.avi"
run = subprocess.run(
    [sys.executable, "-u", str(ROOT / "main.py"), "--video", video,
     "--detector", "motion", "--headless", "--zones", str(zones),
     "--save", str(saved)],
    capture_output=True, text=True, timeout=120, cwd=ROOT,
)
assert run.returncode == 0, f"exit {run.returncode}\n{run.stderr[-2000:]}"
assert "Unique objects: 1 car" in run.stdout, run.stdout[-1000:]
tracked = [l for l in run.stdout.splitlines() if l.startswith("[") and " #" in l
           and " #- " not in l]
assert len(tracked) > 50, f"only {len(tracked)} tracked detections"
assert "speeds in m/s" in run.stderr, run.stderr[-1000:]
final = json.loads(run.stdout.split("Final state: ")[1].splitlines()[0])
assert final["rate"]["e"] > 0, final
assert saved.exists() and saved.stat().st_size > 0
print(f"4. main.py --detector motion --headless: exit 0, 1 unique car, "
      f"{len(tracked)} tracked, arrivals in zone, video saved  OK")

# 5. The speed the tracker reports through the motion detector's boxes is the
#    car's real speed: 6 px/frame * 25 fps / 10 px per m = 15 m/s.
from aicam.homography import Homography
from aicam.tracking import Tracker
cfg = json.loads(zones.read_text())
tracker = Tracker(homography=Homography.from_config(cfg))
pipe = VideoPipeline(video, MotionDetector(), processors=[tracker])
speeds = [d.extra["speed"] for f in pipe.frames() for d in f.detections
          if d.extra.get("confirmed") and 0 <= car_x(f.index) <= W - CAR_W - 20
          and "speed" in d.extra]
pipe.stop()
assert speeds, "no speeds reported"
mid = sorted(speeds)[len(speeds) // 2]
assert abs(mid - 15.0) < 1.5, f"median speed {mid:.2f} m/s, expected 15"
print(f"5. median speed {mid:.1f} m/s over {len(speeds)} frames (truth 15)  OK")

print("All motion-detector checks passed.")
