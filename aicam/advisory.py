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

# Share of an approach's spillback limit at which its queue overrides the split.
# Below 1 for two reasons: the queue is measured to the last car's ground point,
# so it reads up to a vehicle length short, and a queue still growing at 80%
# will be at 100% before the next cycle's green arrives. Our choice; an
# engineer with short storage should raise or lower it per site.
OVERRIDE_AT = 0.8


@dataclass(frozen=True)
class ApproachDemand:
    """What one approach needs, in the units DemandMonitor reports.

    `clearance_s` is DemandMonitor.clearance_seconds(approach): green needed to
    clear the standing queue (ARCHITECTURE.md 6.3). `rate_per_min` is
    DemandMonitor.rate(approach): vehicles arriving per minute. `delay_s` is
    DemandMonitor.delay(approach): vehicle-seconds already waited; leave it
    at zero to split on clearance and arrivals alone. `queue_m` is
    DemandMonitor.queue_m(approach): how far back the queue reaches, in
    metres; None where it is not measured, which never triggers an override.
    """

    clearance_s: float
    rate_per_min: float
    delay_s: float = 0.0
    queue_m: float | None = None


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
    # Approaches whose queue reached the spillback override; empty if none.
    override: list[str] = field(default_factory=list)
    # Approaches held to min green because the neighbour queue they feed is full.
    held: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"green": self.green, "source": self.source, "reason": self.reason,
                "cycle_s": self.cycle_s, "intergreen_s": self.intergreen_s,
                "need_s": self.need_s, "weight": self.weight,
                "override": self.override, "held": self.held}


def _num(v: Any, name: str, lo: float = 0.0) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < lo:
        raise ValueError(f"{name} must be a finite number >= {lo}, got {v!r}")
    return float(v)


@dataclass(frozen=True)
class Timing:
    """Signal timing from a site config's `timing` section."""

    cycle_s: float
    intergreen_s: float
    limits: dict[str, GreenLimits]


def load_timing(cfg: dict[str, Any]) -> Timing | None:
    """Timing from a site config's optional `timing` section, or None.

    None means the caller keeps passing cycle, intergreen and limits to
    `advise()` by hand. These are the safety layer's numbers, copied here so the
    advice is usable; the safety layer still enforces its own. Malformed input
    raises ValueError rather than being defaulted: wrong limits would make the
    advice look valid while the safety layer rejects it.

    Every approach drawn in the zones needs limits, and no others may appear,
    since `advise()` requires limits and demand to cover the same approaches.
    The minimums plus intergreen must fit in the cycle, and the maximums plus
    intergreen must fill it: otherwise no split exists and `advise()` would
    raise the same error on every call. No single max green plus intergreen
    may be longer than the cycle either: that green could never run, so the
    limit is a typo, and the safety layer would reject advice that used it.
    """
    sec = cfg.get("timing")
    if sec is None:
        return None
    if not isinstance(sec, dict):
        raise ValueError("timing: must be an object")
    cycle = _timing_num(sec.get("cycle_s"), "timing.cycle_s", 1e-9)
    inter = _timing_num(sec.get("intergreen_s", 0.0), "timing.intergreen_s", 0.0)
    raw = sec.get("approaches")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("timing.approaches: must be a non-empty object")
    ours = {z["approach"] for z in cfg.get("zones", [])}
    if ours and set(raw) != ours:
        missing, extra = sorted(ours - set(raw)), sorted(set(raw) - ours)
        raise ValueError(f"timing.approaches: missing {missing}, no zone for {extra}"
                         if missing and extra else
                         f"timing.approaches: missing {missing}" if missing else
                         f"timing.approaches: no zone for {extra}")
    limits: dict[str, GreenLimits] = {}
    for a, d in raw.items():
        where = f"timing.approaches.{a}"
        if not isinstance(d, dict):
            raise ValueError(f"{where}: must be an object")
        lo = _timing_num(d.get("min_green"), f"{where}.min_green", 0.0)
        hi = _timing_num(d.get("max_green"), f"{where}.max_green", 0.0)
        if lo > hi:
            raise ValueError(f"{where}: min_green {lo} is over max_green {hi}")
        limits[a] = GreenLimits(lo, hi)
    if inter >= cycle:
        raise ValueError(f"timing: intergreen_s {inter} leaves no green in a {cycle} s cycle")
    need = sum(l.min_green for l in limits.values()) + inter
    if need > cycle + 1e-9:
        raise ValueError(f"timing: minimum greens plus intergreen add up to {need} s, "
                         f"over the {cycle} s cycle")
    room = sum(l.max_green for l in limits.values()) + inter
    if room < cycle - 1e-9:
        raise ValueError(f"timing: maximum greens plus intergreen add up to {room} s, "
                         f"under the {cycle} s cycle")
    for a, l in limits.items():
        if l.max_green + inter > cycle + 1e-9:
            raise ValueError(f"timing.approaches.{a}: max_green {l.max_green} plus "
                             f"intergreen {inter} is longer than the {cycle} s cycle")
    return Timing(cycle, inter, limits)


