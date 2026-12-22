#!/usr/bin/env python3
"""AI camera — object detection on a Raspberry Pi 5 with a Hailo AI HAT.

Usage:
    python3 main.py                          # live preview, Escape/q or Ctrl-C to stop
    python3 main.py --headless                # no window, print detections
    python3 main.py --video clip.mp4          # run against a file instead
    python3 main.py --video clip.mp4 --save out.mp4 --headless
    python3 main.py --model path/to.hef -c 0.6
    python3 main.py --video clip.mp4 --detector motion   # off the Pi, no Hailo
"""

import argparse
import json
import signal
import sys
import time
from pathlib import Path

import cv2

# Only the defaults: the detector classes are imported in make_detector, so
# that picking one never imports another's hardware library.
from aicam.detectors.hailo_detector import DEFAULT_LABELS, DEFAULT_MODEL
from aicam.advisory_log import DEFAULT_EVERY_S, make_advisory_logger
from aicam.demand import DemandMonitor, load_spillback
from aicam.draw import draw_detections, draw_zones
from aicam.homography import Homography
from aicam.pipeline import CameraPipeline
from aicam.tracking import Tracker
from aicam.video import VideoPipeline
from aicam.zones import ZoneMap

WINDOW_NAME = "AI Camera"


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--detector", choices=("hailo", "motion"), default="hailo",
                        help="hailo: the NPU (Pi only). motion: OpenCV background "
                             "subtraction, labels every moving blob 'car'; a CPU "
                             "stand-in for running the pipeline off the Pi")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="path to a .hef network")
    parser.add_argument("--labels", default=DEFAULT_LABELS, help="path to a labels file")
    parser.add_argument("-c", "--confidence", type=float, default=0.5,
                        help="minimum detection score (0-1)")
    parser.add_argument("--width", type=int, help="display width (default: 1280, or the video's own)")
    parser.add_argument("--height", type=int, help="display height (default: 720, or the video's own)")
    parser.add_argument("--headless", action="store_true",
                        help="no preview window; log detections to stdout")
    parser.add_argument("--no-track", action="store_true",
                        help="detect only; no IDs, speed or unique counts")
    parser.add_argument("--zones", help="lane zone config, e.g. config/int-04.json")
    parser.add_argument("--mqtt-host", help="publish state to this MQTT broker "
                        "(needs --zones and paho-mqtt; off by default)")
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--neighbours", action="store_true",
                        help="subscribe to the neighbours linked in the --zones config "
                             "on the --mqtt-host broker, so the advisory log can show "
                             "coordinated advice. Without paho-mqtt or links it says so "
                             "and runs local only")
    parser.add_argument("--advise-every", type=float, default=DEFAULT_EVERY_S,
                        metavar="SECONDS",
                        help="log a recommended green split to stderr this often "
                             "(needs --zones with a 'timing' section; 0 = off). "
                             f"Log only: never drives a signal. Default {DEFAULT_EVERY_S:g}")

    source = parser.add_argument_group("video file input")
    source.add_argument("--video", help="read from a video file instead of the camera")
    source.add_argument("--realtime", action="store_true",
                        help="play a video at its own frame rate rather than as fast as possible")
    source.add_argument("--loop", action="store_true", help="restart the video when it ends")
    source.add_argument("--save", help="write an annotated video to this path")
    source.add_argument("--max-frames", type=int, help="stop after this many frames")
    return parser.parse_args()


def open_writer(path: str, size: tuple[int, int], fps: float):
    """A VideoWriter for `path`, picking a codec the container will accept."""
    fourcc = cv2.VideoWriter_fourcc(*("MJPG" if path.lower().endswith(".avi") else "mp4v"))
    writer = cv2.VideoWriter(path, fourcc, fps, size)
    if not writer.isOpened():
        raise RuntimeError(
            f"Could not open {path} for writing. Try an .avi extension, which "
            "uses MJPG and is available in every OpenCV build."
        )
    return writer


def make_detector(args):
    """The detector --detector names, imported only when chosen."""
    if args.detector == "motion":
        from aicam.detectors.motion_detector import MotionDetector
        # --model, --labels and -c are Hailo settings; motion has no classes or
        # confidence to filter on.
        return MotionDetector()

    from aicam.detectors.hailo_detector import HailoDetector
    return HailoDetector(
        model_path=args.model,
        labels_path=args.labels,
        threshold=args.confidence,
    )


