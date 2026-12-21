# AI Camera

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

Speeds and distances are still in pixels, and nothing here controls a real light. The website is a simulation, so its results show the idea and not a measured improvement.

## Run it

You'll need a Raspberry Pi 5, a Hailo-8L AI HAT with `hailo-all` installed, and a Pi camera.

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
