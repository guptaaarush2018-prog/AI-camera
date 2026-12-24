# Development guide

Vision-based traffic sensing on a Raspberry Pi 5 + Hailo-8L NPU. A camera on a pole
counts and tracks traffic, works out what each approach needs, and tells neighbouring
intersections what is heading their way.

Read [ARCHITECTURE.md](../ARCHITECTURE.md) first — it is the design document and the source
of truth for intent. This file covers how to work in the repo: running it, tests, layout, conventions and gotchas.

## Current state

| | |
|---|---|
| Detection | Built — Hailo-8L, stock YOLOv8s `.hef`, ~30 fps at 1280×720 |
| Tracking | Built — IDs, speed, heading, unique counts ([aicam/tracking.py](../aicam/tracking.py)) |
| Video file input | Built — [aicam/video.py](../aicam/video.py), makes detection repeatable |
| Lane zones | Built — [aicam/zones.py](../aicam/zones.py) + [tools/draw_zones.py](../tools/draw_zones.py); key `l` also records spillback stop lines (two clicks per approach, `add_stop_line`, tested in [tests/check_draw_zones.py](../tests/check_draw_zones.py)), keeps an existing `--out` file's other sections |
| Queue / arrival rate / turning split | Built — [aicam/demand.py](../aicam/demand.py); the snapshot also carries per-approach `delay_s` and `queue_m` |
| Mac stand-in detector | Built — `--detector motion`, OpenCV MOG2 background subtraction ([aicam/detectors/motion_detector.py](../aicam/detectors/motion_detector.py)); every moving blob is a "car" |
| Homography (real units) | Built — [aicam/homography.py](../aicam/homography.py); speeds are m/s when the zone config has a `"homography"` block, px/s otherwise |
| MQTT state publisher (Phase 2) | Built, fake-client tests only — [aicam/mqtt.py](../aicam/mqtt.py), [docs/mqtt-schema.md](mqtt-schema.md); per-approach `d` (delay) and `m` (queue metres) are in the state; `--mqtt-host` is off by default, not run against a broker. Signing, CBOR not built |
| MQTT subscriber (Phase 2) | Built, fake-client tests only — [aicam/neighbours.py](../aicam/neighbours.py): validation, 3 s stale timeout, fault/offline handling, expected arrivals per approach. Link config loads from the site JSON `neighbours` section (`load_links`). Wired into `main.py` behind `--neighbours`, feeding the advisory log only; never run against a broker |
| Advisory log (Phase 3) | Built, fake-monitor tests and one synthetic-video run — [aicam/advisory_log.py](../aicam/advisory_log.py): `AdvisoryLogger` processor, appended after `DemandMonitor` in `main.py` when the `--zones` config has a `timing` section. Every `--advise-every` seconds of source time (default 10, 0 = off) it prints one `advice t=… local cycle …: e …s, n …s (reason)` line to stderr; spillback limits come from the config. **Log only**: it has no output but stderr and drives no signal. `--neighbours` (with `--mqtt-host`) feeds it `MqttSubscriber.expected_arrivals()` and `downstream_fill()`, so a fresh linked neighbour gives `coordinated` advice; no paho, links or host means a message and `local` advice ([tests/check_advisory_neighbours.py](../tests/check_advisory_neighbours.py), fake client) |
| Signal advisory (Phase 3) | Stub built, synthetic tests only — [aicam/advisory.py](../aicam/advisory.py): `advise()` splits a cycle's green across approaches from clearance time + arrival rate, raised by fresh neighbour expected arrivals (`source="coordinated"`), else `source="local"`. Clamped to min/max green, sums to cycle minus intergreen. Each need is weighted by `1 + delay_s / 60` from `DemandMonitor.delay()` (vehicle-seconds waited by the current queue), so zero delay gives the unweighted split. Spillback override: an approach whose `queue_m` (`DemandMonitor.queue_m()`, stop line to farthest stopped vehicle in metres; needs the homography and a `spillback` stop line in the site config) reaches 0.8 of its `spillback_m` limit is served first, up to max green while others keep their min; several split by storage fill. Downstream hold: `downstream_fill` (from `neighbours.downstream_fill()`: a fresh neighbour's `m` over the storage `limit_m` in the site config's `neighbours.downstream` list) at 0.8 or more holds that approach to min green; it beats the local override, and neighbours' `d` is deliberately ignored. Called from `main.py` only through the advisory log below. Min and max green binding on different approaches (3 and 4 approaches, bisection `_split`) is settled: [tests/check_advisory.py](../tests/check_advisory.py) sweeps 2000 random feasible cases and every green stays in [min, max] and sums to the cycle. Neighbour config: `load_downstream` rejects a neighbour (node, approach) that is both a `links` source and a `downstream` destination; a shared node or one of our approaches on both sides is allowed (two-way road). Timing (cycle, intergreen, per-approach min/max green) loads from the optional `timing` section of the site JSON via `load_timing()`, which rejects min greens that overflow the cycle and max greens that cannot fill it; no section means callers pass the values to `advise()` themselves |

