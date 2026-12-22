"""Queue length, arrival rate and turning counts, per lane.

This is the stage that turns tracked objects into the numbers a signal
controller actually consumes, and it is the last piece of Phase 1. Run it as a
processor *after* the Tracker — it needs stable IDs to tell an arrival from a
vehicle it has already counted, and speed to tell a queue from moving traffic.
"""

import math
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from aicam.detection import Detection, Frame
from aicam.zones import Point, Zone, ZoneMap

if TYPE_CHECKING:
    from aicam.homography import Homography

# See ARCHITECTURE.md 6.3. A saturated lane discharges roughly 1800 vehicles
# per hour of green — one every two seconds — after about two seconds of
# start-up lost time while the queue reacts to the change.
SATURATION_HEADWAY = 2.0
STARTUP_LOST_TIME = 2.0

# Below these speeds an object counts as stopped, keyed by the unit the tracker
# reports in `extra["speed_unit"]`. 1 m/s (3.6 km/h) is walking pace: a car
# creeping up a queue is still queued, and detector jitter on a parked box at
# 10-50 m stays well under it. Our choice, not a standard; retune on footage.
# The pixel figure is only a fallback for an uncalibrated camera and has to be
# retuned per mounting (ARCHITECTURE.md 4.3).
STOPPED_BELOW_M_S = 1.0
STOPPED_BELOW_PX_S = 15.0
STOPPED_BELOW = {"m/s": STOPPED_BELOW_M_S, "px/s": STOPPED_BELOW_PX_S}

RATE_WINDOW_S = 60.0

# How long a waiting vehicle may move, or go unseen, before its wait is over.
# A tracker's speed on a parked box jitters, and a lorry can hide a car for a
# few frames; without this, one noisy frame would wipe out ninety seconds of
# waiting. Long enough to ride out that noise, short enough that a car which
# really drove off on green stops counting within a second. Our choice.
DELAY_GRACE_S = 1.0


@dataclass
class ZoneDemand:
    """What one lane currently looks like."""

    zone: Zone
    present: int = 0            # vehicles in the zone right now
    queue: int = 0              # of those, how many are stopped
    queue_pcu: float = 0.0      # the queue weighted by vehicle size
    total: int = 0              # unique vehicles since startup
    arrivals: deque = field(default_factory=deque)   # timestamps, recent only
    delay: float = 0.0          # vehicle-seconds waited by the current queue
    queued_at: list = field(default_factory=list)    # ground points of the queue

    def rate_per_min(self, elapsed: float) -> float:
        """Arrivals per minute, given how long we have actually been watching."""
        if elapsed <= 0:
            return 0.0
        return len(self.arrivals) / elapsed * 60.0

    @property
    def clearance_seconds(self) -> float:
        """How much green this queue needs — the currency from 6.3.

        Seconds, not vehicles: it is what green time is measured in, and it
        already accounts for a lorry costing more of the junction than a car.
        """
        if self.queue == 0:
            return 0.0
        return STARTUP_LOST_TIME + self.queue_pcu * SATURATION_HEADWAY


