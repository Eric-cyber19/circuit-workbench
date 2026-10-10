"""Static topology checks that run before (and independently of) simulation.

These catch wiring faults that ngspice silently papers over: it adds tiny conductances
(gmin) to floating nodes and still returns numbers, so a broken circuit can "simulate fine".
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .netlist import Circuit

# Elements that do not provide a DC path between their terminals.
_NO_DC_PATH = {"C", "I"}


@dataclass
class Finding:
    kind: str
    message: str
    refs: list[str] = field(default_factory=list)
    nodes: list[str] = field(default_factory=list)
    severity: str = "error"  # "error" | "warning"

    def to_dict(self) -> dict:
        return {"kind": self.kind, "severity": self.severity, "message": self.message,
                "refs": self.refs, "nodes": self.nodes}


class _UnionFind:
    def __init__(self):
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        self.parent[self.find(a)] = self.find(b)


def static_checks(circuit: Circuit) -> list[Finding]:
    findings: list[Finding] = []
    conns = circuit.connections()

    if "0" not in conns:
        findings.append(Finding("no_ground", "Circuit has no ground node (0 or gnd)."))

    for c in circuit.components:
        if len(c.nodes) == 2 and c.nodes[0] == c.nodes[1]:
            findings.append(Finding(
                "shorted_component",
                f"{c.ref} has both terminals on node {c.nodes[0]!r}, so it does nothing.",
                refs=[c.ref], nodes=[c.nodes[0]], severity="warning"))

    for node, pins in conns.items():
        if node != "0" and len(pins) == 1:
            ref, pin = pins[0]
            name = circuit.component(ref).pin_names()[pin]
            findings.append(Finding(
                "dangling_node",
                f"Node {node!r} connects only to {ref} ({name}); that terminal is open.",
                refs=[ref], nodes=[node], severity="warning"))

    # DC path to ground: nodes reachable only through capacitors / current sources float at DC.
    uf = _UnionFind()
    uf.find("0")
    for c in circuit.components:
        if c.kind in _NO_DC_PATH:
            for n in c.nodes:
                uf.find(n)
            continue
        if c.kind in {"E", "G"}:
            # controlling pins (2, 3) are high-impedance sense inputs
            uf.union(c.nodes[0], c.nodes[1])
            uf.find(c.nodes[2]), uf.find(c.nodes[3])
            continue
        for n in c.nodes[1:]:
            uf.union(c.nodes[0], n)
    ground = uf.find("0")
    floating = [n for n in conns if n != "0" and uf.find(n) != ground]
    if floating and "0" in conns:
        findings.append(Finding(
            "no_dc_path",
            "No DC path to ground from node(s) " + ", ".join(repr(n) for n in floating)
            + "; their DC voltage is undefined.",
            nodes=floating))

    # Parallel voltage sources across the same node pair fight each other.
    seen: dict[frozenset, str] = {}
    for c in circuit.components:
        if c.kind == "V":
            key = frozenset(c.nodes)
            if key in seen:
                findings.append(Finding(
                    "parallel_sources",
                    f"{seen[key]} and {c.ref} are voltage sources across the same nodes.",
                    refs=[seen[key], c.ref], nodes=list(key)))
            seen[key] = c.ref

    return findings