Phase 1 is functionally complete but **validated only against synthetic input** — the
tests prove the arithmetic, not the perception. Nothing has been checked against real
traffic footage. Keep `ARCHITECTURE.md` in sync when a piece actually lands.

## Running it

```bash
.venv/bin/python main.py                 # preview window with boxes
.venv/bin/python -u main.py --headless   # no window, detections to stdout
.venv/bin/python main.py --no-track      # detection only, no IDs or counts

# From a file instead of the camera — repeatable, and the basis of the demand study
.venv/bin/python main.py --video clip.mp4 --realtime
.venv/bin/python -u main.py --video clip.mp4 --headless --save out.avi

# Off the Pi (Mac): the motion detector stands in for the Hailo
.venv/bin/python -u main.py --video clip.mp4 --detector motion --headless --zones config/int-04.json

# With lane zones: per-lane queues, arrival rates and turning splits
python3 tools/draw_zones.py --video clip.mp4 --out config/int-04.json --site INT-04
.venv/bin/python main.py --video clip.mp4 --zones config/int-04.json
# With a "timing" section in the config it also logs a green split every 10 s (--advise-every)
# --neighbours --mqtt-host HOST adds neighbour arrivals to that log (needs paho-mqtt)
```

Prefer `.avi` for `--save`: it uses MJPG, which every OpenCV build has. `.mp4`
needs an mp4v encoder that may not be present.

Always use `.venv/bin/python` — the venv is built with `--system-site-packages` because
`picamera2`, `libcamera` and the Hailo bindings are apt-installed system packages, not
pip ones. `uv run` and a bare `python3` will not find them.

Use `-u` when piping output anywhere. Without it a killed run flushes nothing and looks
like a hang.

## Tests

```bash
python3 tests/check_tracking.py          # tracker, pure synthetic detections
.venv/bin/python tests/check_homography.py  # pixel-to-metre mapping
.venv/bin/python tests/check_speed.py    # m/s speeds and the metric "stopped" test
.venv/bin/python tests/check_video.py    # video pipeline (needs cv2, not the Hailo)
.venv/bin/python tests/check_zones.py    # lane zones, demand, accumulated delay, queue metres
.venv/bin/python tests/check_motion_detector.py  # motion detector + main.py end to end
.venv/bin/python tests/check_mqtt.py     # MQTT message, rate limit, last will (fake client)
.venv/bin/python tests/check_mqtt_subscriber.py  # neighbour state: parse, stale, seq, offline
.venv/bin/python tests/check_links_config.py  # neighbour links in the site config
.venv/bin/python tests/check_advisory.py  # Phase 3 green split: local, platoon, stale, delay, spillback, clamps
.venv/bin/python tests/check_timing_config.py  # timing section: load, reject bad input, advise() from it
.venv/bin/python tests/check_advisory_log.py  # log-only advisory: interval, line format, off switches
.venv/bin/python tests/check_draw_zones.py  # draw_zones stop-line logic, no window
.venv/bin/python tests/check_advisory_neighbours.py  # advisory log with a fake neighbour: coordinated, then stale -> local
```

Each check is a plain script of asserts, with no camera or Hailo needed — they drive the
code with synthetic detections and a generated video file. To run them all at once:

