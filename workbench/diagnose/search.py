"""Spec-guided repair search.

Given a spec, try plausible single edits (rescale a value, flip a polarized part, swap op-amp
inputs, reconnect a pin, remove a part), re-simulate each, and score how far the result is
from meeting the spec. That gives both a verified fix and a localization ranking: the
component whose best edit gets closest to passing is the most likely culprit.

With the benchmark's hidden oracle spec this is an upper-bound reference, not a fair
method. Paired with a spec compiled from the student's description by an LLM, it is a
real, fully verifiable diagnoser.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..edits import Edit, EditError, apply_edits
from ..netlist import Circuit
from ..simulator import simulate
from ..spec import Spec, SpecReport, check_spec
from ..units import format_value
from .base import CaseInput, Diagnosis

VALUE_FACTORS = (10, 0.1, 2, 0.5, 1000, 0.001)
_POLARIZED = {"D": (0, 1), "Q": (0, 2)}


def violation(report: SpecReport) -> float:
    """0 when the spec passes; grows with how far the measurements are out of bounds."""
    if not report.sim_ok:
        return 1000.0
    total = 0.0
    for r in report.results:
        if r.passed:
            continue
        if r.measured is None:
            total += 10.0
            continue
        b = r.assertion.bound
        dist = (b.lo - r.measured) if r.measured < b.lo else (r.measured - b.hi)
        finite = [abs(x) for x in (b.lo, b.hi, b.expected or 0) if math.isfinite(x)]
        scale = max(max(finite, default=1.0), 1e-9)
        total += min(dist / scale, 10.0) + 0.1  # +0.1 so any failure beats a pass
    return total


def evaluate(circuit: Circuit, spec: Spec) -> tuple[bool, float]:
    report = check_spec(spec, simulate(circuit, spec.analyses), circuit)
    return report.passed, violation(report)


@dataclass
class Candidate:
    ref: str
    edits: list[Edit]
    cost: float  # prior implausibility: lower = more likely the student's mistake


def candidates(c: Circuit) -> list[Candidate]:
    out: list[Candidate] = []
    conns = c.connections()
    nodes = c.nodes(include_ground=True)
    for comp in c.components:
        ref = comp.ref
        v = comp.numeric_value
        if v is not None:
            for f in VALUE_FACTORS:
                out.append(Candidate(ref, [Edit("set_value", ref=ref, value=format_value(v * f))],
                                     1 + abs(math.log10(f)) / 3))
        if comp.kind in _POLARIZED:
            out.append(Candidate(ref, [Edit("swap_pins", ref=ref, pins=_POLARIZED[comp.kind])], 1))
        if comp.kind == "X" and comp.value.upper() == "OPAMP":
            out.append(Candidate(ref, [Edit("swap_pins", ref=ref, pins=(0, 1))], 1))
        if comp.kind == "V" and not any(k in comp.value.upper() for k in ("SIN", "PULSE", "PWL")):
            out.append(Candidate(ref, [Edit("swap_pins", ref=ref, pins=(0, 1))], 1.5))
        if comp.kind in {"R", "C", "L", "D"}:
            out.append(Candidate(ref, [Edit("remove", ref=ref)], 2.5))
        for i, node in enumerate(comp.nodes):
            dangling = node != "0" and len(conns.get(node, [])) == 1
            for other in nodes:
                if other != node and other not in comp.nodes:
                    out.append(Candidate(ref, [Edit("rewire", ref=ref, pin=i, node=other)],
                                         1.2 if dangling else 3))
    return out


class SearchDiagnoser:
    uses_spec = True

    def __init__(self, name: str = "search", workers: int = 12):
        self.name = name
        self.workers = workers

    def diagnose(self, case: CaseInput) -> Diagnosis:
        if case.spec is None:
            raise ValueError("SearchDiagnoser needs a spec")
        c, spec = case.circuit, case.spec
        passed, base_score = evaluate(c, spec)
        if passed:
            return Diagnosis(False, notes=["circuit meets the spec"], sims=1)

        cands = candidates(c)

        def run(cand: Candidate) -> tuple[Candidate, bool, float]:
            try:
                fixed = apply_edits(c, cand.edits)
            except EditError:
                return cand, False, math.inf
            ok, score = evaluate(fixed, spec)
            return cand, ok, score

        with ThreadPoolExecutor(self.workers) as pool:
            results = list(pool.map(run, cands))

        best_per_ref: dict[str, tuple[float, float]] = {}
        for cand, ok, score in results:
            key = (0.0 if ok else score, cand.cost)
            prev = best_per_ref.get(cand.ref)
            if prev is None or key < prev:
                best_per_ref[cand.ref] = key
        # Only components whose best edit actually improves things count as suspects.
        suspects = sorted((r for r, k in best_per_ref.items() if k[0] < base_score),
                          key=lambda r: best_per_ref[r])

        passing = sorted((cand for cand, ok, _ in results if ok), key=lambda x: x.cost)
        fix = passing[0].edits if passing else None
        notes = [f"spec violation score {base_score:.2f}; tried {len(cands)} single edits, "
                 f"{len(passing)} pass"]
        if fix:
            notes.append("best verified fix: " + "; ".join(e.describe() for e in fix))
        return Diagnosis(True, suspects, fix, notes, sims=1 + len(cands))
