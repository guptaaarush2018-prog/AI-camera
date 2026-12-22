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
        if "d" in a and not _num(a["d"]):
            return None
        if "m" in a and a["m"] is not None and not _num(a["m"]):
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


def load_links(cfg: dict[str, Any]) -> list[Link]:
    """Links from a site config's optional `neighbours` section.

    No section means no links: the site runs on local adaptive control alone.
    Anything malformed raises ValueError rather than being skipped, because a
    silently dropped link looks exactly like "neighbours say nothing is coming".

    `to_approach` must be an approach drawn in the config's own zones. The
    neighbour's `from_approach` is in their naming, so it is not checkable here.
    Shares out of one neighbour approach may not add up past 1: that traffic
    cannot arrive in two places at once, so a sum over 1 is a typo that would
    overstate demand.
    """
    sec = cfg.get("neighbours")
    if sec is None:
        return []
    if not isinstance(sec, dict):
        raise ValueError("neighbours: must be an object")
    raw = sec.get("links", [])
    if not isinstance(raw, list):
        raise ValueError("neighbours.links: must be a list")
    ours = {z["approach"] for z in cfg.get("zones", [])}
    me = sec.get("node") or cfg.get("site")
    links: list[Link] = []
    seen: set[tuple[str, str, str]] = set()
    totals: dict[tuple[str, str], float] = {}
    for i, d in enumerate(raw):
        where = f"neighbours.links[{i}]"
        if not isinstance(d, dict):
            raise ValueError(f"{where}: must be an object")
        for k in ("from_node", "from_approach", "to_approach"):
            if not isinstance(d.get(k), str) or not d[k]:
                raise ValueError(f"{where}: {k} must be a non-empty string")
        share = d.get("share", 1.0)
        if isinstance(share, bool) or not isinstance(share, (int, float)) \
                or not 0.0 <= share <= 1.0:
            raise ValueError(f"{where}: share must be a number in [0, 1], got {share!r}")
        if d["from_node"] == me:
            raise ValueError(f"{where}: from_node {me!r} is this site itself")
        if d["to_approach"] not in ours:
            raise ValueError(f"{where}: to_approach {d['to_approach']!r} has no zone "
                             f"(approaches: {sorted(ours)})")
        key = (d["from_node"], d["from_approach"], d["to_approach"])
        if key in seen:
            raise ValueError(f"{where}: duplicate link {key}")
        seen.add(key)
        src = key[:2]
        totals[src] = totals.get(src, 0.0) + float(share)
        if totals[src] > 1.0 + 1e-9:
            raise ValueError(f"{where}: shares from {src[0]}/{src[1]} add up to "
                             f"{totals[src]:.2f}, over 1")
        links.append(Link(d["from_node"], d["from_approach"], d["to_approach"], float(share)))
    return links


