#!/usr/bin/env python3
"""Draw lane zones on a still frame and write a site config.

This is the commissioning step from ARCHITECTURE.md 4.3 — done once per camera,
against real footage from where the camera will actually sit.

    python3 tools/draw_zones.py --video clip.mp4 --out config/int-04.json
    python3 tools/draw_zones.py --image frame.png --out config/int-04.json --site INT-04

Click to place polygon corners. Then:
    ENTER   finish this zone and name it (in the terminal)
    u       undo the last point
    r       restart this zone
    l       stop-line mode: type the approach in the terminal, then click
            exactly two points; ENTER asks for limit_m (queue storage, metres)
    s       save and quit
    q       quit without saving

Stop lines go to the config's `spillback` section. If --out already exists, its
other sections (homography, timing, neighbours) and any spillback entry you did
not redraw are kept; only zones are replaced by what you drew.

Needs a display. On a headless Pi, grab a frame with --video and run this on a
machine with a monitor — the config is just JSON and travels fine.
"""

import argparse
import json
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aicam.zones import DEFAULT_PCU, Zone, ZoneMap  # noqa: E402

WINDOW = "Draw lane zones"
COLORS = [(0, 200, 255), (0, 255, 120), (255, 140, 0), (255, 80, 200), (120, 200, 255)]


def add_stop_point(pending, point):
    """Add one click to a stop line in progress; a stop line is exactly two points."""
    if len(pending) >= 2:
        raise ValueError("a stop line has exactly two points; u to undo or r to restart")
    new = [*pending, (int(point[0]), int(point[1]))]
    if len(new) == 2 and new[0] == new[1]:
        raise ValueError("the two stop-line points must differ")
    return new


def add_stop_line(config, approach, p1, p2, limit_m=None):
    """Return a copy of `config` with a spillback stop line set for `approach`.

    An existing `limit_m` for that approach is kept (the engineer measured it),
    and every other section is untouched. A new approach needs `limit_m`, since
    load_spillback rejects an entry without one. The approach must already have
    a zone, as load_spillback requires.
    """
    if approach not in {z["approach"] for z in config.get("zones", [])}:
        raise ValueError(f"no zone has approach {approach!r}")
    if tuple(p1) == tuple(p2):
        raise ValueError("the two stop-line points must differ")
    out = dict(config)
    spill = dict(out.get("spillback") or {})
    entry = dict(spill.get(approach) or {})
    if limit_m is not None:
        if isinstance(limit_m, bool) or not limit_m > 0:
            raise ValueError("limit_m must be a number over 0")
        entry["limit_m"] = float(limit_m)
    if "limit_m" not in entry:
        raise ValueError(f"approach {approach!r} has no limit_m yet; give one")
    entry["stop_line"] = [[p1[0], p1[1]], [p2[0], p2[1]]]
    spill[approach] = entry
    out["spillback"] = spill
    return out


def merge_config(drawn, existing):
    """The drawn zones over an existing config: other sections and spillback kept."""
    out = dict(existing or {})
    out.update(drawn)                      # site, frame_size, pcu, zones are replaced
    spill = dict((existing or {}).get("spillback") or {})
    spill.update(drawn.get("spillback") or {})
    if spill:
        out["spillback"] = spill
    return out


def parse_args():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--video", help="take the first frame of this video")
    src.add_argument("--image", help="use this still image")
    p.add_argument("--out", required=True, help="where to write the config")
    p.add_argument("--site", default="", help="node name, e.g. INT-04")
    p.add_argument("--frame", type=int, default=0, help="which video frame to grab")
    return p.parse_args()


def load_frame(args):
    if args.image:
        image = cv2.imread(args.image)
        if image is None:
            raise SystemExit(f"Could not read {args.image}")
        return image

    capture = cv2.VideoCapture(args.video)
    if not capture.isOpened():
        raise SystemExit(f"Could not open {args.video}")
    if args.frame:
        capture.set(cv2.CAP_PROP_POS_FRAMES, args.frame)
    ok, image = capture.read()
    capture.release()
    if not ok:
        raise SystemExit(f"Could not read frame {args.frame} of {args.video}")
    return image