class DemandMonitor:
    """Measures demand per lane, per approach, from tracked detections."""

    def __init__(
        self,
        zones: ZoneMap,
        stopped_below: dict[str, float] | None = None,
        window: float = RATE_WINDOW_S,
        delay_grace: float = DELAY_GRACE_S,
        homography: "Homography | None" = None,
        stop_lines: dict[str, tuple[Point, Point]] | None = None,
    ):
        """`stopped_below` overrides the per-unit thresholds above, e.g.
        `{"m/s": 0.5}`. The unit comes from each detection, so a monitor can
        never compare metres with a pixel threshold by mistake.

        `homography` (scaled to display pixels) and `stop_lines` (approach ->
        two display-pixel points on its stop line) together give `queue_m`.
        Without both, queue length in metres is simply not reported."""
        self.zones = zones
        self.homography = homography
        self.stop_lines = dict(stop_lines or {})
        self.stopped_below = {**STOPPED_BELOW, **(stopped_below or {})}
        self.window = window
        self.delay_grace = delay_grace

        self.demand = {z.name: ZoneDemand(z) for z in zones.zones}
        self.now = 0.0
        # Rates divide by how long we have been watching, which is not the same
        # as the timestamp: the camera's clock starts at an arbitrary large
        # number, so dividing by `now` would report a rate of nearly zero.
        self.start: float | None = None
        # (zone name, track id) pairs already counted, so a vehicle sitting in
        # a queue for ninety seconds is one arrival rather than 2700.
        self._counted: set[tuple[str, int]] = set()
        # (zone name, track id) -> [stopped since, last seen stopped], for
        # vehicles currently waiting. See `delay`.
        self._waiting: dict[tuple[str, int], list[float]] = {}

    def __call__(self, frame: Frame) -> None:
        self.update(frame.detections, frame.timestamp)

    @property
    def elapsed(self) -> float:
        """Seconds of observation, capped at the rate window."""
        if self.start is None:
            return 0.0
        return min(self.now - self.start, self.window)

    def update(self, detections: list[Detection], timestamp: float) -> None:
        self.now = timestamp
        if self.start is None:
            self.start = timestamp

        for d in self.demand.values():
            d.present = d.queue = 0
            d.queue_pcu = 0.0
            d.delay = 0.0
            d.queued_at = []
            while d.arrivals and timestamp - d.arrivals[0] > self.window:
                d.arrivals.popleft()

        for det in detections:
            # The ground-contact point, not the box centre: at an angle the
            # middle of a lorry sits over the next lane along.
            zone = self.zones.zone_for(det.ground)
            if zone is None:
                continue

            det.extra["zone"] = zone.name
            det.extra["approach"] = zone.approach
            det.extra["movement"] = zone.movement

            track_id = det.extra.get("track_id")
            # The tracker's min_hits exists to reject single-frame false
            # positives; demand has to honour it, or a flicker becomes a
            # vehicle in the counts. Without a tracker, take what we are given.
            if track_id is not None and not det.extra.get("confirmed", False):
                continue

            d = self.demand[zone.name]
            d.present += 1

            if track_id is not None:
                key = (zone.name, track_id)
                if key not in self._counted:
                    self._counted.add(key)
                    d.total += 1
                    d.arrivals.append(timestamp)

            unit = det.extra.get("speed_unit", "px/s")
            if det.extra.get("speed", 0.0) < self.stopped_below[unit]:
                d.queue += 1
                d.queue_pcu += self.zones.pcu_for(det.label)
                d.queued_at.append(det.ground)
                if track_id is not None:
                    # Without an ID there is no telling this frame's stopped
                    # car from the last one's, so it cannot accumulate a wait.
                    w = self._waiting.setdefault((zone.name, track_id), [timestamp, timestamp])
                    w[1] = timestamp

        # A wait ends once the vehicle has moved or vanished for longer than
        # the grace period; until then it keeps counting.
        for key, (since, last) in list(self._waiting.items()):
            if timestamp - last > self.delay_grace:
                del self._waiting[key]
            else:
                self.demand[key[0]].delay += timestamp - since

    # ── Per-approach roll-ups ───────────────────────────────────────────
    def by_approach(self, approach: str) -> list[ZoneDemand]:
        return [self.demand[z.name] for z in self.zones.by_approach(approach)]

    def queue(self, approach: str) -> int:
        return sum(d.queue for d in self.by_approach(approach))

    def rate(self, approach: str) -> float:
        return sum(d.rate_per_min(self.elapsed) for d in self.by_approach(approach))

    def clearance_seconds(self, approach: str) -> float:
        """Green needed to clear this approach — the longest of its lanes.

        Lanes discharge in parallel, so an approach is ready when its slowest
        lane is, not when the sum of them would be.
        """
        return max((d.clearance_seconds for d in self.by_approach(approach)), default=0.0)

    def delay(self, approach: str) -> float:
        """Accumulated delay on this approach, in vehicle-seconds (6.3).

        The sum, over every vehicle waiting in the approach's lanes now, of
        how long it has been stopped there. A vehicle starts waiting the first
        frame it counts as queued, and stops when it moves off or vanishes for
        longer than `delay_grace`: so when the approach gets green and its
        queue discharges, its delay falls back to zero without the monitor
        having to know the signal state. Summed across lanes, not the maximum
        as for clearance: every waiting vehicle is delay, whichever lane.

        It grows on its own while an approach is ignored, which is why it, not
        a count, should decide who gets green. Unweighted by PCU: a lorry
        driver waits as long as a car driver. Needs track IDs; without a
        tracker it stays zero.
        """
        return sum(d.delay for d in self.by_approach(approach))

    def queue_m(self, approach: str) -> float | None:
        """How far back the queue reaches, in metres from the stop line.

        The ground-plane distance from the approach's stop line to the farthest
        stopped vehicle in its lanes. This is the spillback measure of
        ARCHITECTURE.md 6.3, not a demand score: gaps between cars count here
        because they take up road all the same. It measures to the vehicle's
        ground point, so it can fall short by up to a vehicle length; the
        advisory's override fraction allows for that. None without a
        homography or a stop line for this approach, because a pixel length
        means nothing against a distance in metres; 0.0 with nobody queued.
        """
        line = self.stop_lines.get(approach)
        if self.homography is None or line is None:
            return None
        a, b = (self.homography.to_ground(p) for p in line)
        return max((_to_segment(self.homography.to_ground(p), a, b)
                    for d in self.by_approach(approach) for p in d.queued_at),
                   default=0.0)

    def turning_split(self, approach: str) -> dict[str, float]:
        """Observed share of each movement, learned from what vehicles did.

        Dedicated lanes only — a shared lane cannot tell you which way its
        vehicles intended to go, so including it would invent a number. This is
        the self-updating turning-movement count from ARCHITECTURE.md 4.3.
        """
        counts: dict[str, int] = {}
        for d in self.by_approach(approach):
            if not d.zone.shared:
                counts[d.zone.movement] = counts.get(d.zone.movement, 0) + d.total
        total = sum(counts.values())
        if not total:
            return {}
        return {move: n / total for move, n in sorted(counts.items())}

    def snapshot(self) -> dict:
        """The state this node would publish — see ARCHITECTURE.md 5.

        Rates are vehicles per minute. `delay_s` is accumulated delay in
        vehicle-seconds; `queue_m` is metres back from the stop line, None
        (JSON null) when there is no homography or stop line to measure with.
        """
        return {
            "node": self.zones.site or "unknown",
            "t": round(self.now, 2),
            "queue": {a: self.queue(a) for a in self.zones.approaches},
            "rate": {a: round(self.rate(a), 1) for a in self.zones.approaches},
            "clearance_s": {
                a: round(self.clearance_seconds(a), 1) for a in self.zones.approaches
            },
            "delay_s": {a: round(self.delay(a), 1) for a in self.zones.approaches},
            "queue_m": {a: None if (q := self.queue_m(a)) is None else round(q, 1)
                        for a in self.zones.approaches},
            "health": "ok",
        }