def load_timeout(cfg: dict[str, Any], default: float = 3.0) -> float:
    """`neighbours.timeout_s`, the stale-state limit, or `default` if unset."""
    v = (cfg.get("neighbours") or {}).get("timeout_s", default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        raise ValueError(f"neighbours.timeout_s must be a positive number, got {v!r}")
    return float(v)


@dataclass
class Downstream:
    """A neighbour approach that our green on `from_approach` feeds.

    The reverse of a Link: traffic leaving our `from_approach` queues next at
    `to_node`'s `to_approach` (their naming). `limit_m` is that queue's
    storage, the road between the two stop lines, less a car length or so:
    when their queue reaches back this far, our green toward it has nowhere to
    go and fills our junction. Site configuration, like `share`: the neighbour
    does not publish its limits.
    """

    from_approach: str
    to_node: str
    to_approach: str
    limit_m: float


def load_downstream(cfg: dict[str, Any]) -> list[Downstream]:
    """Entries from the optional `neighbours.downstream` list; none means [].

    Malformed entries raise, for the same reason as `load_links`: a dropped
    entry looks like "the road ahead is clear".

    Also checked against `links` (see `check_directions`): the one overlap that
    is a mistake raises here. Sharing a node, or one of our approaches, with a
    link is normal on a two-way road and is allowed.
    """
    sec = cfg.get("neighbours")
    if sec is None:
        return []
    if not isinstance(sec, dict):
        raise ValueError("neighbours: must be an object")
    raw = sec.get("downstream", [])
    if not isinstance(raw, list):
        raise ValueError("neighbours.downstream: must be a list")
    ours = {z["approach"] for z in cfg.get("zones", [])}
    me = sec.get("node") or cfg.get("site")
    out: list[Downstream] = []
    seen: set[tuple[str, str, str]] = set()
    for i, d in enumerate(raw):
        where = f"neighbours.downstream[{i}]"
        if not isinstance(d, dict):
            raise ValueError(f"{where}: must be an object")
        for k in ("from_approach", "to_node", "to_approach"):
            if not isinstance(d.get(k), str) or not d[k]:
                raise ValueError(f"{where}: {k} must be a non-empty string")
        lim = d.get("limit_m")
        if not _num(lim) or lim <= 0:
            raise ValueError(f"{where}: limit_m must be a number over 0, got {lim!r}")
        if d["to_node"] == me:
            raise ValueError(f"{where}: to_node {me!r} is this site itself")
        if d["from_approach"] not in ours:
            raise ValueError(f"{where}: from_approach {d['from_approach']!r} has no zone "
                             f"(approaches: {sorted(ours)})")
        key = (d["from_approach"], d["to_node"], d["to_approach"])
        if key in seen:
            raise ValueError(f"{where}: duplicate entry {key}")
        seen.add(key)
        out.append(Downstream(*key, float(lim)))
    check_directions(load_links(cfg), out)
    return out


def check_directions(links: list[Link], downstream: list[Downstream]) -> None:
    """Reject a neighbour approach that is both a source and a destination.

    A neighbour's approach is an inbound road at their junction. `links` name
    approaches whose traffic leaves them for us; `downstream` names approaches
    our traffic joins. One approach cannot do both, so the same (node, approach)
    on both sides is a contradiction, usually an approach named from the wrong
    end. Allowed, because a two-way road needs them: the same neighbour node in
    both lists with different approaches, and one of our approaches fed by a
    link and also feeding a downstream entry.
    """
    src = {(ln.from_node, ln.from_approach) for ln in links}
    for i, ds in enumerate(downstream):
        if (ds.to_node, ds.to_approach) in src:
            raise ValueError(
                f"neighbours.downstream[{i}]: {ds.to_node}/{ds.to_approach} is also a "
                f"source in neighbours.links; one approach cannot both send traffic to "
                f"us and receive ours")


def downstream_fill(state: NeighbourState, downstream: list[Downstream]) -> dict[str, float]:
    """How full the road ahead of each of our approaches is, from fresh neighbours.

    Neighbour queue `m` over `limit_m`, the largest where one approach feeds
    several (one full exit is enough to block the box). Approaches with no
    fresh neighbour, or whose neighbour sends `m: null`, are left out: unknown
    is not empty, but it is not a reason to hold green either, so the advice
    stays local. The neighbour's `d` is not read; see advise().
    """
    out: dict[str, float] = {}
    for ds in downstream:
        m = state.fresh(ds.to_node)
        if m is None or ds.to_approach not in m.ap:
            continue
        q = m.ap[ds.to_approach].get("m")
        if q is None:
            continue
        out[ds.from_approach] = max(out.get(ds.from_approach, 0.0), q / ds.limit_m)
    return {a: round(f, 3) for a, f in out.items()}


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
    """Wires a client to a NeighbourState for the neighbours named in `links`
    and `downstream`.

    Takes a connected paho-shaped client; nothing here imports paho.
    """

    def __init__(self, client: Any, state: NeighbourState, links: list[Link],
                 downstream: list[Downstream] | None = None):
        self.client = client
        self.state = state
        self.links = links
        self.downstream = list(downstream or [])
        self.nodes = sorted({ln.from_node for ln in links}
                            | {ds.to_node for ds in self.downstream})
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

    def downstream_fill(self) -> dict[str, float]:
        return downstream_fill(self.state, self.downstream)