```bash
python -m pytest tests/
```

`tests/test_checks.py` runs every `tests/check_*.py` as its own subprocess, so a new
check is picked up with no registration and still runs as a script. CI
([`.github/workflows/tests.yml`](../.github/workflows/tests.yml)) does the same on
Ubuntu with only `numpy` and `opencv-python-headless` installed, since `picamera2` and
the Hailo stack only install on a Pi. Anything that can be tested
off-hardware should be, because hardware runs are slow to iterate and impossible to
make deterministic. That is the main reason `VideoPipeline` exists.

## Layout

```
main.py                      CLI: wires detector + pipeline + processors together
aicam/detection.py           Detection and Frame — the types everything else speaks
aicam/pipeline.py            FramePipeline base + CameraPipeline (Picamera2)
aicam/video.py               VideoPipeline — same Frames, read from a file
aicam/detectors/base.py      Detector interface — swap Hailo for anything else here
aicam/detectors/hailo_*.py   Hailo-8L via Picamera2's HailoRT wrapper
aicam/detectors/motion_detector.py  CPU stand-in: MOG2 blobs, no model, runs on a Mac
aicam/tracking.py            Tracker: detections -> persistent objects
aicam/zones.py               Lane zones: pixels -> approach + movement
aicam/demand.py              DemandMonitor: queue, arrival rate, turning split
aicam/mqtt.py                MQTT state publisher (Processor)
aicam/neighbours.py          MQTT subscriber: neighbours' state -> expected arrivals
aicam/advisory.py            Phase 3 advice: demand + neighbours -> green split (no safety logic)
aicam/advisory_log.py        Processor that logs advise() to stderr every N s (log only)
aicam/draw.py                Preview overlay
config/*.json                Per-site zone configs (not code — re-striping is an edit)
tools/draw_zones.py          Commissioning: click zones onto a still, write a config
index.html                   Pitch site + adaptive-vs-fixed sim (published as an Artifact)
```

## How to extend it

**Add a processor.** Anything that runs per frame — lane zones, queue measurement,
MQTT publishing — is a `Processor`: a callable taking a `Frame`, annotating it in
place. Register it in `main.py` via `CameraPipeline(processors=[...])`. This is the
intended extension point; resist adding stages to the pipeline itself.

**Pass data forward via `Detection.extra`.** A dict, deliberately schema-free, so a new
stage does not force a change to the core types. `draw.py` picks up known keys
automatically.

**Two streams, on purpose.** The camera runs a display-res `main` stream and a
model-res `lores` stream so nothing is downscaled in Python. Detections are scaled to
the *display* size, so all downstream pixel coordinates share one frame of reference.

**Upgrading the detector model.** The stock `yolov8s_h8l.hef` runs at ~30 fps on the
8L, but traffic sensing only needs ~10 (see the Hailo gotcha below). That spare compute
is better spent on accuracy than on frames we throw away. The swap is one flag —
`--model path/to/yolov8m_h8l.hef` — because `HailoDetector` reads the network's own
input shape and scales boxes to the display frame; nothing downstream changes.

| Model (8L, 640×640) | COCO mAP | Rough Pi 5 fps* | Verdict |
|---|---|---|---|
| yolov8s (stock) | 43.9 | ~30 | baseline |
| **yolov8m** | **49.2** | **~14** | **recommended — +5.3 mAP, still comfortably over 10 fps** |
| yolov8l | 51.8 | ~7 | too far — drops under the 10 fps floor |

\* mAP and the *ratios* are from the Hailo Model Zoo (HAILO8L). The absolute fps there
is raw-accelerator throughput (it quotes yolov8s at ~110); real Pi 5 numbers are far
lower once host preprocessing and PCIe are in the loop, so these are the model-zoo
ratios anchored to our measured ~30 fps for yolov8s. **Measure on the Pi before
trusting them** — none of this has been run on hardware yet.

