# MQTT state message (schema version 1)

Implements the thin waist from ARCHITECTURE.md section 5. Code: `aicam/mqtt.py`
(publisher) and `aicam/neighbours.py` (subscriber); checks: `tests/check_mqtt.py`
and `tests/check_mqtt_subscriber.py`.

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
 "ap":{"n":{"q":7,"r":4.2,"c":16.0,"s":6.1,"d":84.5,"m":22.4},
       "e":{"q":12,"r":9.8,"c":26.0,"d":210.0,"m":null}}}
```

| Field | Meaning |
|---|---|
| `v` | schema version, 1 |
| `node` | site id |
| `t` | wall-clock epoch seconds (NTP), for neighbours to expire stale state |
| `seq` | counter since start; a gap means a lost message, a reset means a reboot |
| `health` | `ok`, `fault` (readings rejected, see below), or `offline` (last will only) |
| `ap` | per approach: `q` queued vehicles, `r` arrivals per minute, `c` green seconds to clear (the 6.3 currency), `s` median speed in m/s (left out when speeds are px/s, since pixels are not a speed), `d` accumulated delay in vehicle-seconds (sum over waiting vehicles of time stopped, ARCHITECTURE.md 6.3), `m` queue length in metres from the stop line to the farthest stopped vehicle, `null` when unmeasured (no homography or stop line; 0.0 means measured and nobody queued) |

`d` and `m` were added without a version bump: both are optional, so a
subscriber must accept messages without them (ours does), and a publisher
without calibration sends `"m":null`. A reader must not treat null as 0.

About 180 bytes of compact JSON for two approaches, ~290 for four, at 1 msg/s.
That is above ARCHITECTURE.md's 100 bytes/s CBOR figure; the budget
two-approach test fails above 256 bytes. CBOR and signing are follow-ups (below), and CBOR
should bring it back near 100.

The platoon block from the architecture sketch is not here: it needs the
Phase 3 advisory logic.

## Sanity bounds

A reading outside the bounds is rejected, not clamped (ARCHITECTURE.md 8:
"no intersection sees 900 vehicles a minute"). The node publishes
`{"v":1,"node":..,"t":..,"seq":..,"health":"fault"}` with no `ap`, so neighbours
fall back to local-adaptive instead of trusting it. Defaults, in `Bounds`:
queue <= 80 per approach, rate <= 60 per minute per approach, clearance <= 300 s, delay 0..20000 vehicle-seconds, queue length null or 0..500 m.
These are our choices; change them in config for a given junction.

## Receiving side

`aicam/neighbours.py`. Every rule below ends in "no neighbour input", which is
the local-adaptive fallback in ARCHITECTURE.md 8.

- `parse_message` checks version, node, health, types and the same `Bounds` as
  the publisher. Anything malformed returns `None`; it never raises.
- The topic must match the payload's `node` and kind (state or health), or the
  message is dropped as spoofed or misrouted.
- `NeighbourState` keeps the latest message per node. A message replaces the
  held one if its `seq` is higher or its `t` is later (a lower `seq` with a later
  `t` is a reboot). Older or equal on both counts is a duplicate or arrived out
  of order, and is ignored.
- Stale after 3 s by default, measured as our clock minus the message's `t`.
  The architecture gives no number; at 1 msg/s, 3 s tolerates two lost messages
  in a row. A `t` more than 2 s in our future is a clock fault and is dropped.
- `fault` makes a node unavailable until its next `ok` state. `offline` on the
  health topic drops its state and ignores further state until health says `ok`.

### Expected arrivals

Site config lists links: neighbour node, neighbour approach, our approach, and
`share`, the fraction of that approach's traffic that reaches ours (the
neighbour's turning split toward us, measured or estimated by the engineer).
It is the optional `neighbours` section of the site JSON, read by
`load_links` / `load_timeout` in `aicam/neighbours.py`:

```json
"neighbours": {
  "timeout_s": 3.0,
  "links": [
    {"from_node": "INT-03", "from_approach": "e", "to_approach": "n", "share": 0.6}
  ]
}
```

`share` defaults to 1. Bad input raises `ValueError` instead of being skipped: a
dropped link would read as "nothing is coming". Rules: `share` in [0, 1];
`to_approach` must be an approach with a zone in the same file; no duplicate
links; shares out of one neighbour approach add up to at most 1; a link may
not come from this site itself (`node`, else `site`). `from_approach` is in the
neighbour's naming and is not checked. No section means no links. Checks:
`tests/check_links_config.py`.

```
expected arrivals/min on our approach A = sum over links into A of share x r
```

An approach with no fresh link is left out of the result, so "no information"
is distinguishable from "nothing coming" (0.0). An approach with some fresh
links counts only those, which underestimates and so leans toward local control.
It uses `r` only. The queue length `m` is read separately, through the site
config's `neighbours.downstream` entries: `downstream_fill()` gives, for each of
our approaches, the neighbour's `m` over the storage limit we configured for
that road (the fuller one if an approach feeds several). A null `m` or a stale
neighbour leaves the approach out. The advisory holds an approach to min green
at 0.8. `d` is not used by a receiver; see `advise()` for why.

Direction rule. A neighbour's approach is an inbound road at their junction.
`links` name approaches whose traffic comes to us; `downstream` names approaches
our traffic joins. One approach cannot do both, so `load_downstream` raises when
the same neighbour node and approach is a `links` source and a `downstream`
destination (`check_directions`), which usually means an approach named from the
wrong end. A two-way road is allowed: the same node in both lists with different
approaches, or one of our approaches fed by a link and also feeding a downstream
entry. `config/int-04.example.json` does this with INT-05: it sends us traffic
on its `w` approach and receives ours on its `e` approach.

## Follow-ups

- Signed messages (ARCHITECTURE.md 8). Not done: needs a key-management decision.
- CBOR on the wire.
- Subscriber wired into `main.py`: waits for the Phase 3 advisory, the only consumer.
- Link config is loaded but not yet passed to a subscriber from `main.py` (see above).
- Tested only with a fake client. Mosquitto is not installed here and `paho-mqtt`
  is not a dependency yet.