def _timing_num(v: Any, name: str, lo: float) -> float:
    if v is None:
        raise ValueError(f"{name}: required")
    return _num(v, name, lo)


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
    spillback_m: dict[str, float] | None = None,
    override_at: float = OVERRIDE_AT,
    downstream_fill: dict[str, float] | None = None,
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

    Queue length is not part of that score; it is an interrupt (6.3). An
    approach whose `queue_m` reaches `override_at` of its `spillback_m` limit
    is about to block the junction upstream, which no later green can undo.
    Overriding approaches are served first: together they get as much of their
    max green as the others' min greens leave room for, shared between them by
    how full their storage is (queue_m / spillback_m) and clamped to their own
    min/max. The rest split what is left by the weighted need as usual. So an
    override can take green from others down to their minimum but never below
    it, and never past its own maximum. An approach with no limit, or no
    queue_m, never overrides; with neither anywhere the result is unchanged.

    `downstream_fill` is `downstream_fill(...)` from aicam/neighbours.py: for
    each of our approaches, how full the neighbour queue its green feeds is
    (their `m` over the storage limit in our config). It is the same interrupt
    seen from the other end: at `override_at` or more, green toward that queue
    has nowhere to go, and cars that pull out stop inside our junction and
    block the cross traffic. So the approach is held to its min green (the
    safety layer guarantees that much anyway) and the rest goes to the others.
    A hold beats our own spillback override on the same approach: releasing a
    queue into a full road moves it into the junction, which is worse. If the
    others' max greens cannot use the time, held approaches share the
    shortfall evenly, so the greens still fill the cycle. It is neighbour data,
    so `neighbours_at`/`now` staleness drops it with the arrivals.

    Neighbours' accumulated delay `d` is deliberately not an input. It says
    whose turn it is at *their* stop line, which our split cannot serve: their
    waiting cars reach us only after their own green, and that flow is already
    in `r`. Weighting our green by it would let one junction's fairness metric
    decide another's.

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
    override_at = _num(override_at, "override_at", 1e-9)
    if override_at > 1:
        raise ValueError(f"override_at must be at most 1, got {override_at}")
    spill: dict[str, float] = {}
    for a, v in (spillback_m or {}).items():
        if a not in demand:
            raise ValueError(f"spillback_m for unknown approach {a!r}")
        spill[a] = _num(v, f"spillback_m[{a}]")
        if spill[a] <= 0:
            raise ValueError(f"spillback_m[{a}] must be over 0, got {v!r}")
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
        if d.queue_m is not None:
            _num(d.queue_m, f"{a}.queue_m")
    # How full each approach's storage is; >= override_at means spillback.
    fill = {a: demand[a].queue_m / spill[a] for a in spill
            if demand[a].queue_m is not None}
    over = sorted(a for a, f in fill.items() if f >= override_at)

    source, reason = "local", "no neighbour links or no fresh neighbour data"
    held: list[str] = []
    if neighbour_arrivals or downstream_fill:
        if (neighbours_at is None) != (now is None):
            raise ValueError("give both neighbours_at and now, or neither")
        for name, vals in (("neighbour_arrivals", neighbour_arrivals),
                           ("downstream_fill", downstream_fill)):
            unknown = set(vals or {}) - set(demand)
            if unknown:
                # Links are checked against our zones when loaded, so this is
                # a mismatch between config and caller; dropping it would look
                # like "nothing is coming" or "the road ahead is clear".
                raise ValueError(f"{name.replace('_', ' ')} for unknown approaches {sorted(unknown)}")
            for a, v in (vals or {}).items():
                _num(v, f"{name}[{a}]")
        age = None if now is None else now - neighbours_at
        if age is not None and age > timeout_s:
            reason = f"neighbour data {age:.1f} s old, over {timeout_s} s: ignored"
        else:
            source = "coordinated"
            if neighbour_arrivals:
                raised = sorted(a for a, r in neighbour_arrivals.items() if r > rates[a])
                for a in raised:
                    rates[a] = float(neighbour_arrivals[a])
                reason = ("neighbour platoon raised " + ", ".join(raised) if raised
                          else "neighbour data fresh, below local rates")
            else:
                reason = "neighbour data fresh, no arrivals forecast"
            held = sorted(a for a, f in (downstream_fill or {}).items() if f >= override_at)
    if held:
        over = [a for a in over if a not in held]
        # Held approaches top out at their minimum, unless the others' max
        # greens cannot fill the cycle; then they share what is left over.
        short = avail - sum(hi[a] for a in demand if a not in held) \
            - sum(lo[a] for a in held)
        cap = ({a: lo[a] for a in held} if short <= 1e-9 else
               _split({a: 1.0 for a in held}, lo, hi, sum(lo[a] for a in held) + short))
        hi = {**hi, **cap}

    need = {a: demand[a].clearance_s + rates[a] / 60.0 * cycle_s * headway_s
            for a in demand}
    # Multiplying leaves a zero need at zero. In practice that cannot hide a
    # wait: DemandMonitor only counts delay for queued vehicles, and a queue
    # always has clearance time.
    score = {a: need[a] * weight[a] for a in need}
    if over:
        rest = [a for a in demand if a not in over]
        # As much max green as the others' minimums allow; the global checks
        # above guarantee this lies between the overriders' min and max sums.
        take = min(sum(hi[a] for a in over), avail - sum(lo[a] for a in rest))
        green = _split({a: fill[a] for a in over}, {a: lo[a] for a in over},
                       {a: hi[a] for a in over}, take)
        if rest:
            green.update(_split({a: score[a] for a in rest}, {a: lo[a] for a in rest},
                                {a: hi[a] for a in rest},
                                round(avail - sum(green.values()), 6)))
        green = {a: green[a] for a in demand}
    else:
        green = _split(score, lo, hi, avail)
    if over:
        reason += "; spillback override on " + ", ".join(
            f"{a} (queue {demand[a].queue_m:.0f} m of {spill[a]:.0f} m)" for a in over)
    if held:
        reason += "; downstream queue full, holding " + ", ".join(
            f"{a} ({downstream_fill[a]:.0%} of storage)" for a in held)
    if not any(need.values()) and not over:
        reason += "; no demand anywhere, split evenly"
    elif any(w != 1.0 for w in weight.values()):
        top = max(weight, key=lambda a: weight[a])
        reason += f"; delay weighting, most on {top} (x{weight[top]:.2f})"
    return Recommendation(green, source, reason, cycle_s, intergreen_s,
                          {a: round(v, 2) for a, v in need.items()},
                          {a: round(w, 3) for a, w in weight.items()}, over, held)


