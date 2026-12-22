"""MQTT subscriber checks with a fake client and clock: no broker, no paho."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.mqtt import build_message, encode, health_payload
from aicam.neighbours import (HealthMsg, Link, MqttSubscriber, NeighbourState,
                              StateMsg, parse_message)

T0 = 1753180800.0


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class FakeClient:
    def __init__(self):
        self.subs, self.on_message = [], None

    def subscribe(self, topic, qos=0):
        self.subs.append((topic, qos))

    def deliver(self, topic, payload):
        self.on_message(self, None, SimpleNamespace(topic=topic, payload=payload.encode()))


def state(node, t, seq, r_n=6.0, r_e=3.0):
    return encode(build_message(node, t, seq, {"n": {"q": 4, "r": r_n, "c": 10.0},
                                               "e": {"q": 2, "r": r_e, "c": 6.0}}))


# round trip from the publisher's own builder
m = parse_message(state("INT-04", T0, 7))
assert isinstance(m, StateMsg) and m.node == "INT-04" and m.seq == 7 and m.health == "ok"
assert m.ap["n"]["r"] == 6.0 and m.t == T0
h = parse_message(health_payload("INT-04", "offline"))
assert isinstance(h, HealthMsg) and h.health == "offline"
f = parse_message(encode(build_message("INT-04", T0, 8, {"n": {"q": 999, "r": 1, "c": 1}})))
assert isinstance(f, StateMsg) and f.health == "fault" and not f.ap
print("ok: round trip of state, health and fault messages")

# malformed input is rejected without raising
good = json.loads(state("INT-04", T0, 1))
bad = [b"", b"{", b"\xff\xfe", b"null", b"[1,2]", "not json",
       json.dumps({**good, "v": 2}), json.dumps({**good, "node": ""}),
       json.dumps({**good, "health": "great"}), json.dumps({**good, "seq": -1}),
       json.dumps({**good, "seq": True}), json.dumps({**good, "t": "now"}),
       json.dumps({k: v for k, v in good.items() if k != "ap"}),
       json.dumps({**good, "ap": {"n": {"q": 4, "r": "fast", "c": 1}}}),
       json.dumps({**good, "ap": {"n": {"q": 4, "c": 1}}}),
       json.dumps({**good, "ap": {"n": {"q": 4, "r": 900, "c": 1}}}),  # sanity bound
       json.dumps({**good, "ap": {"n": {"q": 4, "r": 1, "c": 1, "s": None}}}),
       '{"v":1,"node":"X","t":1e999,"seq":1,"health":"ok","ap":{"n":{"q":1,"r":1,"c":1}}}']
for p in bad:
    assert parse_message(p) is None, p
print(f"ok: {len(bad)} malformed payloads rejected")

# store: stale drop, out-of-order, duplicates, reboot
clk = Clock(T0)
ns = NeighbourState(clock=clk)
assert ns.ingest(state("INT-04", T0, 10))
assert ns.fresh("INT-04").seq == 10
assert not ns.ingest(state("INT-04", T0 - 1, 9))      # overtaken in transit
assert not ns.ingest(state("INT-04", T0, 10))         # duplicate
assert ns.fresh("INT-04").seq == 10
clk.t = T0 + 3.0
assert ns.fresh("INT-04") is not None                 # at the timeout: still fresh
clk.t = T0 + 3.1
assert ns.fresh("INT-04") is None                     # past it: dropped
assert ns.ingest(state("INT-04", T0 + 3.0, 1))        # reboot: seq reset, later t
assert ns.fresh("INT-04").seq == 1
assert not ns.ingest(state("INT-04", T0 + 10, 2))     # from the future: clock fault
assert ns.rejected == 1
print("ok: stale timeout, out-of-order, duplicate, reboot, future timestamp")

# fault and offline make a neighbour unavailable
ns = NeighbourState(clock=Clock(T0))
ns.ingest(state("INT-04", T0, 1))
ns.ingest(encode(build_message("INT-04", T0 + 0.5, 2, {"n": {"q": 999, "r": 1, "c": 1}})))
assert ns.fresh("INT-04") is None
ns.ingest(state("INT-04", T0 + 0.9, 3))
assert ns.fresh("INT-04") is not None                 # recovered
ns.ingest(health_payload("INT-04", "offline"))
assert ns.fresh("INT-04") is None
assert not ns.ingest(state("INT-04", T0 + 1.0, 4))    # ignored until it says ok
ns.ingest(health_payload("INT-04", "ok"))
assert ns.ingest(state("INT-04", T0 + 1.0, 4)) and ns.fresh("INT-04") is not None
print("ok: fault and offline neighbours unavailable, recovery on ok")

# subscriber wrapper with an injected client, and the weighting
clk = Clock(T0)
client = FakeClient()
links = [Link("INT-04", "e", "w", 0.5), Link("INT-06", "n", "w", 1.0),
         Link("INT-06", "e", "s", 0.25)]
sub = MqttSubscriber(client, NeighbourState(clock=clk), links)
sub.start()
assert ("traffic/int-04/state", 0) in client.subs and ("traffic/int-06/health", 1) in client.subs
assert len(client.subs) == 4
assert sub.expected_arrivals() == {}                  # nothing heard: no information
client.deliver("traffic/int-04/state", state("INT-04", T0, 1, r_e=8.0))
client.deliver("traffic/int-06/state", state("INT-06", T0, 1, r_n=6.0, r_e=4.0))
assert sub.expected_arrivals() == {"w": 0.5 * 8.0 + 6.0, "s": 1.0}, sub.expected_arrivals()
client.deliver("traffic/int-06/state", state("INT-04", T0 + 0.5, 2, r_e=40.0))  # wrong topic
client.deliver("traffic/int-04/state", "garbage")
assert sub.state.rejected == 2
assert sub.expected_arrivals()["w"] == 10.0
client.deliver("traffic/int-06/health", health_payload("INT-06", "offline"))
assert sub.expected_arrivals() == {"w": 4.0}          # s has no fresh link: absent
clk.t = T0 + 5
assert sub.expected_arrivals() == {}                  # all stale: local adaptive
print("ok: subscriber topics, weighting, stale and offline fall back")
# new fields round-trip; old messages without them still parse; bad ones are dropped
new = encode(build_message("INT-04", T0, 9, {"n": {"q": 4, "r": 6.0, "c": 10.0, "d": 30.5, "m": None}}))
mn = parse_message(new)
assert isinstance(mn, StateMsg) and mn.ap["n"]["d"] == 30.5 and mn.ap["n"]["m"] is None
old = json.dumps({"v": 1, "node": "INT-04", "t": T0, "seq": 10, "health": "ok",
                  "ap": {"n": {"q": 4, "r": 6.0, "c": 10.0}}})
assert isinstance(parse_message(old), StateMsg)
for bad in ({"d": "x"}, {"d": -5}, {"m": "far"}, {"m": 9999}, {"d": True}):
    pl = json.dumps({"v": 1, "node": "INT-04", "t": T0, "seq": 11, "health": "ok",
                     "ap": {"n": {"q": 4, "r": 6.0, "c": 10.0, **bad}}})
    assert parse_message(pl) is None, bad
print("ok: delay/queue_m accepted, old messages parse, bad values dropped")
print("all MQTT subscriber checks passed")
