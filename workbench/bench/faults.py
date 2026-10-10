"""Fault models: the kinds of mistakes students actually make on a breadboard.

Each generator yields every applicable fault for a circuit, along with the ground truth a
grader needs: which components are at fault, the edits that broke the circuit, and a
canonical repair (the inverse edits).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterator

from ..edits import Edit
from ..netlist import Circuit, Component
from ..units import format_value

_POLARIZED_SWAP = {"D": (0, 1), "Q": (0, 2)}  # diode anode/cathode, BJT collector/emitter


@dataclass
class Fault:
    type: str
    refs: list[str]       # ground-truth faulty component(s)
    edits: list[Edit]     # turns the clean circuit into the faulty one
    repair: list[Edit]    # canonical fix (turns it back)
    description: str

    def to_dict(self) -> dict:
        return {"type": self.type, "refs": self.refs, "description": self.description,
                "edits": [e.to_dict() for e in self.edits],
                "repair": [e.to_dict() for e in self.repair]}

    @classmethod
    def from_dict(cls, d: dict) -> "Fault":
        return cls(d["type"], d["refs"], [Edit.from_dict(e) for e in d["edits"]],
                   [Edit.from_dict(e) for e in d["repair"]], d["description"])


def _is_opamp(c: Component) -> bool:
    return c.kind == "X" and c.value.upper() == "OPAMP"


def _is_dc_source(c: Component) -> bool:
    tail = c.value.upper().split()
    return c.kind == "V" and not any(t.startswith(("SIN", "PULSE", "PWL")) for t in tail)


def _free_ref(c: Circuit, prefix: str) -> str:
    """Next unused designator, so injected parts look like any other part (no 'SHORT' hint)."""
    n = 1
    while c.has_component(f"{prefix}{n}"):
        n += 1
    return f"{prefix}{n}"


def _free_node(c: Circuit, used: set[str]) -> str:
    """A neutral node name that doesn't hint at the fault."""
    existing = set(c.nodes(include_ground=True)) | used
    n = 100
    while f"n{n}" in existing:
        n += 1
    return f"n{n}"


def wrong_value(c: Circuit) -> Iterator[Fault]:
    """Wrong resistor/cap read or picked: off by 10x (color band or prefix mix-up)."""
    for comp in c.components:
        v = comp.numeric_value
        if v is None:
            continue
        for factor, word in ((10, "10x too large"), (0.1, "10x too small")):
            new = format_value(v * factor)
            yield Fault("wrong_value", [comp.ref],
                        [Edit("set_value", ref=comp.ref, value=new)],
                        [Edit("set_value", ref=comp.ref, value=comp.value)],
                        f"{comp.ref} is {new} instead of {comp.value} ({word})")


def unit_error(c: Circuit) -> Iterator[Fault]:
    """Prefix typo: k vs Meg, n vs u (a factor of 1000)."""
    for comp in c.components:
        v = comp.numeric_value
        if v is None:
            continue
        for factor in (1000, 0.001):
            new = format_value(v * factor)
            yield Fault("unit_error", [comp.ref],
                        [Edit("set_value", ref=comp.ref, value=new)],
                        [Edit("set_value", ref=comp.ref, value=comp.value)],
                        f"{comp.ref} is {new} instead of {comp.value} (unit prefix error)")


def reversed_part(c: Circuit) -> Iterator[Fault]:
    """Diode/LED in backwards, transistor flipped, or battery connected with reversed polarity."""
    for comp in c.components:
        if comp.kind in _POLARIZED_SWAP:
            pins = _POLARIZED_SWAP[comp.kind]
        elif _is_dc_source(comp):
            pins = (0, 1)
        else:
            continue
        names = comp.pin_names()
        yield Fault("reversed", [comp.ref],
                    [Edit("swap_pins", ref=comp.ref, pins=pins)],
                    [Edit("swap_pins", ref=comp.ref, pins=pins)],
                    f"{comp.ref} inserted backwards ({names[pins[0]]} and {names[pins[1]]} swapped)")


def swapped_opamp_inputs(c: Circuit) -> Iterator[Fault]:
    for comp in c.components:
        if _is_opamp(comp):
            yield Fault("swapped_inputs", [comp.ref],
                        [Edit("swap_pins", ref=comp.ref, pins=(0, 1))],
                        [Edit("swap_pins", ref=comp.ref, pins=(0, 1))],
                        f"{comp.ref} inverting and non-inverting inputs swapped")


def open_pin(c: Circuit) -> Iterator[Fault]:
    """A leg not pushed into the breadboard, or a broken wire: one pin left unconnected."""
    float_node = _free_node(c, set())
    for comp in c.components:
        names = comp.pin_names()
        for i, node in enumerate(comp.nodes):
            yield Fault("open", [comp.ref],
                        [Edit("rewire", ref=comp.ref, pin=i, node=float_node)],
                        [Edit("rewire", ref=comp.ref, pin=i, node=node)],
                        f"{comp.ref} {names[i]} is not connected (should go to node {node})")


def short_across(c: Circuit) -> Iterator[Fault]:
    """Solder bridge or stray jumper across a component's terminals."""
    ref = _free_ref(c, "R")
    for comp in c.components:
        if len(comp.nodes) != 2 or comp.kind in {"V", "I"} or comp.nodes[0] == comp.nodes[1]:
            continue
        a, b = comp.nodes
        # Either the stray jumper or the bridged part counts as a correct localization.
        yield Fault("short", [comp.ref, ref],
                    [Edit("add", line=f"{ref} {a} {b} 1m")],
                    [Edit("remove", ref=ref)],
                    f"short circuit across {comp.ref} (between nodes {a} and {b})")


def miswire(c: Circuit) -> Iterator[Fault]:
    """A pin plugged into the wrong breadboard row: connected to another existing node."""
    nodes = c.nodes(include_ground=True)
    for comp in c.components:
        names = comp.pin_names()
        for i, node in enumerate(comp.nodes):
            for other in nodes:
                if other == node or other in comp.nodes:
                    continue  # moving onto its own other pin is a short, covered above
                yield Fault("miswire", [comp.ref],
                            [Edit("rewire", ref=comp.ref, pin=i, node=other)],
                            [Edit("rewire", ref=comp.ref, pin=i, node=node)],
                            f"{comp.ref} {names[i]} goes to node {other} instead of {node}")


FAULT_GENERATORS: dict[str, Callable[[Circuit], Iterator[Fault]]] = {
    "wrong_value": wrong_value,
    "unit_error": unit_error,
    "reversed": reversed_part,
    "swapped_inputs": swapped_opamp_inputs,
    "open": open_pin,
    "short": short_across,
    "miswire": miswire,
}