def build_pipeline(args, detector, processors):
    """Camera or video file, depending on --video."""
    explicit_size = (args.width, args.height) if args.width and args.height else None

    if args.video:
        pipeline = VideoPipeline(
            args.video, detector,
            display_size=explicit_size,
            processors=processors,
            realtime=args.realtime,
            loop=args.loop,
        )
        where = (f"{args.video}: {pipeline.native_size[0]}x{pipeline.native_size[1]} "
                 f"@ {pipeline.fps:.1f} fps")
        if pipeline.duration:
            where += f", {pipeline.duration:.0f}s"
        print(where, file=sys.stderr)
        return pipeline, pipeline.fps

    return CameraPipeline(
        detector,
        display_size=explicit_size or (1280, 720),
        processors=processors,
    ), 30.0


def main():
    args = parse_args()

    detector = make_detector(args)

    tracker = None if args.no_track else Tracker()
    processors = [] if tracker is None else [tracker]

    pipeline, fps = build_pipeline(args, detector, processors)

    monitor = publisher = client = None
    if args.zones:
        # Zones are drawn against one resolution and may be used at another.
        zone_map = ZoneMap.from_file(args.zones).scaled_to(pipeline.display_size)
        # The same config may carry the four calibration points; with them,
        # speeds become m/s and the "stopped" test uses a metric threshold.
        cfg = json.loads(Path(args.zones).read_text())
        zone_map_frame = tuple(cfg.get("frame_size", (1280, 720)))
        homography = None
        if "homography" in cfg:
            frame_size = tuple(cfg.get("frame_size", (1280, 720)))
            homography = Homography.from_config(cfg).scaled(
                frame_size, pipeline.display_size)
            if tracker is not None:
                tracker.homography = homography
                print("homography loaded: speeds in m/s", file=sys.stderr)
        # Stop lines are clicked on the same still as the zones, so they scale
        # the same way. Queue length in metres needs the homography too.
        fx = pipeline.display_size[0] / zone_map_frame[0]
        fy = pipeline.display_size[1] / zone_map_frame[1]
        stop_lines = {a: tuple((x * fx, y * fy) for x, y in sb.stop_line)
                      for a, sb in load_spillback(cfg).items()}
        monitor = DemandMonitor(zone_map, homography=homography, stop_lines=stop_lines)
        # Appended, so it runs after the tracker — it needs IDs to tell an
        # arrival from a vehicle it already counted, and speed to spot a queue.
        pipeline.processors.append(monitor)
        links, downstream = [], []
        if args.neighbours:
            from aicam.neighbours import load_downstream, load_links
            links, downstream = load_links(cfg), load_downstream(cfg)
            if not args.mqtt_host:
                print("--neighbours needs --mqtt-host: neighbour input off, "
                      "advice local only", file=sys.stderr)
                links, downstream = [], []
            elif not links and not downstream:
                print(f"--neighbours: no links or downstream in {args.zones}, "
                      "advice local only", file=sys.stderr)
        paho = None
        if args.mqtt_host:
            # Lazy, like the detectors: paho is not a dependency of the rest.
            try:
                import paho.mqtt.client as paho
            except ImportError:
                if not links and not downstream:
                    sys.exit("--mqtt-host needs paho-mqtt: "
                             ".venv/bin/python -m pip install paho-mqtt")
                # Neighbour input is optional by design (ARCHITECTURE.md 8):
                # losing it means local advice, not no advice.
                print("paho-mqtt not installed: not publishing, neighbour input off, "
                      "advice local only (.venv/bin/python -m pip install paho-mqtt)",
                      file=sys.stderr)
                links, downstream = [], []
        subscriber = None
        if paho is not None:
            from aicam.mqtt import MqttPublisher
            client = paho.Client(getattr(paho, "CallbackAPIVersion", None).VERSION2) \
                if hasattr(paho, "CallbackAPIVersion") else paho.Client()
            # The publisher sets the last will, which must precede connect.
            publisher = MqttPublisher(client, monitor)
            if links or downstream:
                from aicam.neighbours import MqttSubscriber, NeighbourState, load_timeout
                # Wall clock: message `t` is the neighbour's epoch time, so this
                # is right for the camera and for a video replayed live alike.
                subscriber = MqttSubscriber(
                    client, NeighbourState(timeout_s=load_timeout(cfg)), links, downstream)
                # Subscribe on every connect: a reconnect drops subscriptions.
                # *args covers paho 1.x and 2.x callback signatures.
                client.on_connect = lambda *_: subscriber.start()
                print(f"neighbour input on: {', '.join(subscriber.nodes)}",
                      file=sys.stderr)
            client.connect(args.mqtt_host, args.mqtt_port)
            client.loop_start()
            publisher.start()
            pipeline.processors.append(publisher)
        # After the monitor, which it reads. Log only: it has no output but stderr.
        advisor = make_advisory_logger(
            cfg, monitor, list(zone_map.approaches), args.advise_every,
            arrivals=subscriber.expected_arrivals if subscriber else None,
            fill=subscriber.downstream_fill if subscriber else None)
        if advisor is not None:
            pipeline.processors.append(advisor)
            print(f"advisory logging on, every {args.advise_every:g}s of source time "
                  "(log only, drives no signal)", file=sys.stderr)
        elif subscriber is not None:
            print("neighbour input has no consumer: the advisory log is off "
                  "(no 'timing' section or --advise-every 0)", file=sys.stderr)
        print(f"{len(zone_map)} zones from {args.zones}, approaches: "
              f"{', '.join(zone_map.approaches)}", file=sys.stderr)
        if tracker is None:
            print("--no-track with --zones: queue lengths yes, arrival rates no.",
                  file=sys.stderr)

    # Annotating a saved video needs the display image even with no window.
    want_display = not args.headless or bool(args.save)
    writer = open_writer(args.save, pipeline.display_size, fps) if args.save else None

    running = True

    def handle_sigint(_signum, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, handle_sigint)

    with pipeline:
        pipeline.start()

        last_report = time.monotonic()
        frames_since_report = 0
        total = 0

        for frame in pipeline.frames(want_display=want_display):
            if not running:
                break

            if want_display:
                if monitor is not None:
                    draw_zones(frame.display, monitor.zones)
                draw_detections(frame.display, frame.detections)
                if writer is not None:
                    writer.write(frame.display)

            if args.headless:
                for det in frame.detections:
                    track_id = det.extra.get("track_id", "-")
                    print(f"[{frame.index}] #{track_id} {det.label} {det.score:.2f} "
                          f"({det.x0},{det.y0})-({det.x1},{det.y1})")
            else:
                cv2.imshow(WINDOW_NAME, frame.display)
                key = cv2.waitKey(1) & 0xFF
                if key == 27 or key == ord("q"):  # Escape or q
                    running = False

            total += 1
            if args.max_frames and total >= args.max_frames:
                break

            frames_since_report += 1
            now = time.monotonic()
            if now - last_report >= 5:
                rate = frames_since_report / (now - last_report)
                report = f"{rate:.1f} FPS, {len(frame.detections)} objects"
                if tracker is not None:
                    # Unique objects since startup, not a per-frame headcount.
                    totals = ", ".join(
                        f"{n} {label}" for label, n in sorted(tracker.counts.items())
                    )
                    report += f" | {len(tracker.confirmed_tracks)} tracked"
                    if totals:
                        report += f" | seen: {totals}"
                print(report, file=sys.stderr)
                if monitor is not None:
                    print(json.dumps(monitor.snapshot()), file=sys.stderr)
                last_report = now
                frames_since_report = 0

    if writer is not None:
        writer.release()
        print(f"Wrote {total} frames to {args.save}")
    if not args.headless:
        cv2.destroyAllWindows()
    if tracker is not None and tracker.counts:
        print("Unique objects: " + ", ".join(
            f"{n} {label}" for label, n in sorted(tracker.counts.items())))

    if monitor is not None:
        print("Final state: " + json.dumps(monitor.snapshot()))
        for approach in monitor.zones.approaches:
            split = monitor.turning_split(approach)
            if split:
                # Learned from what vehicles were observed to do, not assumed.
                shares = ", ".join(f"{m} {s:.0%}" for m, s in split.items())
                print(f"Turning split, approach {approach}: {shares}")
    if publisher is not None:
        publisher.stop()
        client.loop_stop()
    print("Stopped.")


if __name__ == "__main__":
    main()
