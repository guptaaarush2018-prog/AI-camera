"""Phase 3 advisory: a recommended green split per approach.

Turns local demand (DemandMonitor) and neighbours' expected arrivals
(aicam/neighbours.py) into green seconds per approach for one cycle. It is a
*recommendation* for the safety layer, which may reject it (ARCHITECTURE.md 4.1
and 7). Nothing here is safety logic: min/max green are inputs from that layer,
clamped to so the advice is usable, but the safety layer still enforces them.
Clearance intervals (amber, all-red) are also an input, never computed here.

Pure: no I/O, no clock reads. Timestamps are passed in, so a test can make
neighbour data stale without sleeping.

Every failure path ends at local adaptive control (ARCHITECTURE.md 8): no
links, no fresh neighbour, or stale neighbour data all give `source="local"`.
"""

import math
from dataclasses import dataclass, field
from typing import Any

from aicam.demand import SATURATION_HEADWAY

# The same stale cutoff as NeighbourState's default. Checked again here in case
# the caller hands over arrivals it computed some time ago.
NEIGHBOUR_TIMEOUT_S = 3.0

# Accumulated delay that doubles an approach's claim on green, in
# vehicle-seconds: one vehicle waiting a minute, or two waiting thirty seconds.
# With it, the minor road from ARCHITECTURE.md 6.3 (two vehicles, ninety
# seconds each: need 6 s, weight 4) outranks a main road whose ten vehicles
# just arrived (need 22 s, weight about 1). Our choice, not a standard; an
# engineer tuning for fairness against throughput should overrule it.
DELAY_SCALE_S = 60.0


@dataclass(frozen=True)
class ApproachDemand:
    """What one approach needs, in the units DemandMonitor reports.

    `clearance_s` is DemandMonitor.clearance_seconds(approach): green needed to
    clear the standing queue (ARCHITECTURE.md 6.3). `rate_per_min` is
    DemandMonitor.rate(approach): vehicles arriving per minute. `delay_s` is
    DemandMonitor.delay(approach): vehicle-seconds already waited; leave it
    at zero to split on clearance and arrivals alone.
    """

    clearance_s: float
    rate_per_min: float
    delay_s: float = 0.0


@dataclass(frozen=True)
class GreenLimits:
    """Per-approach bounds, from the safety layer's own configuration."""

    min_green: float
    max_green: float


@dataclass
class Recommendation:
    """Green seconds per approach for one cycle, and why."""

    green: dict[str, float]
    source: str                 # "coordinated" or "local"
    reason: str
    cycle_s: float
    intergreen_s: float
    # Demand in green-seconds per approach, before splitting; for logs.
    need_s: dict[str, float] = field(default_factory=dict)
    # The delay multiplier applied to each need; all 1.0 when nobody waits.
    weight: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"green": self.green, "source": self.source, "reason": self.reason,
                "cycle_s": self.cycle_s, "intergreen_s": self.intergreen_s,
                "need_s": self.need_s, "weight": self.weight}


def _num(v: Any, name: str, lo: float = 0.0) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < lo:
        raise ValueError(f"{name} must be a finite number >= {lo}, got {v!r}")
    return float(v)


