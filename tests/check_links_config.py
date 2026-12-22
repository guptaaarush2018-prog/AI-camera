"""Neighbour link config checks: load the example, reject bad input, use the links."""
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aicam.mqtt import build_message, encode
from aicam.neighbours import (Downstream, Link, NeighbourState, downstream_fill,
                              expected_arrivals, load_downstream, load_links, load_timeout)
from aicam.zones import ZoneMap

T0 = 1753180800.0
path = Path(__file__).resolve().parent.parent / "config" / "int-04.example.json"
cfg = json.loads(path.read_text())

links = load_links(cfg)
assert len(links) == 3 and links[0] == Link("INT-03", "e", "n", 0.6)
assert load_timeout(cfg) == 3.0 and load_timeout({}) == 3.0
ZoneMap.from_file(path)  # zone loading ignores the new section
print("ok: example config loads", len(links), "links")

# optional section
nocfg = {k: v for k, v in cfg.items() if k != "neighbours"}
assert load_links(nocfg) == [] and load_links({**nocfg, "neighbours": {}}) == []
# share defaults to 1
d = copy.deepcopy(cfg)
d["neighbours"]["links"] = [{"from_node": "INT-03", "from_approach": "e", "to_approach": "n"}]
assert load_links(d)[0].share == 1.0
print("ok: missing section means no links, share defaults to 1")


def rejects(mutate, word):
    c = copy.deepcopy(cfg)
    mutate(c)
    try:
        load_links(c)
    except ValueError as e:
        assert word in str(e), (word, str(e))
        return
    raise AssertionError(f"accepted bad config ({word})")


L = lambda c: c["neighbours"]["links"]
rejects(lambda c: L(c)[0].update(share=1.5), "share")
rejects(lambda c: L(c)[0].update(share=-0.1), "share")
rejects(lambda c: L(c)[0].update(share="half"), "share")
rejects(lambda c: L(c)[0].update(share=True), "share")
rejects(lambda c: L(c)[0].update(to_approach="s"), "no zone")
rejects(lambda c: L(c)[0].update(from_node=""), "from_node")
rejects(lambda c: L(c).pop(0).__class__ and L(c).append(dict(L(c)[0])), "duplicate")
rejects(lambda c: L(c)[1].update(share=0.5), "over 1")   # 0.6 + 0.5 from INT-03/e
rejects(lambda c: L(c)[0].update(from_node="INT-04"), "itself")
rejects(lambda c: L(c).append("x"), "must be an object")
rejects(lambda c: c["neighbours"].update(links={}), "list")
rejects(lambda c: c.update(neighbours=[]), "object")
try:
    load_timeout({"neighbours": {"timeout_s": 0}})
    raise AssertionError("accepted timeout 0")
except ValueError:
    pass
print("ok: bad input is rejected with a clear message")

# exactly 1.0 across two links is allowed, with float noise
d = copy.deepcopy(cfg)
d["neighbours"]["links"] = [
    {"from_node": "INT-03", "from_approach": "e", "to_approach": "n", "share": 0.1},
    {"from_node": "INT-03", "from_approach": "e", "to_approach": "e", "share": 0.9}]
assert len(load_links(d)) == 2

# loaded links drive expected_arrivals
st = NeighbourState(clock=lambda: T0 + 1)
msg = encode(build_message("INT-03", T0, 1, {"e": {"q": 2, "r": 10.0, "c": 6.0}}))
assert st.ingest(msg)
out = expected_arrivals(st, links)
assert out == {"n": 6.0, "e": 3.0}, out   # INT-05 has no data, so INT-05's link adds nothing
print("ok: expected arrivals from loaded links", out)

# downstream: the example loads, the section is optional, bad entries raise
ds = load_downstream(cfg)
assert ds == [Downstream("e", "INT-05", "e", 120.0)], ds
assert load_downstream(nocfg) == [] and load_downstream({**nocfg, "neighbours": {}}) == []


def rejects_ds(mutate, word):
    c = copy.deepcopy(cfg)
    mutate(c)
    try:
        load_downstream(c)
    except ValueError as e:
        assert word in str(e), (word, str(e))
        return
    raise AssertionError(f"accepted bad downstream ({word})")


S = lambda c: c["neighbours"]["downstream"]
rejects_ds(lambda c: S(c)[0].update(limit_m=0), "limit_m")
rejects_ds(lambda c: S(c)[0].update(limit_m=True), "limit_m")
rejects_ds(lambda c: S(c)[0].pop("limit_m"), "limit_m")
rejects_ds(lambda c: S(c)[0].update(from_approach="s"), "no zone")
rejects_ds(lambda c: S(c)[0].update(to_node="INT-04"), "itself")
rejects_ds(lambda c: S(c)[0].update(to_approach=""), "to_approach")
rejects_ds(lambda c: S(c).append(dict(S(c)[0])), "duplicate")
rejects_ds(lambda c: c["neighbours"].update(downstream={}), "list")
print("ok: downstream entries load and bad ones raise")

# links vs downstream: the example's two-way INT-05 (w in, e out) is legal; the
# same neighbour approach as both source and destination is not
import copy
c = copy.deepcopy(cfg)
c["neighbours"]["downstream"].append({"from_approach": "n", "to_node": "INT-03", "to_approach": "w", "limit_m": 60})
assert len(load_downstream(c)) == 2  # INT-03 is a link source for e only: legal
rejects_ds(lambda c: S(c)[0].update(to_approach="w"), "also a source")  # INT-05/w
rejects_ds(lambda c: S(c).append({"from_approach": "n", "to_node": "INT-03",
                                  "to_approach": "e", "limit_m": 60}), "also a source")
rejects_ds(lambda c: S(c).append({"from_approach": "n", "to_node": "INT-05",
                                  "to_approach": "w", "limit_m": 60}), "downstream[1]")
print("ok: links and downstream may share a node or our approach, not a neighbour approach")

# fill = their m / our limit, the fuller exit wins, null m and stale data say nothing
two = ds + [Downstream("e", "INT-03", "w", 50.0)]
st = NeighbourState(clock=lambda: T0 + 1)
assert downstream_fill(st, two) == {}
st.ingest(encode(build_message("INT-05", T0, 1, {"e": {"q": 9, "r": 4.0, "c": 20.0, "m": 60.0}})))
assert downstream_fill(st, two) == {"e": 0.5}
st.ingest(encode(build_message("INT-03", T0, 1, {"w": {"q": 9, "r": 4.0, "c": 20.0, "m": 45.0}})))
assert downstream_fill(st, two) == {"e": 0.9}
nul = NeighbourState(clock=lambda: T0 + 1)
nul.ingest(encode(build_message("INT-05", T0, 1, {"e": {"q": 9, "r": 4.0, "c": 20.0, "m": None}})))
assert downstream_fill(nul, ds) == {}
late = NeighbourState(clock=lambda: T0 + 10)
late.ingest(encode(build_message("INT-05", T0, 1, {"e": {"q": 9, "r": 4.0, "c": 20.0, "m": 110.0}})))
assert downstream_fill(late, ds) == {}
print("ok: downstream fill from fresh neighbours only")
