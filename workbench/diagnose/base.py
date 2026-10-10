"""Common interface for anything that diagnoses a circuit: rule baselines, search, LLM agents."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from ..edits import Edit
from ..netlist import Circuit
from ..spec import Spec


@dataclass
class CaseInput:
    """What a diagnoser is allowed to see.

    `spec` is None for diagnosers that must work from the plain-English description alone.
    The benchmark only fills it in for diagnosers that declare `uses_spec = True`.
    """
    circuit: Circuit
    description: str
    spec: Spec | None = None


@dataclass
class Diagnosis:
    faulty: bool
    suspects: list[str] = field(default_factory=list)  # component refs, most likely first
    fix: list[Edit] | None = None                       # proposed repair, if any
    notes: list[str] = field(default_factory=list)      # human-readable reasoning
    sims: int = 0                                       # simulations spent (cost metric)
    cost_usd: float = 0.0                               # LLM spend for this case
    extras: dict = field(default_factory=dict)          # e.g. "first_fix" for ablations

    def to_dict(self) -> dict:
        extras = {k: ([e.to_dict() for e in v] if isinstance(v, list) else v)
                  for k, v in self.extras.items()}
        return {"faulty": self.faulty, "suspects": self.suspects,
                "fix": [e.to_dict() for e in self.fix] if self.fix else None,
                "notes": self.notes, "sims": self.sims, "cost_usd": self.cost_usd,
                "extras": extras}


class Diagnoser(Protocol):
    name: str
    uses_spec: bool

    def diagnose(self, case: CaseInput) -> Diagnosis: ...


def neighbors(circuit: Circuit, refs: list[str]) -> list[str]:
    """Components sharing a non-ground node with any of `refs`, in netlist order."""
    nodes = {n for r in refs for n in circuit.component(r).nodes if n != "0"}
    wanted = {r.lower() for r in refs}
    return [c.ref for c in circuit.components
            if c.ref.lower() not in wanted and any(n in nodes for n in c.nodes)]


def dedupe(refs: list[str]) -> list[str]:
    seen: dict[str, str] = {}
    for r in refs:
        seen.setdefault(r.lower(), r)
    return list(seen.values())
