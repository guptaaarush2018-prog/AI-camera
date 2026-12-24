# AI Camera

[![tests](https://github.com/guptaaarush2018-prog/AI-camera/actions/workflows/tests.yml/badge.svg)](https://github.com/guptaaarush2018-prog/AI-camera/actions/workflows/tests.yml)

**A traffic light that can see who's waiting.** [Try the simulation →](https://guptaaarush2018-prog.github.io/AI-camera/)

Most traffic lights run on a timer, so they'll happily hold a green for an empty road. This project puts a camera and a small AI chip at the intersection and works out what's really there: how many vehicles, in which lanes, and how long the queue will take to clear.

It runs on a Raspberry Pi 5 with a Hailo-8L AI HAT, at about 30 frames per second. Video is processed on the Pi and thrown away frame by frame unless you ask it to save a clip.

It started as a project at the RITS Summer AI Camp.

## Where it stands

| Part | Status |
|---|---|
| Detecting and tracking vehicles, cyclists and pedestrians | Working |
| Lane zones, queue length, arrival rate and clearance time | Working on synthetic tests, not yet checked against real traffic |
| Intersections warning each other about traffic on the way | Designed |
| Advising the signal itself | Designed, with a separate safety layer that can always say no |

Speeds and queue lengths are in metres when the site config has a homography and in pixels when it does not, and nothing here controls a real light. The website is a simulation, so its results show the idea and not a measured improvement.

## Run it

You'll need a Raspberry Pi 5, a Hailo-8L AI HAT with `hailo-all` installed, and a Pi camera. [docs/pi-setup.md](docs/pi-setup.md) covers setting those up.

```bash
uv venv --system-site-packages .venv
uv sync
.venv/bin/python main.py
```

Press Escape to stop. Some other ways to run it:

```bash
.venv/bin/python main.py --video clip.mp4                    # use a recording
.venv/bin/python main.py --video clip.mp4 --save out.avi     # save an annotated copy
.venv/bin/python main.py --zones config/int-04.example.json  # measure each lane
.venv/bin/python main.py --headless                          # no window, just text
```

Lanes are different at every intersection, so you draw them once on a still frame:

```bash
.venv/bin/python tools/draw_zones.py --video clip.mp4 --out config/my-corner.json
```

## How it works

1. The camera sends frames to YOLOv8s, running on the Hailo chip.
2. A tracker gives each object an ID, so a car that's briefly hidden isn't counted twice.
3. Each vehicle is assigned to a lane by the point where it touches the road.
4. The lane counts become a queue length and an estimate of how long it needs to clear.

The code for this is in `aicam/`, and the checks are in `tests/`. [ARCHITECTURE.md](ARCHITECTURE.md) has the full design, including the earlier systems it builds on and the safety rules.

## Design Decisions & Key Technical Takeaways

- The detector sits behind one small interface (`aicam/detectors/base.py`), so the rest of the pipeline doesn't care where boxes come from. That's what let me add a motion detector (`aicam/detectors/motion_detector.py`) that runs on a laptop with only OpenCV. It labels every moving blob as a car, so it's for testing the tracking, zones and queue code, not for real counts.
- The advisory in `aicam/advisory.py` only recommends green times. A separate safety layer can reject it, min and max green come in as inputs, and if there's no neighbour data or it's stale, it falls back to local control. The code has no I/O and doesn't read the clock, so a test can pass in old timestamps instead of waiting.
- Bad config stops the program instead of being skipped. `load_links` in `aicam/neighbours.py` raises an error on a malformed link, because a link that's quietly dropped looks just like a neighbour saying no traffic is coming. Messages from neighbours are the opposite: a bad or stale one (older than 3 seconds by default) is ignored, since the camera has to keep running.
- Some numbers are my own choices, not standards, and the code says so. `DELAY_SCALE_S` (60 vehicle-seconds) decides how much waiting time counts, and `OVERRIDE_AT` (80% of an approach's spillback limit) decides when a long queue takes over. The comments next to them say an engineer should tune them for each site.

## Tests

The checks need no camera or Hailo, only `numpy` and OpenCV, and CI runs them on every push:

```bash
python -m pytest tests/
```

[docs/development.md](docs/development.md) explains how the checks work and covers the code layout, conventions and known gotchas. The MQTT message format is in [docs/mqtt-schema.md](docs/mqtt-schema.md).