def render(base, zones, current, stop_lines=None, mode="zone"):
    canvas = base.copy()
    for i, zone in enumerate(zones):
        color = COLORS[i % len(COLORS)]
        pts = [(int(x), int(y)) for x, y in zone.polygon]
        cv2.polylines(canvas, [_np_array(pts)], True, color, 2)
        cx = sum(p[0] for p in pts) // len(pts)
        cy = sum(p[1] for p in pts) // len(pts)
        cv2.putText(canvas, f"{zone.name} [{zone.movement}]", (cx - 60, cy),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)

    color = COLORS[len(zones) % len(COLORS)]
    for point in current:
        cv2.circle(canvas, point, 4, color, -1)
    if len(current) > 1:
        cv2.polylines(canvas, [_np_array(current)], False, color, 2)

    for approach, entry in (stop_lines or {}).items():
        if not isinstance(entry, dict) or "stop_line" not in entry:
            continue                        # _comment
        a, b = (tuple(int(v) for v in pt) for pt in entry["stop_line"])
        cv2.line(canvas, a, b, (0, 0, 255), 3)
        cv2.putText(canvas, f"stop {approach}", (a[0], a[1] - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1, cv2.LINE_AA)

    hint = ("STOP LINE: click 2 points, ENTER done, u undo, r restart" if mode == "line"
            else f"{len(zones)} zone(s) - ENTER finish, u undo, r restart, l stop line, s save, q quit")
    cv2.putText(canvas, hint, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return canvas


def _np_array(points):
    import numpy as np
    return np.array(points, dtype=np.int32)


def main():
    args = parse_args()
    base = load_frame(args)
    height, width = base.shape[:2]
    print(f"Frame is {width}x{height}")

    zones: list[Zone] = []
    stop_cfg: dict = {}                      # {"zones": [...], "spillback": {...}} as drawn
    mode, line_approach = "zone", ""
    existing = {}
    if Path(args.out).exists():
        try:
            existing = json.loads(Path(args.out).read_text())
        except ValueError:
            existing = {}
    stop_cfg = {"zones": [], "spillback": dict(existing.get("spillback") or {})}
    current: list[tuple[int, int]] = []

    def on_mouse(event, x, y, _flags, _param):
        if event == cv2.EVENT_LBUTTONDOWN:
            if mode == "line":
                try:
                    current[:] = add_stop_point(current, (x, y))
                except ValueError as e:
                    print(e)
            else:
                current.append((x, y))

    cv2.namedWindow(WINDOW)
    cv2.setMouseCallback(WINDOW, on_mouse)

    while True:
        cv2.imshow(WINDOW, render(base, zones, current, stop_cfg["spillback"], mode))
        key = cv2.waitKey(20) & 0xFF

        if key == ord("l") and mode == "zone":
            known = sorted({z.approach for z in zones})
            line_approach = input(f"Stop line for approach {known}: ").strip().lower()
            if line_approach not in known:
                print("Draw a zone for that approach first.")
                continue
            mode, current = "line", []
        elif key in (13, 10) and mode == "line":
            if len(current) != 2:
                print("A stop line needs exactly two points.")
                continue
            have = (stop_cfg["spillback"].get(line_approach) or {}).get("limit_m")
            raw = input(f"limit_m, queue storage in metres [{have or 'required'}]: ").strip()
            try:
                stop_cfg = add_stop_line(
                    {"zones": [{"approach": z.approach} for z in zones],
                     "spillback": stop_cfg["spillback"]},
                    line_approach, current[0], current[1], float(raw) if raw else None)
            except ValueError as e:
                print(e)
                continue
            print(f"Stop line set for {line_approach}.")
            mode, current = "zone", []
        elif key in (13, 10):                    # ENTER
            if len(current) < 3:
                print("A zone needs at least 3 points.")
                continue
            name = input("Zone name (e.g. eb-left): ").strip() or f"zone-{len(zones) + 1}"
            approach = input("Approach [n/e/s/w]: ").strip().lower() or "n"
            movement = input("Movement [left/through/right, or left|through]: ").strip() or "through"
            zones.append(Zone(name, approach, movement, tuple(map(tuple, current))))
            current = []
            print(f"Added {name}. {len(zones)} zone(s) so far.")
        elif key == ord("u") and current:
            current.pop()
        elif key == ord("r"):
            current = []
        elif key == 27 and mode == "line":       # ESC leaves stop-line mode
            mode, current = "zone", []
        elif key == ord("s"):
            break
        elif key == ord("q"):
            print("Quit without saving.")
            cv2.destroyAllWindows()
            return

    cv2.destroyAllWindows()

    if not zones:
        print("No zones drawn, nothing written.")
        return

    zone_map = ZoneMap(zones, (width, height), dict(DEFAULT_PCU), args.site)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    drawn = zone_map.to_dict()
    if stop_cfg["spillback"]:
        drawn["spillback"] = stop_cfg["spillback"]
    Path(args.out).write_text(json.dumps(merge_config(drawn, existing), indent=2) + "\n")
    print(f"Wrote {len(zones)} zone(s) to {args.out}")


if __name__ == "__main__":
    main()
