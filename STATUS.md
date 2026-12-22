# Status (2026-12-22)

Parked. Vision-based traffic sensing for a Raspberry Pi 5 with a Hailo-8L NPU: a pole camera detects and tracks vehicles, measures queue, arrival rate and turning split per lane, and (later) tells neighbouring junctions what is coming. It only recommends; a separate simple safety layer would drive the signals. Design is in `ARCHITECTURE.md`; repo workflow is in `CLAUDE.md`.

## What works
- Detection (Hailo, stock YOLOv8s), tracking, video-file input, lane zones, and demand measurement (queue, arrival rate, turning split) are built.
- Demand numbers are in pixels, not metres. There is no homography yet.
- Not built: homography, MQTT/coordination, signal advisory.
- Everything is validated only on synthetic input, not real traffic footage.
- `index.html` is the pitch site and adaptive-vs-fixed simulation.

## Tests (run 2026-12-22, on the Mac, system `python3`)
- `tests/check_tracking.py`: passed (all 7 checks).
- `tests/check_zones.py`: passed (all 12 checks).
- `tests/check_video.py`: could not run. This Mac has no `cv2`, and there is no `.venv` here (the project's venv is meant for the Pi).

## How to run
On the Pi, with `.venv/bin/python`: `main.py` (preview), `main.py --headless`, `main.py --video clip.mp4 --zones config/int-04.json`. Zones are drawn with `python3 tools/draw_zones.py --video clip.mp4 --out config/int-04.json`. Full list in `CLAUDE.md`.

## Needs the hardware
- `aicam/pipeline.py` (Picamera2 camera) and `aicam/detectors/hailo_*.py` (HailoRT, `.hef` models).
- Real fps, the yolov8m upgrade (`--model`), and the two-stream resolution setup. None of this has run on the Pi.

## Mac-only work (not built)
- Install `opencv-python` in a Mac venv; this unlocks `check_video.py`, `tools/draw_zones.py` and `aicam/draw.py`.
- Run tracking, zones and demand on saved video or frames via `VideoPipeline`. Only the detector is missing. A CPU or Apple-silicon YOLO could implement the `Detector` interface in `aicam/detectors/base.py` as a stand-in.
- Build the homography (pixels to metres) from a still image with four reference points. It is pure geometry and needs no Pi.
- MQTT message schema and publisher, tested against a local broker, plus a stub for the signal advisory.
- Run real traffic footage through the pipeline to check the perception. This is the biggest open gap.
- A webcam can stand in for the camera, but this session did not use it.

## Uncommitted files
- `index.html`: someone removed the trailing newline after `</script>`. It is a whitespace-only change, left as is.
- `.DS_Store`: macOS junk, untracked. It could go in `.gitignore`.
- `STATUS.md`: this file, committed by this session.
