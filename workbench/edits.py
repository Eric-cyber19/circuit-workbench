"""Structured netlist edits.

Both fault injection (benchmark) and proposed fixes (LLM) are expressed as lists of these
edits, so a fix is just the inverse kind of operation as a fault, and every change is
small, inspectable and easy to diff against ground truth.

JSON form, e.g.:
  {"op": "set_value", "ref": "R2", "value": "10k"}
  {"op": "rewire", "ref": "D1", "pin": 1, "node": "0"}
  {"op": "swap_pins", "ref": "D1", "pins": [0, 1]}
  {"op": "remove", "ref": "C3"}
  {"op": "add", "line": "R9 out 0 10k"}
"""

from __future__ import annotations

from dataclasses import dataclass

from .netlist import Circuit, NetlistError, normalize_node, parse_component
from .safety import UnsafeNetlist, validate_circuit


class EditError(ValueError):
    pass


@dataclass(frozen=True)
class Edit:
    op: str
    ref: str | None = None
    value: str | None = None
    pin: int | None = None
    node: str | None = None
    pins: tuple[int, int] | None = None
    line: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "Edit":
        pins = d.get("pins")
        return cls(op=d["op"], ref=d.get("ref"), value=d.get("value"), pin=d.get("pin"),
                   node=d.get("node"), pins=tuple(pins) if pins else None, line=d.get("line"))

    def to_dict(self) -> dict:
        return {k: (list(v) if isinstance(v, tuple) else v)
                for k, v in self.__dict__.items() if v is not None}

    def describe(self) -> str:
        match self.op:
            case "set_value": return f"set {self.ref} to {self.value}"
            case "rewire": return f"move {self.ref} pin {self.pin} to node {self.node}"
            case "swap_pins":
                i, j = self.pins or (0, 1)
                return f"swap {self.ref} pins {i} and {j}"
            case "remove": return f"remove {self.ref}"
            case "add": return f"add `{self.line}`"
        return self.op


def apply_edits(circuit: Circuit, edits: list[Edit]) -> Circuit:
    """Return a modified copy; the input circuit is untouched."""
    out = circuit.copy()
    for e in edits:
        _apply(out, e)
    try:
        validate_circuit(out)
    except UnsafeNetlist as err:
        raise EditError(str(err)) from None
    return out


def _apply(c: Circuit, e: Edit) -> None:
    if e.op == "add":
        try:
            comp = parse_component(e.line or "")
        except (NetlistError, IndexError) as err:
            raise EditError(f"cannot add {e.line!r}: {err}") from None
        if c.has_component(comp.ref):
            raise EditError(f"{comp.ref} already exists")
        c.components.append(comp)
        return

    try:
        comp = c.component(e.ref or "")
    except KeyError:
        raise EditError(f"no component {e.ref!r}") from None

    match e.op:
        case "set_value":
            if not e.value:
                raise EditError("set_value needs a value")
            comp.value = e.value
        case "rewire":
            if e.pin is None or not 0 <= e.pin < len(comp.nodes) or not e.node:
                raise EditError(f"bad rewire of {comp.ref}: pin={e.pin} node={e.node}")
            comp.nodes[e.pin] = normalize_node(e.node)
        case "swap_pins":
            i, j = e.pins or (0, 1)
            if not (0 <= i < len(comp.nodes) and 0 <= j < len(comp.nodes)):
                raise EditError(f"bad pins {e.pins} for {comp.ref}")
            comp.nodes[i], comp.nodes[j] = comp.nodes[j], comp.nodes[i]
        case "remove":
            c.components.remove(comp)
        case _:
            raise EditError(f"unknown edit op {e.op!r}")