def advise(
    demand: dict[str, ApproachDemand],
    limits: dict[str, GreenLimits],
    cycle_s: float,
    *,
    intergreen_s: float = 0.0,
    neighbour_arrivals: dict[str, float] | None = None,
    neighbours_at: float | None = None,
    now: float | None = None,
    timeout_s: float = NEIGHBOUR_TIMEOUT_S,
    headway_s: float = SATURATION_HEADWAY,
    delay_scale_s: float = DELAY_SCALE_S,
) -> Recommendation:
    """Split `cycle_s - intergreen_s` seconds of green across the approaches.

    Each approach needs its queue's clearance time plus the green to discharge
    what arrives during one cycle (arrivals x saturation headway). The split is
    proportional to that need, then clamped to min/max green with the remainder
    redistributed, so the greens always add up to the available time.

    `neighbour_arrivals` is `expected_arrivals(...)`: vehicles per minute on our
    approaches. Where present it replaces the local rate if larger: a platoon a
    neighbour has seen is demand we have not seen yet. Taking the larger rather
    than the sum avoids counting the same cars twice once they reach us.
    `neighbours_at` is when those arrivals were computed; with `now`, it lets
    stale data be ignored. Give both or neither.

    Accumulated delay (`ApproachDemand.delay_s`) then weights each need by
    `1 + delay_s / delay_scale_s`. Need says how much green a queue would use;
    delay says whose turn it is (ARCHITECTURE.md 6.3), and because it grows
    while an approach is passed over, it shifts the share toward a starved
    approach without a separate starvation rule. With no delay anywhere every
    weight is 1 and the split is the unweighted one. The clamps still apply
    after weighting, so delay can never push an approach past max green.

    Raises ValueError on bad input or an infeasible cycle (the minimums do not
    fit, or the maximums cannot fill it). Raising rather than guessing is the
    safe answer: the caller falls back to the controller's own plan.
    """
    if not demand:
        raise ValueError("demand: no approaches")
    if set(limits) != set(demand):
        raise ValueError(f"limits approaches {sorted(limits)} do not match "
                         f"demand approaches {sorted(demand)}")
    cycle_s = _num(cycle_s, "cycle_s", 1e-9)
    intergreen_s = _num(intergreen_s, "intergreen_s")
    timeout_s = _num(timeout_s, "timeout_s", 1e-9)
    headway_s = _num(headway_s, "headway_s", 1e-9)
    delay_scale_s = _num(delay_scale_s, "delay_scale_s", 1e-9)
    avail = cycle_s - intergreen_s
    if avail <= 0:
        raise ValueError(f"intergreen_s {intergreen_s} leaves no green in a {cycle_s} s cycle")

    lo: dict[str, float] = {}
    hi: dict[str, float] = {}
    for a, lim in limits.items():
        lo[a] = _num(lim.min_green, f"{a}.min_green")
        hi[a] = _num(lim.max_green, f"{a}.max_green")
        if lo[a] > hi[a]:
            raise ValueError(f"{a}: min_green {lo[a]} is over max_green {hi[a]}")
    if sum(lo.values()) > avail + 1e-9:
        raise ValueError(f"minimum greens add up to {sum(lo.values())} s, "
                         f"over the {avail} s available")
    if sum(hi.values()) < avail - 1e-9:
        raise ValueError(f"maximum greens add up to {sum(hi.values())} s, "
                         f"under the {avail} s available")

    rates = {}
    weight = {}
    for a, d in demand.items():
        _num(d.clearance_s, f"{a}.clearance_s")
        rates[a] = _num(d.rate_per_min, f"{a}.rate_per_min")
        weight[a] = 1.0 + _num(d.delay_s, f"{a}.delay_s") / delay_scale_s

    source, reason = "local", "no neighbour links or no fresh neighbour data"
    if neighbour_arrivals:
        if (neighbours_at is None) != (now is None):
            raise ValueError("give both neighbours_at and now, or neither")
        unknown = set(neighbour_arrivals) - set(demand)
        if unknown:
            # Links are checked against our zones when loaded, so this is a
            # mismatch between config and caller; dropping it would look like
            # "nothing is coming".
            raise ValueError(f"neighbour arrivals for unknown approaches {sorted(unknown)}")
        for a, r in neighbour_arrivals.items():
            _num(r, f"neighbour_arrivals[{a}]")
        age = None if now is None else now - neighbours_at
        if age is not None and age > timeout_s:
            reason = f"neighbour data {age:.1f} s old, over {timeout_s} s: ignored"
        else:
            raised = sorted(a for a, r in neighbour_arrivals.items() if r > rates[a])
            for a in raised:
                rates[a] = float(neighbour_arrivals[a])
            source = "coordinated"
            reason = ("neighbour platoon raised " + ", ".join(raised) if raised
                      else "neighbour data fresh, below local rates")

    need = {a: demand[a].clearance_s + rates[a] / 60.0 * cycle_s * headway_s
            for a in demand}
    # Multiplying leaves a zero need at zero. In practice that cannot hide a
    # wait: DemandMonitor only counts delay for queued vehicles, and a queue
    # always has clearance time.
    green = _split({a: need[a] * weight[a] for a in need}, lo, hi, avail)
    if not any(need.values()):
        reason += "; no demand anywhere, split evenly"
    elif any(w != 1.0 for w in weight.values()):
        top = max(weight, key=lambda a: weight[a])
        reason += f"; delay weighting, most on {top} (x{weight[top]:.2f})"
    return Recommendation(green, source, reason, cycle_s, intergreen_s,
                          {a: round(v, 2) for a, v in need.items()},
                          {a: round(w, 3) for a, w in weight.items()})


def _split(need: dict[str, float], lo: dict[str, float], hi: dict[str, float],
           avail: float) -> dict[str, float]:
    """Proportional split clamped to [lo, hi], summing exactly to `avail`.

    Water-filling: clamp whatever falls outside its bounds, fix it, and share
    what is left among the rest in proportion to need. Each pass fixes at least
    one approach, so it ends within len(need) passes.
    """
    fixed: dict[str, float] = {}
    free = set(need)
    while free:
        left = avail - sum(fixed.values())
        w = {a: need[a] for a in free}
        total = sum(w.values())
        if total <= 0:
            w = {a: 1.0 for a in free}   # no demand: an even split
            total = float(len(free))
        trial = {a: left * w[a] / total for a in free}
        under = {a for a in free if trial[a] < lo[a]}
        over = {a for a in free if trial[a] > hi[a]}
        # Clamp only one side per pass: fixing the minimums first can push the
        # rest over their maximums, and the next pass sees that.
        clamp = under or over
        if not clamp:
            fixed.update(trial)
            break
        for a in clamp:
            fixed[a] = lo[a] if a in under else hi[a]
        free -= clamp
    # Round for the controller, then put the rounding residue on an approach
    # with room for it, so the total stays exact to 0.1 s.
    out = {a: round(v, 1) for a, v in fixed.items()}
    resid = round(avail - sum(out.values()), 1)
    if resid:
        for a in sorted(out, key=lambda a: -need[a]):
            if lo[a] <= out[a] + resid <= hi[a]:
                out[a] = round(out[a] + resid, 1)
                break
    return out


def demand_from_monitor(monitor: Any, approaches: list[str]) -> dict[str, ApproachDemand]:
    """Read ApproachDemand for each approach from a DemandMonitor."""
    return {a: ApproachDemand(monitor.clearance_seconds(a), monitor.rate(a),
                              monitor.delay(a))
            for a in approaches}
