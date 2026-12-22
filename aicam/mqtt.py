"""MQTT state publisher — the Phase 2 thin waist (ARCHITECTURE.md 5, docs/mqtt-schema.md).

Nothing here imports an MQTT library: the publisher takes any object with
`will_set(topic, payload, qos, retain)` and `publish(topic, payload, qos, retain)`,
which is the paho-mqtt client's shape. That keeps the tests brokerless and the
Pi's apt-only dependency rule intact.

Like everything else the vision side does, this only reports. It never
touches signal hardware.
"""

import json
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from aicam.demand import DemandMonitor
from aicam.detection import Frame

SCHEMA_VERSION = 1


class MqttClient(Protocol):
    def will_set(self, topic: str, payload: str, qos: int = 0, retain: bool = False): ...
    def publish(self, topic: str, payload: str, qos: int = 0, retain: bool = False): ...


@dataclass
class Bounds:
    """Sanity limits per approach. A reading beyond them is a fault, not traffic.

    Our choices, not standards: a saturated lane passes ~30 veh/min, so 60/min
    on an approach is already generous; retune per junction.
    """

    max_queue: int = 80
    max_rate_per_min: float = 60.0
    max_clearance_s: float = 300.0
    # Delay is vehicle-seconds summed over the queue: 80 vehicles each waiting
    # ~4 minutes. Queue metres: storage beyond 500 m is not a real approach.
    max_delay_s: float = 20000.0
    max_queue_m: float = 500.0


def topic_for(node: str, leaf: str) -> str:
    return f"traffic/{node.lower()}/{leaf}"


def health_payload(node: str, health: str) -> str:
    return json.dumps({"v": SCHEMA_VERSION, "node": node, "health": health},
                      separators=(",", ":"))


def plausible(ap: dict, bounds: Bounds) -> bool:
    return all(
        0 <= a["q"] <= bounds.max_queue
        and 0 <= a["r"] <= bounds.max_rate_per_min
        and 0 <= a["c"] <= bounds.max_clearance_s
        # Optional: older nodes omit them. "m" is null when unmeasured.
        and ("d" not in a or 0 <= a["d"] <= bounds.max_delay_s)
        and ("m" not in a or a["m"] is None or 0 <= a["m"] <= bounds.max_queue_m)
        for a in ap.values()
    )


def build_message(node: str, wall_t: float, seq: int, approaches: dict[str, dict],
                  bounds: Bounds | None = None) -> dict:
    """The state message as a dict. Implausible readings yield health "fault"
    and no `ap` block, so a neighbour cannot act on them."""
    msg = {"v": SCHEMA_VERSION, "node": node, "t": round(wall_t, 1), "seq": seq}
    if plausible(approaches, bounds or Bounds()):
        msg["health"] = "ok"
        msg["ap"] = approaches
    else:
        msg["health"] = "fault"
    return msg


def encode(msg: dict) -> str:
    return json.dumps(msg, separators=(",", ":"))


def _median(xs: list[float]) -> float:
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


class MqttPublisher:
    """Processor: publishes the monitor's state at most `interval` seconds apart.

    Run it after DemandMonitor. Rate limiting uses frame (source) time, as the
    rest of the pipeline does; `clock` supplies wall-clock epoch for `t`.
    Construct it BEFORE connecting the client: MQTT only accepts a last will
    prior to connect.
    """

    def __init__(self, client: MqttClient, monitor: DemandMonitor,
                 interval: float = 1.0, bounds: Bounds | None = None,
                 clock: Callable[[], float] = time.time):
        self.client = client
        self.monitor = monitor
        self.interval = interval
        self.bounds = bounds or Bounds()
        self.clock = clock
        self.node = monitor.zones.site or "unknown"
        self.seq = 0
        self._last: float | None = None
        self.rejected = 0
        # Fires on the broker if we vanish: neighbours see "offline" at once.
        client.will_set(topic_for(self.node, "health"),
                        health_payload(self.node, "offline"), qos=1, retain=True)

    def start(self) -> None:
        """Call after the client connects: announces we are alive (retained)."""
        self.client.publish(topic_for(self.node, "health"),
                            health_payload(self.node, "ok"), qos=1, retain=True)

    def stop(self) -> None:
        """Clean shutdown; the last will only fires on an unclean one."""
        self.client.publish(topic_for(self.node, "health"),
                            health_payload(self.node, "offline"), qos=1, retain=True)

    def __call__(self, frame: Frame) -> None:
        if self._last is not None and frame.timestamp - self._last < self.interval:
            return
        self._last = frame.timestamp

        speeds: dict[str, list[float]] = {}
        for det in frame.detections:
            if (det.extra.get("confirmed") and det.extra.get("speed_unit") == "m/s"
                    and det.extra.get("approach")):
                speeds.setdefault(det.extra["approach"], []).append(det.extra["speed"])

        m = self.monitor
        ap = {}
        for a in m.zones.approaches:
            entry = {"q": m.queue(a), "r": round(m.rate(a), 1),
                     "c": round(m.clearance_seconds(a), 1),
                     "d": round(m.delay(a), 1)}
            qm = m.queue_m(a)
            entry["m"] = None if qm is None else round(qm, 1)
            if speeds.get(a):
                entry["s"] = round(_median(speeds[a]), 1)
            ap[a] = entry

        self.seq += 1
        msg = build_message(self.node, self.clock(), self.seq, ap, self.bounds)
        if msg["health"] != "ok":
            self.rejected += 1
        self.client.publish(topic_for(self.node, "state"), encode(msg), qos=0, retain=False)