def _split(need: dict[str, float], lo: dict[str, float], hi: dict[str, float],
           avail: float) -> dict[str, float]:
    """Proportional split clamped to [lo, hi], summing exactly to `avail`.

    Water-filling: find the scale k with sum(clamp(k * need, lo, hi)) = avail,
    by bisection, since that sum only grows with k. The caller has checked that
    the minimums fit and the maximums fill. An earlier fix-and-repeat version
    pinned an approach to its minimum before finding that the rest hit their
    maximums, and with three or more approaches its greens could fall short
    of the cycle.

    Zero need stays at minimum while anyone with need has room. If those with
    need all reach their maximum, the zero-need approaches share the rest
    evenly; with no need anywhere the whole split is even.
    """
    pos = [a for a in need if need[a] > 0]
    if not pos:
        need, pos = {a: 1.0 for a in need}, list(need)
    zero = [a for a in need if a not in pos]
    if sum(hi[a] for a in pos) + sum(lo[a] for a in zero) < avail:
        fixed = {a: hi[a] for a in pos}
        rest = avail - sum(fixed.values())
        fixed.update(_split({a: 1.0 for a in zero}, lo, hi, rest))
        return {a: fixed[a] for a in need}
    left = avail - sum(lo[a] for a in zero)
    clamp = lambda k: {a: min(hi[a], max(lo[a], k * need[a])) for a in pos}
    k0, k1 = 0.0, max(hi[a] / need[a] for a in pos)
    for _ in range(200):
        k = (k0 + k1) / 2
        if sum(clamp(k).values()) < left:
            k0 = k
        else:
            k1 = k
    fixed = clamp(k1)
    # Bisection leaves a residue far below the 0.1 s rounding; give it to an
    # approach strictly inside its bounds, which exists unless all are clamped.
    resid = left - sum(fixed.values())
    for a in pos:
        if lo[a] < fixed[a] < hi[a]:
            fixed[a] += resid
            break
    fixed.update({a: lo[a] for a in zero})
    # Round for the controller, then put the rounding residue on an approach
    # with room for it, so the total stays exact to 0.1 s.
    out = {a: round(fixed[a], 1) for a in need}
    resid = round(avail - sum(out.values()), 1)
    if resid:
        for a in sorted(out, key=lambda a: -need[a]):
            if lo[a] <= out[a] + resid <= hi[a]:
                out[a] = round(out[a] + resid, 1)
                break
    return out


def demand_from_monitor(monitor: Any, approaches: list[str]) -> dict[str, ApproachDemand]:
    """Read ApproachDemand for each approach from a DemandMonitor.

    `queue_m` is None unless the monitor has a homography and a stop line for
    the approach, so an uncalibrated camera can never trigger an override.
    """
    return {a: ApproachDemand(monitor.clearance_seconds(a), monitor.rate(a),
                              monitor.delay(a), monitor.queue_m(a))
            for a in approaches}