To get the file on the Pi: the compiled HEFs live in the Hailo Model Zoo S3 bucket
(`hailo-model-zoo.s3.eu-west-2.amazonaws.com/ModelZoo/Compiled/.../hailo8l/`), or
compile from the yolov8m config with `hailomz compile`. **It must be the `hailo8l`
build** — a HEF compiled for the full Hailo-8 will not load on the 8L. Keep
`yolov8s_h8l.hef` as the default so a plain `main.py` still runs on any stock install.

## Conventions

- Comments explain *why*, not what. Existing modules set the density — match it.
- Docstrings on anything non-obvious, especially where a constant encodes a real-world
  fact (saturation headway, PCU weights, clearance intervals). Say where the number
  came from.
- Traffic-engineering constants belong in config, not literals. Different countries and
  junction geometries use different values, and an engineer will want to overrule ours.
- Type hints throughout. Dataclasses for data.
- No new dependencies without a strong reason — this runs on a Pi, from apt packages.

## Gotchas

- **`Detection` is unhashable.** It is a mutable dataclass, so `__hash__` is `None`.
  Never use one as a dict key or put it in a set; key by `id()` or use lists of pairs.
- **Predicted state must not feed estimates.** `Track.coast()` moves a box along its
  last known velocity during occlusion but deliberately does not append to history —
  otherwise speed estimates would confirm their own guesses. Preserve that separation.
- **Frame timestamps are source time, not wall-clock.** The camera uses
  `time.monotonic()`; video uses `index / fps`. The tracker divides by the gap between
  them, so using the clock on a file would make every speed depend on decode rate.
- **Both sources hand the model BGR.** OpenCV decodes to BGR, and Picamera2's
  `RGB888` lores stream is documented as blue, green, red in memory. They agree, but
  neither is necessarily what the model wants — worth measuring whether swapping
  channels raises confidence scores.
- **Pixels are not metres.** Without a `"homography"` block in the site config, speed
  is px/s and means nothing across camera mountings. Check `extra["speed_unit"]`
  before using `extra["speed"]`, and never report px/s outside the codebase as a speed.
  Tracking and coasting stay in pixels; only the reported speed is converted.
- **Use the ground-contact point for anything spatial.** `Detection.ground` (bottom-centre)
  is where the vehicle touches the road; `Detection.center` floats around its windscreen
  and drifts across lane boundaries at an angle. Tracking and zone assignment both use
  `ground` — keep it that way.
- **Processor order matters.** `DemandMonitor` must run *after* `Tracker`: it needs
  track IDs to tell a new arrival from one it has already counted, and speed to tell a
  queue from moving traffic. `main.py` appends it for exactly this reason.
- **Honour `confirmed`.** The tracker sets `extra["confirmed"]` once a track passes
  `min_hits`. Any stage that counts things must check it, or a one-frame false positive
  becomes a vehicle in the totals.
- **Objects moving faster than their own box height break association.** IoU matching
  needs consecutive boxes to overlap. Real traffic at 30 fps moves a few pixels per
  frame, so this only bites in synthetic tests — write them with realistic motion.
- **Detector imports are lazy.** `main.py` imports a detector class only inside
  `make_detector`, and `HailoDetector` imports picamera2 inside `__init__`. A
  module-level import would make the Mac fail before `--detector motion` is read.
- **The motion detector is a smoke test, not a sensor.** No classes, merged blobs
  in dense traffic, and a car stopped longer than `history` frames (~30 s) fades
  into the background, so queue lengths from it are not measurements.
- **Pi 5 has two CSI ports.** A four-approach junction needs two Pis, or IP cameras.
- **The Hailo does not need 30 fps.** 10 fps is ample for traffic and leaves headroom
  for more streams per accelerator.
- `hailort*.log` is gitignored — HailoRT writes megabytes of it into the working
  directory.

## The constraint that outranks everything

The vision system never drives signal hardware. It emits *recommendations* to a
separate, deliberately simple safety layer that enforces conflict matrix, minimum
green, clearance intervals and pedestrian guarantees, and that may reject anything.
Every failure path ends at an ordinary fixed-time traffic light.

If a change would move decision-making authority toward the model, or make the safety
logic more complicated, it is the wrong change. The intelligent part is allowed to be
wrong; the safety part is not allowed to be complicated.
