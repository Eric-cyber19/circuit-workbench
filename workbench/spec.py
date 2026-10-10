"""Machine-checkable specifications of intended circuit behavior.

A spec is the bridge between a student's plain-English description ("the output should sit
at half the supply") and the simulator. Every claim about a discrepancy is grounded in an
assertion from the spec failing against simulated data, never in an LLM's opinion.

Spec file (JSON):
{
  "description": "plain-English intent",
  "analyses": {"op": true, "ac": {"start": 10, "stop": "1meg"}, "tran": {"step": "1u", "stop": "5m"}},
  "assertions": [
    {"type": "dc_voltage", "node": "out", "expected": 2.5, "tol_pct": 5},
    {"type": "cutoff_freq", "node": "out", "input": "in", "expected": 1591, "tol_pct": 10},
    {"type": "tran_pkpk", "node": "out", "min": 4.0}
  ]
}
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from .netlist import Circuit
from .simulator import Analyses, SimResult
from .units import format_value, parse_value


def _num(v) -> float:
    return parse_value(v) if isinstance(v, str) else float(v)


def fmt_quantity(value: float, unit: str) -> str:
    # dB is already logarithmic; engineering prefixes on it read badly ("-171udB")
    if unit == "dB":
        return f"{value:.2f} dB"
    return format_value(value) + unit


@dataclass
class Bound:
    """Acceptable range for a measurement: expected ± tolerance, or explicit min/max."""
    lo: float = -math.inf
    hi: float = math.inf
    expected: float | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "Bound":
        if "expected" in d:
            exp = _num(d["expected"])
            if "tol" in d:
                tol = _num(d["tol"])
            elif "tol_pct" in d:
                tol = abs(exp) * float(d["tol_pct"]) / 100
            else:
                tol = abs(exp) * 0.05  # default ±5 %
            return cls(exp - tol, exp + tol, exp)
        if "min" not in d and "max" not in d:
            raise ValueError(f"assertion needs 'expected' or 'min'/'max': {d}")
        return cls(_num(d.get("min", -math.inf)), _num(d.get("max", math.inf)))

    def contains(self, x: float) -> bool:
        return self.lo <= x <= self.hi

    def describe(self, unit: str = "") -> str:
        f = lambda v: fmt_quantity(v, unit)  # noqa: E731
        if self.expected is not None:
            return f"{f(self.expected)} (allowed {f(self.lo)} to {f(self.hi)})"
        if math.isinf(self.lo):
            return f"<= {f(self.hi)}"
        if math.isinf(self.hi):
            return f">= {f(self.lo)}"
        return f"{f(self.lo)} to {f(self.hi)}"


@dataclass
class Assertion:
    type: str
    bound: Bound
    raw: dict

    @property
    def id(self) -> str:
        return self.raw.get("id") or f"{self.type}:{self.raw.get('node') or self.raw.get('element')}"


@dataclass
class AssertionResult:
    assertion: Assertion
    measured: float | None
    passed: bool
    message: str

    def to_dict(self) -> dict:
        return {"id": self.assertion.id, "type": self.assertion.type, "passed": self.passed,
                "measured": self.measured, "message": self.message, "spec": self.assertion.raw}


@dataclass
class SpecReport:
    results: list[AssertionResult]
    sim_ok: bool = True
    sim_errors: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.sim_ok and all(r.passed for r in self.results)

    @property
    def failures(self) -> list[AssertionResult]:
        return [r for r in self.results if not r.passed]

    def to_dict(self) -> dict:
        return {"passed": self.passed, "sim_ok": self.sim_ok, "sim_errors": self.sim_errors,
                "results": [r.to_dict() for r in self.results]}


@dataclass
class Spec:
    description: str
    analyses: Analyses
    assertions: list[Assertion]

    @classmethod
    def from_dict(cls, d: dict) -> "Spec":
        assertions = []
        for a in d.get("assertions", []):
            if a["type"] not in MEASURES:
                raise ValueError(f"unknown assertion type {a['type']!r}")
            assertions.append(Assertion(a["type"], Bound.from_dict(a), a))
        return cls(d.get("description", ""), Analyses.from_dict(d.get("analyses")), assertions)


def load_spec(path) -> Spec:
    with open(path, encoding="utf-8") as f:
        return Spec.from_dict(json.load(f))


# --------------------------------------------------------------------------- measurements
# Each measure returns (value, unit) or raises MeasureError with a human-readable reason.

class MeasureError(Exception):
    pass


def _require(sweep, name):
    if sweep is None:
        raise MeasureError(f"spec needs a {name} analysis but none was run")
    return sweep


def _dc_voltage(a: dict, sim: SimResult, circuit: Circuit):
    try:
        v = sim.voltage(a["node"]) - sim.voltage(a.get("ref_node", "0"))
    except KeyError as e:
        raise MeasureError(f"node {e} not found in circuit") from None
    return v, "V"


def _dc_current(a: dict, sim: SimResult, circuit: Circuit):
    ref = a["element"]
    i = sim.current(ref)
    if i is None:
        raise MeasureError(f"no current available for {ref}")
    # Report magnitude unless the spec asks for sign: students rarely mean a direction.
    return (i if a.get("signed") else abs(i)), "A"


def _transfer(a: dict, sim: SimResult):
    ac = _require(sim.ac, "AC")
    try:
        out = ac.node(a["node"])
        with np.errstate(divide="ignore", invalid="ignore"):
            h = out / ac.node(a["input"]) if a.get("input") else out
    except KeyError as e:
        raise MeasureError(f"node {e} not found in circuit") from None
    mag = np.abs(h)
    if not np.all(np.isfinite(mag)):
        raise MeasureError("input node carries no AC signal")
    return ac.x, mag


def _ac_gain_db(a: dict, sim: SimResult, circuit: Circuit):
    f, mag = _transfer(a, sim)
    freq = _num(a["freq"])
    if not (f[0] <= freq <= f[-1]):
        raise MeasureError(f"{format_value(freq)}Hz is outside the AC sweep")
    m = np.interp(np.log10(freq), np.log10(f), mag)
    return 20 * math.log10(max(m, 1e-30)), "dB"


def _cutoff_freq(a: dict, sim: SimResult, circuit: Circuit):
    f, mag = _transfer(a, sim)
    target = mag.max() / math.sqrt(2)
    if a.get("response", "lowpass") == "highpass":
        f, mag = f[::-1], mag[::-1]
    peak = int(np.argmax(mag))
    below = np.nonzero(mag[peak:] < target)[0]
    if len(below) == 0:
        raise MeasureError("response never falls 3 dB below its peak within the sweep")
    k = peak + below[0]
    # interpolate the crossing in log-frequency between samples k-1 and k
    lf = np.log10([f[k - 1], f[k]])
    frac = (mag[k - 1] - target) / (mag[k - 1] - mag[k])
    return 10 ** (lf[0] + frac * (lf[1] - lf[0])), "Hz"


def _peak_freq(a: dict, sim: SimResult, circuit: Circuit):
    f, mag = _transfer(a, sim)
    k = int(np.argmax(mag))
    if k in (0, len(f) - 1):
        raise MeasureError("response peaks at the edge of the sweep; no resonance inside it")
    return float(f[k]), "Hz"


def _tran_signal(a: dict, sim: SimResult):
    tr = _require(sim.tran, "transient")
    try:
        v = tr.node(a["node"])
        if a.get("ref_node"):
            v = v - tr.node(a["ref_node"])
    except KeyError as e:
        raise MeasureError(f"node {e} not found in circuit") from None
    return tr.x, v


def _tran_stat(fn: Callable[[np.ndarray], float]):
    def measure(a, sim, circuit):
        _, v = _tran_signal(a, sim)
        return float(fn(v)), "V"
    return measure


def _tran_frequency(a: dict, sim: SimResult, circuit: Circuit):
    t, v = _tran_signal(a, sim)
    mid = (v.max() + v.min()) / 2
    swing = v.max() - v.min()
    if swing < 1e-3:
        raise MeasureError("signal is flat; no oscillation")
    # rising crossings with 10 % hysteresis so noise near the midpoint isn't counted
    hi, lo = mid + 0.1 * swing, mid - 0.1 * swing
    armed, rises = False, []
    for ti, vi in zip(t, v):
        if vi < lo:
            armed = True
        elif vi > hi and armed:
            rises.append(ti)
            armed = False
    if len(rises) < 2:
        raise MeasureError("fewer than two full cycles in the transient window")
    return (len(rises) - 1) / (rises[-1] - rises[0]), "Hz"


MEASURES: dict[str, Callable] = {
    "dc_voltage": _dc_voltage,
    "dc_current": _dc_current,
    "ac_gain_db": _ac_gain_db,
    "cutoff_freq": _cutoff_freq,
    "peak_freq": _peak_freq,
    "tran_max": _tran_stat(np.max),
    "tran_min": _tran_stat(np.min),
    "tran_pkpk": _tran_stat(lambda v: v.max() - v.min()),
    "tran_mean": _tran_stat(np.mean),
    "tran_final": _tran_stat(lambda v: v[-1]),
    "tran_frequency": _tran_frequency,
}


def check_spec(spec: Spec, sim: SimResult, circuit: Circuit) -> SpecReport:
    results = []
    for a in spec.assertions:
        label = a.raw.get("description") or a.id
        try:
            value, unit = MEASURES[a.type](a.raw, sim, circuit)
        except MeasureError as e:
            results.append(AssertionResult(a, None, False, f"{label}: could not measure ({e})"))
            continue
        ok = a.bound.contains(value)
        msg = (f"{label}: measured {fmt_quantity(value, unit)}, "
               f"expected {a.bound.describe(unit)}")
        results.append(AssertionResult(a, value, ok, msg))
    return SpecReport(results, sim_ok=sim.ok, sim_errors=sim.errors)
