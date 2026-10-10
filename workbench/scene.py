"""Everything the 3D view needs about a simulated circuit, as plain JSON.

Positions come from a layout (normalized here to a scene about 10 units wide), voltages
and currents from the simulation. For two-terminal parts, `current` is the DC current
flowing through the part from nodes[0] to nodes[1] (conventional current), and `power`
is the power it absorbs (negative = the part delivers power, e.g. a source).
"""

from __future__ import annotations

import re

from .checks import static_checks
from .layout import complete_layout
from .netlist import Circuit
from .simulator import SimResult
from .units import try_parse_value

SCENE_WIDTH = 10.0

KIND_NAMES = {
    "R": "resistor", "C": "capacitor", "L": "inductor", "V": "voltage source",
    "I": "current source", "D": "diode", "Q": "transistor", "M": "MOSFET",
    "E": "voltage-controlled voltage source", "G": "voltage-controlled current source",
    "F": "current-controlled current source", "H": "current-controlled voltage source",
    "X": "subcircuit", "B": "behavioral source",
}


def source_dc_value(value: str) -> float | None:
    """DC value of a V/I source spec: 'DC 5', '5', 'DC 0 AC 1', 'SIN(0 1 1k)' -> 0 offset."""
    text = value.strip()
    m = re.search(r"\bdc\s+(\S+)", text, re.IGNORECASE)
    if m:
        return try_parse_value(m.group(1))
    first = text.split()[0] if text else ""
    if first.upper().startswith(("SIN", "PULSE", "PWL")):
        inner = re.search(r"\(\s*(\S+)", text)
        return try_parse_value(inner.group(1)) if inner else 0.0
    return try_parse_value(first) if first else None


def _kind_name(c) -> str:
    if c.kind == "X" and c.value.upper() in ("OPAMP", "IDEAL_OPAMP"):
        return "op-amp"
    if (c.kind == "V" and source_dc_value(c.value) == 0
            and "AC" not in c.value.upper() and "(" not in c.value):  # not AC / SIN / PULSE
        return "ammeter"
    if c.kind == "D" and c.value.upper().startswith("LED"):
        return "LED"
    if c.kind == "D" and c.value.upper().startswith("DZ"):
        return "Zener diode"
    return KIND_NAMES.get(c.kind, c.kind)


def _two_terminal_current(c, sim: SimResult, v: dict[str, float]) -> float | None:
    a, b = c.nodes
    if c.kind == "R":
        r = c.numeric_value
        return (v[a] - v[b]) / r if r else None
    if c.kind == "C":
        return 0.0  # no DC current through a capacitor
    if c.kind == "I":
        return source_dc_value(c.value)
    return sim.current(c.ref)  # V, L (branch current), D (@d[id])


def build_scene(circuit: Circuit, sim: SimResult, layout: dict | None = None,
                labels: dict | None = None, title: str | None = None) -> dict:
    """labels: optional names from the problem statement,
    {"nodes": {name: "V2"}, "components": {ref: {"label": "I3", "direction": [from, to]}}}"""
    labels = labels or {}
    node_labels = labels.get("nodes", {})
    comp_labels = {k.lower(): v for k, v in labels.get("components", {}).items()}
    lay = complete_layout(circuit, layout)

    # normalize positions into the scene
    pts = list(lay["nodes"].values()) + [p[:2] for p in lay["components"].values()]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    scale = SCENE_WIDTH / max(max(xs) - min(xs), max(ys) - min(ys), 1e-6)
    to_scene = lambda p: [round((p[0] - cx) * scale, 4), round((p[1] - cy) * scale, 4)]  # noqa: E731

    v = {n: 0.0 for n in circuit.nodes(include_ground=True)}
    if sim.ok and sim.op:
        for n in v:
            try:
                v[n] = sim.voltage(n)
            except KeyError:
                pass

    nodes = [{"name": n, "label": node_labels.get(n) or ("ground" if n == "0" else n),
              "voltage": v[n], "pos": to_scene(lay["nodes"][n]), "ground": n == "0"}
             for n in circuit.nodes(include_ground=True)]

    components = []
    for c in circuit.components:
        p = lay["components"][c.ref]
        entry = {
            "ref": c.ref, "kind": c.kind, "kindName": _kind_name(c), "value": c.value,
            "params": c.params, "nodes": c.nodes, "pins": c.pin_names(),
            "pos": to_scene(p), "orientation": p[2] if len(p) > 2 else None,
            "current": None, "power": None, "label": None, "labelDirection": None,
        }
        if len(c.nodes) == 2 and sim.ok and sim.op:
            i = _two_terminal_current(c, sim, v)
            if i is not None:
                entry["current"] = i
                entry["power"] = (v[c.nodes[0]] - v[c.nodes[1]]) * i
        lab = comp_labels.get(c.ref.lower())
        if lab:
            entry["label"] = lab.get("label")
            entry["labelDirection"] = lab.get("direction")
        components.append(entry)

    return {
        "title": title or circuit.title,
        "netlist": circuit.to_spice(),
        "nodes": nodes,
        "components": components,
        "simOk": sim.ok,
        "simErrors": sim.errors[:3],
        "simNotes": sim.notes,
        "warnings": [f.message for f in static_checks(circuit)],
        "hasLayout": bool(layout),
    }
