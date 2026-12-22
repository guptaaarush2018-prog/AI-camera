# MQTT state message (schema version 1)

Implements the thin waist from ARCHITECTURE.md section 5. Code: `aicam/mqtt.py`,
checks: `tests/check_mqtt.py`.

## Topics

| Topic | Retained | QoS | Content |
|---|---|---|---|
| `traffic/<node>/state` | no | 0 | the state message below, about once a second |
| `traffic/<node>/health` | yes | 1 | `{"v":1,"node":"INT-04","health":"ok"}` on start; the broker publishes `"offline"` here via the last will if the node drops |

`<node>` is the site name lowercased (`INT-04` -> `int-04`). A state message is
not retained: an old one must not look current to a late subscriber. The
retained health topic is what tells a new subscriber whether the node is alive.

## State message

```json
{"v":1,"node":"INT-04","t":1753180800.4,"seq":812,"health":"ok",
 "ap":{"n":{"q":7,"r":4.2,"c":16.0,"s":6.1},"e":{"q":12,"r":9.8,"c":26.0}}}
```

| Field | Meaning |
|---|---|
| `v` | schema version, 1 |
| `node` | site id |
| `t` | wall-clock epoch seconds (NTP), for neighbours to expire stale state |
| `seq` | counter since start; a gap means a lost message, a reset means a reboot |
| `health` | `ok`, `fault` (readings rejected, see below), or `offline` (last will only) |
| `ap` | per approach: `q` queued vehicles, `r` arrivals per minute, `c` green seconds to clear (the 6.3 currency), `s` median speed in m/s (left out when speeds are px/s, since pixels are not a speed) |

About 130 bytes of compact JSON for two approaches, ~190 for four, at 1 msg/s.
That is above ARCHITECTURE.md's 100 bytes/s CBOR figure; the budget
test fails above 256 bytes. CBOR and signing are follow-ups (below), and CBOR
should bring it back near 100.

The platoon block from the architecture sketch is not here: it needs the
Phase 3 advisory logic.

## Sanity bounds

A reading outside the bounds is rejected, not clamped (ARCHITECTURE.md 8:
"no intersection sees 900 vehicles a minute"). The node publishes
`{"v":1,"node":..,"t":..,"seq":..,"health":"fault"}` with no `ap`, so neighbours
fall back to local-adaptive instead of trusting it. Defaults, in `Bounds`:
queue <= 80 per approach, rate <= 60 per minute per approach, clearance <= 300 s.
These are our choices; change them in config for a given junction.

## Follow-ups

- Signed messages (ARCHITECTURE.md 8). Not done: needs a key-management decision.
- CBOR on the wire.
- Subscriber side: stale-state timeout of neighbours.
- Tested only with a fake client. Mosquitto is not installed here and `paho-mqtt`
  is not a dependency yet.
