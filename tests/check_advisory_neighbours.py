"""Log-only advisory with neighbour input: fake MQTT client and clock, no broker, no paho."""
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.advisory_log import make_advisory_logger
from aicam.detection import Frame
from aicam.mqtt import build_message, encode, health_payload
from aicam.neighbours import MqttSubscriber, NeighbourState, load_links, load_timeout

path = Path(__file__).resolve().parent.parent / "config" / "int-04.example.json"
cfg = json.loads(path.read_text())

T0 = 1753180800.0  # epoch time of the first frame, as a neighbour's NTP clock would read it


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


class FakeMonitor:
    """DemandMonitor's read side: e busier than n, nothing queued."""
    start = 0.0
    def clearance_seconds(self, a): return {"e": 20.0, "n": 10.0}[a]
    def rate(self, a): return {"e": 10.0, "n": 5.0}[a]
    def delay(self, a): return 0.0
    def queue_m(self, a): return None


def int03_state(t, seq, r_e):
    return encode(build_message("INT-03", t, seq, {"e": {"q": 3, "r": r_e, "c": 8.0}}))


# The example config links INT-03's e approach to our n (0.6) and e (0.3).
links = load_links(cfg)
clk = Clock(T0)
client = FakeClient()
sub = MqttSubscriber(client, NeighbourState(timeout_s=load_timeout(cfg), clock=clk), links)
sub.start()
assert ("traffic/int-03/state", 0) in client.subs, client.subs

out = io.StringIO()
log = make_advisory_logger(cfg, FakeMonitor(), ["e", "n"], every_s=10, out=out,
                           arrivals=sub.expected_arrivals)

# 25 s at 10 fps. The subscriber's clock follows the frames (T0 + frame time),
# so staleness is measured on the same timeline as the log. INT-03 sends once a
# second for the first 12 s, with a platoon of 30 veh/min on its e approach,
# then goes silent.
seq = 0
for i in range(251):
    t = i / 10
    clk.t = T0 + t
    if i % 10 == 0 and t <= 12:
        seq += 1
        client.deliver("traffic/int-03/state", int03_state(T0 + t, seq, r_e=30.0))
    log(Frame(image=None, index=i, timestamp=t))

lines = out.getvalue().splitlines()
assert [l.split()[1] for l in lines] == ["t=10.0s", "t=20.0s"], lines
fresh, stale = lines
# 0.6 x 30 = 18 veh/min on n beats the local 5; 0.3 x 30 = 9 on e does not beat 10.
assert " coordinated " in fresh and "neighbour platoon raised n)" in fresh, fresh
print("ok: fresh neighbour gives coordinated advice:", fresh)
# Last message at 12 s; at 20 s it is 8 s old, past the 3 s timeout.
assert " local " in stale and "no fresh neighbour data" in stale, stale
print("ok: silent neighbour goes stale, advice falls back to local:", stale)

# The platoon moves green toward n compared with the local split.
def greens(line):
    return {p.split()[0]: float(p.split()[1].rstrip("s"))
            for p in line.split(": ", 1)[1].split(" (")[0].split(", ")}
assert greens(fresh)["n"] > greens(stale)["n"], (fresh, stale)
print("ok: coordinated split gives n more green")

# An offline health message drops the neighbour at once, even with a fresh state.
client.deliver("traffic/int-03/state", int03_state(clk.t, seq + 1, r_e=30.0))
assert sub.expected_arrivals(), "fresh state not taken"
assert " coordinated " in log.line(clk.t - T0)
client.deliver("traffic/int-03/health", health_payload("INT-03", "offline"))
assert " local " in log.line(clk.t - T0)
print("ok: an offline neighbour gives local advice")

# No arrivals callable: always local, as before.
plain = make_advisory_logger(cfg, FakeMonitor(), ["e", "n"], every_s=10)
assert " local " in plain.line(10.0)
print("ok: without neighbour input the advice is local")
