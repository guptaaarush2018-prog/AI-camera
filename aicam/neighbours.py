"""MQTT subscriber side: neighbours' state in, expected arrivals out.

The receiving half of the Phase 2 thin waist (ARCHITECTURE.md 5 and 8,
docs/mqtt-schema.md). A node listens to the neighbours named in its links,
keeps the latest good message from each, drops anything stale, faulty or
offline, and turns what is left into expected arrivals per minute on its own
approaches. Every failure here ends in "no neighbour input", which is
ARCHITECTURE.md's local-adaptive fallback.

Like the publisher, nothing imports an MQTT library: the subscriber takes any
object with `subscribe(topic, qos)` and an assignable `on_message(client,
userdata, msg)` callback, which is paho-mqtt's shape.
"""

import json
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from aicam.mqtt import SCHEMA_VERSION, Bounds, plausible, topic_for

HEALTH_VALUES = ("ok", "fault", "offline")


@dataclass
class StateMsg:
    """A state message that passed parse_message."""

    node: str
    t: float
    seq: int
    health: str
    ap: dict[str, dict[str, float]] = field(default_factory=dict)


@dataclass
class HealthMsg:
    """A message from the retained health topic."""

    node: str
    health: str


def _num(x: Any) -> bool:
    # bool is an int in Python; a true/false queue length is malformed.
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def parse_message(payload: bytes | str, bounds: Bounds | None = None
                  ) -> StateMsg | HealthMsg | None:
    """Validate one payload. Returns None for anything malformed; never raises.

    A state message is checked against the same Bounds as the publisher: a
    neighbour running older code, or a tampered one, must not get past us with
    readings its own node would have rejected.
    """
    try:
        msg = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(msg, dict) or msg.get("v") != SCHEMA_VERSION:
        return None
    node, health = msg.get("node"), msg.get("health")
    if not isinstance(node, str) or not node or health not in HEALTH_VALUES:
        return None

    if "t" not in msg and "seq" not in msg:
        return HealthMsg(node, health)

    t, seq = msg.get("t"), msg.get("seq")
    if not _num(t) or not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        return None
    if health != "ok":
        # fault carries no ap by design; offline only comes on the health topic.
        return StateMsg(node, float(t), seq, health) if health == "fault" else None

    ap = msg.get("ap")
    if not isinstance(ap, dict) or not ap:
        return None
    for name, a in ap.items():
        if not isinstance(name, str) or not isinstance(a, dict):
            return None
        if not all(_num(a.get(k)) for k in ("q", "r", "c")):
            return None
        if "s" in a and not _num(a["s"]):
            return None
    if not plausible(ap, bounds or Bounds()):
        return None
    return StateMsg(node, float(t), seq, health, ap)


class NeighbourState:
    """Latest usable state per neighbour.

    `timeout_s` defaults to 3 s. ARCHITECTURE.md 8 says "expires after timeout"
    without a number; at 1 msg/s, 3 s tolerates two lost messages in a row and
    still drops a dead neighbour well inside one signal phase. Our choice.

    Ages come from the message's own `t` against our clock: both nodes run NTP
    (ARCHITECTURE.md, clock synchronization), and a message delayed in a queue
    somewhere is as stale as one never sent. A `t` more than `max_future_s`
    ahead of us means a clock fault, and the message is dropped.
    """

    def __init__(self, timeout_s: float = 3.0, max_future_s: float = 2.0,
                 bounds: Bounds | None = None,
                 clock: Callable[[], float] = time.time):
        self.timeout_s = timeout_s
        self.max_future_s = max_future_s
        self.bounds = bounds or Bounds()
        self.clock = clock
        self._latest: dict[str, StateMsg] = {}
        self._offline: set[str] = set()
        self.rejected = 0

    def ingest(self, payload: bytes | str) -> bool:
        """Feed one raw payload. True if it changed what we hold."""
        msg = parse_message(payload, self.bounds)
        if msg is None:
            self.rejected += 1
            return False
        if isinstance(msg, HealthMsg):
            if msg.health == "offline":
                self._offline.add(msg.node)
                self._latest.pop(msg.node, None)
            elif msg.health == "ok":
                self._offline.discard(msg.node)
            return True

        if msg.node in self._offline:
            return False
        if msg.t - self.clock() > self.max_future_s:
            self.rejected += 1
            return False
        prev = self._latest.get(msg.node)
        # Newer if either counter moved forward: a higher seq is normal, a lower
        # seq with a later t is a reboot. Both older (or equal) is a duplicate
        # or a message overtaken in transit.
        if prev is not None and msg.seq <= prev.seq and msg.t <= prev.t:
            return False
        self._latest[msg.node] = msg
        return True

    def fresh(self, node: str) -> StateMsg | None:
        """The neighbour's state if it is usable now: healthy and in date."""
        m = self._latest.get(node)
        if m is None or m.health != "ok" or node in self._offline:
            return None
        if self.clock() - m.t > self.timeout_s:
            return None
        return m


@dataclass
class Link:
    """Traffic leaving a neighbour's approach that reaches one of ours.

    `share` is the fraction of that approach's arrivals that end up on
    `to_approach` here: the neighbour's turning split toward us, less anything
    that leaves the road in between. Site configuration, measured or estimated
    by the engineer, not something this code guesses.
    """

    from_node: str
    from_approach: str
    to_approach: str
    share: float = 1.0


def expected_arrivals(state: NeighbourState, links: list[Link]) -> dict[str, float]:
    """Expected arrivals per minute on each of our approaches, from fresh neighbours.

    Sum over links of share x the neighbour approach's arrival rate `r`.
    An approach is left out entirely when none of its links has fresh data,
    so the caller can tell "no information" (fall back to local adaptive) from
    "neighbours say nothing is coming" (0.0). A partly fresh approach counts
    only its fresh links: an underestimate, which errs toward local control.
    """
    out: dict[str, float] = {}
    for ln in links:
        m = state.fresh(ln.from_node)
        if m is None or ln.from_approach not in m.ap:
            continue
        out[ln.to_approach] = out.get(ln.to_approach, 0.0) + ln.share * m.ap[ln.from_approach]["r"]
    return {a: round(r, 2) for a, r in out.items()}


class MqttSubscriber:
    """Wires a client to a NeighbourState for the neighbours named in `links`.

    Takes a connected paho-shaped client; nothing here imports paho.
    """

    def __init__(self, client: Any, state: NeighbourState, links: list[Link]):
        self.client = client
        self.state = state
        self.links = links
        self.nodes = sorted({ln.from_node for ln in links})
        client.on_message = self._on_message

    def start(self) -> None:
        """Subscribe; call after connect (and again after a reconnect)."""
        for node in self.nodes:
            self.client.subscribe(topic_for(node, "state"), qos=0)
            self.client.subscribe(topic_for(node, "health"), qos=1)

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        # The topic says who it should be from; a payload naming someone else
        # is malformed or spoofed, and is dropped.
        parts = str(msg.topic).split("/")
        parsed = parse_message(msg.payload, self.state.bounds)
        if (len(parts) != 3 or parsed is None
                or topic_for(parsed.node, parts[2]) != msg.topic
                or parts[2] != ("health" if isinstance(parsed, HealthMsg) else "state")):
            self.state.rejected += 1
            return
        self.state.ingest(msg.payload)

    def expected_arrivals(self) -> dict[str, float]:
        return expected_arrivals(self.state, self.links)