def _to_segment(p: Point, a: Point, b: Point) -> float:
    """Distance from point p to segment ab, in whatever units they share."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    seg = dx * dx + dy * dy
    t = 0.0 if seg == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / seg))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


@dataclass(frozen=True)
class Spillback:
    """Where an approach's queue is measured from, and how far it may reach.

    `stop_line` is two points in the config's `frame_size` pixels, clicked on
    the same still as the zones. `limit_m` is the storage the queue has before
    it blocks something: usually the distance back to the upstream junction,
    or to a side road or bus stop that would block first. A site fact the
    engineer measures, so it lives in config.
    """

    stop_line: tuple[Point, Point]
    limit_m: float


def load_spillback(cfg: dict[str, Any]) -> dict[str, Spillback]:
    """Per-approach spillback settings from a site config's `spillback` section.

    No section means no queue-length override anywhere. Anything malformed
    raises ValueError rather than being skipped: a dropped entry would read as
    "this queue can never block the upstream junction".
    """
    sec = cfg.get("spillback")
    if sec is None:
        return {}
    if not isinstance(sec, dict):
        raise ValueError("spillback: must be an object")
    ours = {z["approach"] for z in cfg.get("zones", [])}
    out: dict[str, Spillback] = {}
    for a, d in sec.items():
        if a.startswith("_"):
            continue                        # _comment
        where = f"spillback.{a}"
        if a not in ours:
            raise ValueError(f"{where}: no zone has approach {a!r}")
        if not isinstance(d, dict):
            raise ValueError(f"{where}: must be an object")
        line = d.get("stop_line")
        try:
            pts = tuple((float(x), float(y)) for x, y in line)
        except (TypeError, ValueError):
            raise ValueError(f"{where}.stop_line: must be two [x, y] points")
        if len(pts) != 2 or pts[0] == pts[1] or not all(map(math.isfinite, sum(pts, ()))):
            raise ValueError(f"{where}.stop_line: must be two distinct [x, y] points")
        lim = d.get("limit_m")
        if isinstance(lim, bool) or not isinstance(lim, (int, float)) \
                or not math.isfinite(lim) or lim <= 0:
            raise ValueError(f"{where}.limit_m: must be a number over 0, got {lim!r}")
        out[a] = Spillback((pts[0], pts[1]), float(lim))
    return out
