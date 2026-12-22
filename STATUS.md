# Status (2026-12-22)

Parked. Vision-based traffic sensing for a Raspberry Pi 5 with a Hailo-8L NPU: a pole camera detects and tracks vehicles, measures queue, arrival rate and turning split per lane, and (later) tells neighbouring junctions what is coming. It only recommends; a separate simple safety layer would drive the signals. Design is in `ARCHITECTURE.md`; repo workflow is in `CLAUDE.md`.

## What works
- Detection (Hailo, stock YOLOv8s), tracking, video-file input, lane zones, and demand measurement (queue, arrival rate, turning split) are built.
- Speeds are in m/s when the zone config has a `"homography"` block (four pixel points and their positions in metres): the tracker converts, and `DemandMonitor` counts a vehicle as queued below 1 m/s. Without the block it falls back to px/s and the old 15 px/s threshold. `extra["speed_unit"]` says which.
- MQTT state publisher built (`aicam/mqtt.py`, schema in `docs/mqtt-schema.md`), checked with a fake client only; never run against a broker or paho. Subscriber side built too (`aicam/neighbours.py`), same fake-client testing, not wired into `main.py`. Not built: signing, CBOR. Signal advisory is a stub (`aicam/advisory.py`), not wired in.
- Everything is validated only on synthetic input, not real traffic footage.
- `index.html` is the pitch site and adaptive-vs-fixed simulation.

## Tests (run 2026-12-22, on the Mac, system `python3`)
- `tests/check_tracking.py`: passed (all 7 checks).
- `tests/check_zones.py`: passed (all 12 checks).
- `tests/check_video.py`: now passes on the Mac (2026-12-22), see "Mac venv" below.
- All five `tests/check_*.py` pass with `.venv/bin/python` (2026-12-22, after metric speeds).
- All ten `tests/check_*.py` pass with `.venv/bin/python` (2026-12-22, after the delay weighting).
- All ten `tests/check_*.py` pass with `.venv/bin/python` (2026-12-22, after the advisory stub).
- All eight `tests/check_*.py` pass with `.venv/bin/python` (2026-12-22, after the MQTT subscriber).
- All six `tests/check_*.py` pass with `.venv/bin/python` (2026-12-22, after the motion detector), including `check_motion_detector.py`, which runs `main.py --detector motion` end to end.

## How to run
On the Pi, with `.venv/bin/python`: `main.py` (preview), `main.py --headless`, `main.py --video clip.mp4 --zones config/int-04.json`. Zones are drawn with `python3 tools/draw_zones.py --video clip.mp4 --out config/int-04.json`. Full list in `CLAUDE.md`.

## Needs the hardware
- `aicam/pipeline.py` (Picamera2 camera) and `aicam/detectors/hailo_*.py` (HailoRT, `.hef` models).
- Real fps, the yolov8m upgrade (`--model`), and the two-stream resolution setup. None of this has run on the Pi.

