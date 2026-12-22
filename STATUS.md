# Status (2026-12-22)

Parked. Vision-based traffic sensing for a Raspberry Pi 5 with a Hailo-8L NPU: a pole camera detects and tracks vehicles, measures queue, arrival rate and turning split per lane, and (later) tells neighbouring junctions what is coming. It only recommends; a separate simple safety layer would drive the signals. Design is in `ARCHITECTURE.md`; repo workflow is in `CLAUDE.md`.

## What works
- Detection (Hailo, stock YOLOv8s), tracking, video-file input, lane zones, and demand measurement (queue, arrival rate, turning split) are built.
- Speeds are in m/s when the zone config has a `"homography"` block (four pixel points and their positions in metres): the tracker converts, and `DemandMonitor` counts a vehicle as queued below 1 m/s. Without the block it falls back to px/s and the old 15 px/s threshold. `extra["speed_unit"]` says which.
- Not built: MQTT/coordination, signal advisory.
- Everything is validated only on synthetic input, not real traffic footage.
- `index.html` is the pitch site and adaptive-vs-fixed simulation.

## Tests (run 2026-12-22, on the Mac, system `python3`)
- `tests/check_tracking.py`: passed (all 7 checks).
- `tests/check_zones.py`: passed (all 12 checks).
- `tests/check_video.py`: now passes on the Mac (2026-12-22), see "Mac venv" below.
- All five `tests/check_*.py` pass with `.venv/bin/python` (2026-12-22, after metric speeds).

## How to run
On the Pi, with `.venv/bin/python`: `main.py` (preview), `main.py --headless`, `main.py --video clip.mp4 --zones config/int-04.json`. Zones are drawn with `python3 tools/draw_zones.py --video clip.mp4 --out config/int-04.json`. Full list in `CLAUDE.md`.

## Needs the hardware
- `aicam/pipeline.py` (Picamera2 camera) and `aicam/detectors/hailo_*.py` (HailoRT, `.hef` models).
- Real fps, the yolov8m upgrade (`--model`), and the two-stream resolution setup. None of this has run on the Pi.

## Mac-only work (not built)
- DONE: Mac venv. `uv venv .venv && uv pip install --python .venv/bin/python opencv-python` (opencv only; `pyproject.toml` untouched because picamera2 won't install on a Mac). `check_tracking`, `check_video`, `check_zones` and `check_homography` all pass with `.venv/bin/python`. `aicam/pipeline.py` now guards its picamera2/libcamera imports so `VideoPipeline` loads off the Pi; `CameraPipeline` raises a clear error there. `draw_zones.py` and `draw.py` import fine but were not run interactively.
- DONE: homography. `aicam/homography.py` (4 points to metres, `to_ground`, `to_pixel`, `distance_m`, `from_config`, `scaled`), `tests/check_homography.py`, example points in `config/int-04.example.json`.
- DONE (2026-12-22): metric speeds. `Tracker(homography=...)` reports m/s, `main.py` loads the homography from the `--zones` config and scales it to the display size, `draw.py` shows km/h. `tests/check_speed.py` passes (5 m/s car read within 5% near and far, scaled display, stopped and creeping cars queued). The 1 m/s stopped threshold is our choice, not a standard; retune it on real footage. `main.py` itself still can't be imported on the Mac (the Hailo detector imports picamera2), so the config-loading path was checked by hand, not end to end.
- Run tracking, zones and demand on saved video or frames via `VideoPipeline`. Only the detector is missing. A CPU or Apple-silicon YOLO could implement the `Detector` interface in `aicam/detectors/base.py` as a stand-in.
- Build the homography (pixels to metres) from a still image with four reference points. It is pure geometry and needs no Pi.
- MQTT message schema and publisher, tested against a local broker, plus a stub for the signal advisory.
- Run real traffic footage through the pipeline to check the perception. This is the biggest open gap.
- A webcam can stand in for the camera, but this session did not use it.

## Uncommitted files
- `index.html`: someone removed the trailing newline after `</script>`. It is a whitespace-only change, left as is.
- `.DS_Store`: macOS junk, untracked. It could go in `.gitignore`.
- `STATUS.md`: this file, committed by this session.
