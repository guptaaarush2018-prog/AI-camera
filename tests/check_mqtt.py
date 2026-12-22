"""MQTT publisher checks with a fake client: no broker, no paho."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.demand import DemandMonitor
from aicam.detection import Detection, Frame
from aicam.homography import Homography
from aicam.mqtt import Bounds, MqttPublisher, build_message
from aicam.zones import Zone, ZoneMap

PIX = [(500, 300), (780, 300), (1000, 700), (300, 700)]
PIX2 = [(1100, 100), (1270, 100), (1270, 300), (1100, 300)]


class FakeClient:
    def __init__(self):
        self.wills, self.sent = [], []

    def will_set(self, topic, payload, qos=0, retain=False):
        self.wills.append((topic, payload, qos, retain))

    def publish(self, topic, payload, qos=0, retain=False):
        self.sent.append((topic, payload, qos, retain))


def car(i):
    d = Detection("car", 0.9, 600, 600, 640, 650)
    d.extra.update(track_id=i, confirmed=True, speed=0.0, speed_unit="m/s")
    return d


def setup():
    zm = ZoneMap([Zone("nb", "n", "through", tuple(PIX)),
                  Zone("eb", "e", "through", tuple(PIX2))],
                 frame_size=(1280, 720), site="INT-04")
    mon = DemandMonitor(zm)
    client = FakeClient()
    pub = MqttPublisher(client, mon, interval=1.0, clock=lambda: 1753180800.4)
    return mon, client, pub


def frame_at(mon, t, n_cars=3):
    dets = [car(i) for i in range(n_cars)]
    mon.update(dets, t)
    return Frame(None, int(t * 10), t, dets)


mon, client, pub = setup()
# last will
assert len(client.wills) == 1
topic, payload, qos, retain = client.wills[0]
assert topic == "traffic/int-04/health" and retain and qos == 1
assert json.loads(payload)["health"] == "offline"
pub.start()
assert json.loads(client.sent[-1][1])["health"] == "ok" and client.sent[-1][3]
print("ok: last will set, retained online announcement")

# fields and size
client.sent.clear()
pub(frame_at(mon, 100.0))
topic, payload, qos, retain = client.sent[0]
msg = json.loads(payload)
assert topic == "traffic/int-04/state" and not retain
assert msg["v"] == 1 and msg["node"] == "INT-04" and msg["seq"] == 1
assert msg["t"] == 1753180800.4 and msg["health"] == "ok"
assert msg["ap"]["n"]["q"] == 3 and msg["ap"]["n"]["s"] == 0.0
assert set(msg["ap"]["n"]) == {"q", "r", "c", "s", "d", "m"}
assert msg["ap"]["n"]["d"] >= 0.0 and msg["ap"]["n"]["m"] is None  # no homography: null
assert len(payload) <= 256, len(payload)
print(f"ok: message fields, {len(payload)} bytes")

# rate limit: 10 fps for 3 s -> ~3 messages, not 30
client.sent.clear()
for k in range(1, 31):
    pub(frame_at(mon, 100.0 + k / 10))
assert 2 <= len(client.sent) <= 4, len(client.sent)
seqs = [json.loads(p)["seq"] for _, p, _, _ in client.sent]
assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
print(f"ok: rate limit, {len(client.sent)} messages from 30 frames")

# px/s speeds are not published as speeds
mon2, client2, pub2 = setup()
f = frame_at(mon2, 5.0)
for d in f.detections:
    d.extra["speed_unit"] = "px/s"
pub2(f)
assert "s" not in json.loads(client2.sent[0][1])["ap"]["n"]
print("ok: px/s speed left out")

# sanity bounds
bad = build_message("INT-04", 1.0, 1, {"n": {"q": 5, "r": 900.0, "c": 10.0}})
assert bad["health"] == "fault" and "ap" not in bad
assert build_message("INT-04", 1.0, 1, {"n": {"q": 5, "r": 4.0, "c": 10.0}})["health"] == "ok"
assert build_message("INT-04", 1.0, 1, {"n": {"q": 500, "r": 4.0, "c": 10.0}})["health"] == "fault"
mon3, client3, pub3 = setup()
pub3.bounds = Bounds(max_queue=2)
pub3(frame_at(mon3, 1.0, n_cars=3))
m3 = json.loads(client3.sent[0][1])
assert m3["health"] == "fault" and "ap" not in m3 and pub3.rejected == 1
print("ok: implausible readings rejected")

# delay and queue metres: bounds, null allowed, round trip
ok = {"q": 5, "r": 4.0, "c": 10.0}
for extra, health in [({"d": 12.5, "m": 20.0}, "ok"), ({"d": 0.0, "m": None}, "ok"),
                      ({"d": -1.0}, "fault"), ({"m": -0.1}, "fault"),
                      ({"m": 501.0}, "fault"), ({"d": 1e9}, "fault")]:
    assert build_message("INT-04", 1.0, 1, {"n": {**ok, **extra}})["health"] == health, extra
mon4 = DemandMonitor(ZoneMap([Zone("nb", "n", "through", tuple(PIX))],
                             frame_size=(1280, 720), site="INT-04"),
                     homography=Homography.from_points(
                         [(0, 0), (1000, 0), (1000, 1000), (0, 1000)],
                         [(0, 100), (100, 100), (100, 0), (0, 0)]),
                     stop_lines={"n": ((500, 720), (900, 720))})
c4 = FakeClient()
MqttPublisher(c4, mon4, clock=lambda: 1.0)(frame_at(mon4, 1.0))
a4 = json.loads(c4.sent[0][1])["ap"]["n"]
assert isinstance(a4["m"], float) and a4["m"] > 0 and a4["d"] >= 0, a4
print("ok: delay and queue_m published, bounded, null when unmeasured")

# clean stop
client.sent.clear()
pub.stop()
assert json.loads(client.sent[0][1])["health"] == "offline"
print("all MQTT checks passed")