## Mac-only work (not built)
- DONE: Mac venv. `uv venv .venv && uv pip install --python .venv/bin/python opencv-python` (opencv only; `pyproject.toml` untouched because picamera2 won't install on a Mac). `check_tracking`, `check_video`, `check_zones` and `check_homography` all pass with `.venv/bin/python`. `aicam/pipeline.py` now guards its picamera2/libcamera imports so `VideoPipeline` loads off the Pi; `CameraPipeline` raises a clear error there. `draw_zones.py` and `draw.py` import fine but were not run interactively.
- DONE: homography. `aicam/homography.py` (4 points to metres, `to_ground`, `to_pixel`, `distance_m`, `from_config`, `scaled`), `tests/check_homography.py`, example points in `config/int-04.example.json`.
- DONE (2026-12-22): metric speeds. `Tracker(homography=...)` reports m/s, `main.py` loads the homography from the `--zones` config and scales it to the display size, `draw.py` shows km/h. `tests/check_speed.py` passes (5 m/s car read within 5% near and far, scaled display, stopped and creeping cars queued). The 1 m/s stopped threshold is our choice, not a standard; retune it on real footage. At the time `main.py` couldn't load on the Mac, so the config-loading path was checked by hand; `check_motion_detector.py` now covers it end to end.
- DONE (2026-12-22): Mac stand-in detector. `--detector motion` (default stays `hailo`) uses OpenCV MOG2 background subtraction plus contour boxes, all labelled "car", in `aicam/detectors/motion_detector.py`. picamera2 is now imported only when the Hailo detector is built, so `main.py` loads on the Mac; choosing `hailo` there says to use `--detector motion`. `tests/check_motion_detector.py` drives a synthetic car across a textured scene: one box per frame within 8 px of the car, nothing on the empty road, and a headless `main.py --video ... --detector motion --zones ... --save` run exits 0 with 1 unique car, zone arrivals and a median speed of 14.9 m/s against a true 15. Limits: no classes, touching cars merge, a car stopped over ~30 s fades into the background. Not yet run on real footage.
- Option, not built: a real CPU YOLO on the Mac. The cheapest route is OpenCV's own DNN module loading a YOLOv8s ONNX export (~45 MB, no new pip package), behind the same `Detector` interface; `ultralytics` or Core ML would work too but pull in large dependencies. Worth it once there is real footage, because the motion detector can't give class counts or separate a dense queue. Not done here: it needs a model download.
- Build the homography (pixels to metres) from a still image with four reference points. It is pure geometry and needs no Pi.
- DONE (2026-12-22): MQTT schema and publisher with fake-client tests (`tests/check_mqtt.py`). Still open: run against a real broker, signing, and a stub for the signal advisory.
- DONE (2026-12-22): MQTT subscriber, `aicam/neighbours.py` + `tests/check_mqtt_subscriber.py`. `parse_message` (never raises, same sanity bounds), `NeighbourState` (newest by seq or t, 3 s stale timeout, fault/offline unavailable), `expected_arrivals` (sum of share x neighbour arrival rate over configured links; approaches with no fresh link left out), `MqttSubscriber` (injected client). The 3 s timeout is our choice. Not wired into `main.py`: nothing consumes it until the Phase 3 advisory; 
- DONE (2026-12-22): neighbour link config. Optional `neighbours` section in the site JSON (`timeout_s`, `links` with `from_node`, `from_approach`, `to_approach`, `share`), `load_links` / `load_timeout` in `aicam/neighbours.py`, validated (share in [0,1], to_approach has a zone, no duplicates, shares per neighbour approach <= 1, not from self). Example in `config/int-04.example.json`, `tests/check_links_config.py`, documented in `docs/mqtt-schema.md`. Decision: the section is optional and errors raise, never skip. Still not wired into `main.py`.
- DONE (2026-12-22): Phase 3 advisory stub, `aicam/advisory.py` + `tests/check_advisory.py`. `advise(demand, limits, cycle_s, intergreen_s=, neighbour_arrivals=, neighbours_at=, now=)` returns green seconds per approach, a `source` ("coordinated" or "local") and a reason. Need per approach = clearance seconds + arrivals in one cycle x 2 s headway; split in proportion, clamped to min/max green with the remainder shared out, total exact to 0.1 s. Decisions: a neighbour rate replaces the local one only when larger (max, not sum, so a platoon is not counted twice when it arrives); stale data (older than 3 s by the timestamps passed in) or no links gives the local split; infeasible limits and unknown approaches raise instead of guessing. Pure, no I/O or clock. Not wired into `main.py`. Not built: the accumulated-delay term from ARCHITECTURE 6.3, the queue-length override, and anything that talks to a controller.
- DONE (2026-12-22): accumulated delay. `DemandMonitor.delay(approach)` is vehicle-seconds: for each tracked, confirmed vehicle queued in the approach's lanes, how long since it first counted as stopped, summed across lanes. A wait survives up to 1 s of moving or being unseen (`DELAY_GRACE_S`, for speed jitter and short occlusions), then ends, so delay drops to zero when green discharges the queue; the monitor never needs the signal state. Untracked detections give no delay. `ApproachDemand` has an optional `delay_s`, and `advise()` multiplies each need by `1 + delay_s / 60` (`DELAY_SCALE_S`, our choice: one vehicle waiting a minute doubles its claim) before the clamped split; with no delay the split is unchanged. `Recommendation.weight` and the reason show it. Checks: `check_zones.py` 13-15 (delay sums, survives a 5-frame occlusion, drops when a car drives off, zero without a tracker) and `check_advisory.py` (zero delay matches, longer wait gets more green, the 6.3 minor-road example, clamps hold). Not changed: the published snapshot and MQTT message carry no delay yet.
- Run real traffic footage through the pipeline to check the perception. This is the biggest open gap.
- A webcam can stand in for the camera, but this session did not use it.

## Uncommitted files
- `index.html`: someone removed the trailing newline after `</script>`. It is a whitespace-only change, left as is.
- `.DS_Store`: macOS junk, untracked. It could go in `.gitignore`.
- `STATUS.md`: this file, committed by this session.
