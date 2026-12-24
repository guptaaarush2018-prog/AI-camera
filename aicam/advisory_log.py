"""Log-only advisory: print a recommended green split every few seconds.

Wires `advise()` into the per-frame pipeline without giving it anywhere to
send its answer except a log line. Nothing here talks to a controller; the
safety layer and signal hardware are out of reach by construction
(docs/development.md, "The constraint that outranks everything"). It exists so the
advice can be watched against real footage before anyone considers acting on it.

Neighbour input comes in through `arrivals`, a callable returning expected
arrivals per minute on our approaches (`MqttSubscriber.expected_arrivals`).
The subscriber already drops stale, faulty and offline neighbours, so an empty
answer means "no information" and the advice is local; without the callable
it is always local. `fill` works the same way for the downstream hold: a
callable returning how full the neighbour queue each approach feeds is
(`MqttSubscriber.downstream_fill`).
"""

import sys
from typing import Any, Callable, TextIO

from aicam.advisory import Timing, advise, demand_from_monitor, load_timing
from aicam.demand import load_spillback
from aicam.detection import Frame

DEFAULT_EVERY_S = 10.0


class AdvisoryLogger:
    """Processor: every `every_s` seconds of source time, log one recommendation.

    Uses the frame's timestamp, not the wall clock, so a video run logs at the
    same points in the footage however fast it decodes (docs/development.md gotchas).
    Must run after the DemandMonitor it reads, like any other consumer of it.
    """

    def __init__(self, monitor: Any, approaches: list[str], timing: Timing,
                 every_s: float = DEFAULT_EVERY_S,
                 spillback_m: dict[str, float] | None = None,
                 out: TextIO | None = None,
                 arrivals: Callable[[], dict[str, float]] | None = None,
                 fill: Callable[[], dict[str, float]] | None = None) -> None:
        if every_s <= 0:
            raise ValueError(f"every_s must be over 0, got {every_s}")
        self.monitor = monitor
        self.approaches = list(approaches)
        self.timing = timing
        self.every_s = every_s
        self.spillback_m = spillback_m or None
        self.out = out
        self.arrivals = arrivals
        self.fill = fill
        self._next: float | None = None

    def __call__(self, frame: Frame) -> None:
        t = frame.timestamp
        if self._next is None:
            # The first frame starts the clock; with nothing measured yet a
            # recommendation would only describe an empty junction.
            self._next = t + self.every_s
            return
        if t < self._next:
            return
        # Skip missed intervals rather than logging a burst after a stall.
        while self._next <= t:
            self._next += self.every_s
        print(self.line(t), file=self.out or sys.stderr, flush=True)

    def line(self, t: float) -> str:
        """One log line for the current monitor state at source time `t`."""
        start = getattr(self.monitor, "start", None)
        at = t - start if start is not None else t
        try:
            # Freshness is judged inside the subscriber, on its own clock, so
            # advise() gets no neighbours_at/now: what arrives here is in date.
            rec = advise(demand_from_monitor(self.monitor, self.approaches),
                         self.timing.limits, self.timing.cycle_s,
                         intergreen_s=self.timing.intergreen_s,
                         neighbour_arrivals=self.arrivals() if self.arrivals else None,
                         spillback_m=self.spillback_m,
                         downstream_fill=self.fill() if self.fill else None)
        except ValueError as e:
            # advise() raises instead of guessing; in a log that is a result too.
            return f"advice t={at:.1f}s none: {e}"
        # Fixed order: advise() returns greens in set order, which varies by run.
        green = ", ".join(f"{a} {rec.green[a]:.1f}s" for a in self.approaches)
        return (f"advice t={at:.1f}s {rec.source} cycle {rec.cycle_s:g}s: "
                f"{green} ({rec.reason})")


def make_advisory_logger(cfg: dict[str, Any], monitor: Any, approaches: list[str],
                         every_s: float = DEFAULT_EVERY_S,
                         out: TextIO | None = None,
                         arrivals: Callable[[], dict[str, float]] | None = None,
                         fill: Callable[[], dict[str, float]] | None = None
                         ) -> AdvisoryLogger | None:
    """An AdvisoryLogger for a site config, or None if it should not run.

    None when `every_s` is 0 (switched off) or the config has no `timing`
    section: without the safety layer's cycle and green limits, any split we
    printed would be numbers nobody could use. A malformed section raises,
    as `load_timing` does.
    """
    if every_s <= 0:
        return None
    timing = load_timing(cfg)
    if timing is None:
        return None
    spill = {a: s.limit_m for a, s in load_spillback(cfg).items()}
    return AdvisoryLogger(monitor, approaches, timing, every_s, spill, out, arrivals, fill)
