"""Read a circuit diagram (screenshot / textbook figure) into a netlist with Claude vision.

The model returns structured JSON: parts, values, which nodes each terminal touches, source
polarities and arrow directions, the problem's own labels (V1, I3, ...), and positions in
the drawing so the 3D view can mirror the original layout. We convert that to a netlist
ourselves, so the model never writes SPICE syntax, and we validate the result. If the image
shows answers, they are checked against our simulation as a sanity check on the reading.
"""

from __future__ import annotations

import base64
import re

from .llm import JsonLLM
from .netlist import Circuit, NetlistError, parse_netlist

_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}

COMPONENT_TYPES = {
    "resistor": "R", "capacitor": "C", "inductor": "L", "voltage_source": "V",
    "current_source": "I", "vcvs": "E", "vccs": "G", "cccs": "F", "ccvs": "H",
    "diode": "D", "opamp": "X",
}

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "is_circuit": {"type": "boolean"},
        "summary": {"type": "string"},
        "question": _STR,
        "nodes": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "label": _STR,
                           "x": {"type": "number"}, "y": {"type": "number"},
                           "is_reference": {"type": "boolean"}},
            "required": ["name", "label", "x", "y", "is_reference"],
            "additionalProperties": False}},
        "components": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "type": {"type": "string", "enum": sorted(COMPONENT_TYPES)},
                "value": {"type": "string"},
                "nodes": {"type": "array", "items": {"type": "string"}},
                "control_element": _STR,
                "label": _STR,
                "label_direction": {"anyOf": [{"type": "array", "items": {"type": "string"}},
                                              {"type": "null"}]},
                "x": {"type": "number"}, "y": {"type": "number"},
                "orientation": {"type": "string", "enum": ["horizontal", "vertical"]},
            },
            "required": ["ref", "type", "value", "nodes", "control_element", "label",
                         "label_direction", "x", "y", "orientation"],
            "additionalProperties": False}},
        "given_answers": {"type": "array", "items": {
            "type": "object",
            "properties": {"quantity": {"type": "string"}, "value": {"type": "number"},
                           "kind": {"type": "string", "enum": ["node_voltage", "current"]},
                           "target": {"type": "string"}},
            "required": ["quantity", "value", "kind", "target"],
            "additionalProperties": False}},
        "notes": {"type": "string"},
    },
    "required": ["is_circuit", "summary", "question", "nodes", "components",
                 "given_answers", "notes"],
    "additionalProperties": False,
}

SYSTEM = """You read circuit diagrams (screenshots of textbook problems, homework, lecture \
slides, hand drawings) and transcribe them exactly into structured JSON so a SPICE \
simulator can solve them.

Nodes: a node is a set of wires connected together (an equipotential). Give every node a \
short lowercase name (letters, digits, underscore). If the figure labels a node (e.g. "V1", \
"#2", "a"), put that text in `label` and base the name on it (e.g. "v1"). Name unlabeled \
junctions too (e.g. "n_a"). Mark exactly one node `is_reference`: the ground symbol, or the \
node the problem calls the reference, or else the bottom rail. Give each node's position as \
the location of its main junction dot in the image, x and y as fractions of image width and \
height (0 to 1, y downward).

Components: one entry per element, with its position (center, fractions of image size) and \
orientation as drawn. `ref` is a unique designator starting with the SPICE letter for its \
type (R, C, L, V, I, E, G, F, H, D, and U for op-amps); reuse labels from the figure when \
present. `value` is a plain number in base units (ohms, farads, henries, volts, amps, or the \
gain for dependent sources) using SPICE suffixes if helpful ("12", "4.7k", "100n").

`nodes` order matters - be careful, this is where most mistakes happen:
- resistor/capacitor/inductor: the two nodes, in either order.
- voltage_source: [node at the + terminal, node at the - terminal].
- current_source: [node the arrow points AWAY from, node the arrow points TOWARD].
- diode: [anode, cathode] (the triangle points from anode to the bar at the cathode).
- vcvs / vccs: [output + (or arrow tail for vccs), output - (or arrow head), control +, control -].
- cccs / ccvs: [output + (or arrow tail), output - (or arrow head)]; set `control_element` to the \
ref of the element whose current controls it (positive when flowing from that element's first \
node to its second). Add an explicit element if the control current is through a wire.
- opamp (ideal): [non-inverting input, inverting input, output].

If the figure shows a labeled current arrow on an element (e.g. "I3" with an arrow), set \
`label` to that text and `label_direction` to [node the arrow comes from, node it goes to]. \
Otherwise use the element's printed name, or null. If a labeled current flows in a plain wire \
(no element), split that wire with an extra node and insert a voltage_source of value "0" \
there (an ammeter), carrying the label and direction, with nodes [where the arrow comes from, \
where it goes].

`given_answers`: if the image already states numeric answers (e.g. "V2 = 4.69 V"), list them, \
with `kind` and `target` (the node name for a voltage, the component ref for a current). \
Otherwise an empty list.

`summary`: one or two sentences describing the circuit. `question`: what the problem asks, \
if it asks anything. `notes`: anything ambiguous or assumed (unreadable values, a source \
whose polarity is unclear), or "none". If the image is not a circuit diagram, set \
is_circuit to false and leave the lists empty. Only DC and resistive circuits with the \
listed element types can be simulated; describe anything else in notes."""


class ExtractionError(ValueError):
    pass


def _clean_name(name: str) -> str:
    n = re.sub(r"[^a-z0-9_]", "_", name.strip().lower()) or "n"
    return n if not n[0].isdigit() else f"n{n}"


def to_netlist(raw: dict) -> tuple[Circuit, dict, dict, list[str]]:
    """Convert the model's JSON into (circuit, layout, labels, warnings)."""
    warnings: list[str] = []
    ref_nodes = [n["name"] for n in raw["nodes"] if n["is_reference"]]
    reference = ref_nodes[0] if ref_nodes else None
    if not reference:
        warnings.append("No reference node was identified; using the first node as ground.")
        reference = raw["nodes"][0]["name"] if raw["nodes"] else "0"

    def node(name: str) -> str:
        return "0" if name == reference else _clean_name(name)

    lines = [f"* {raw.get('summary', 'circuit from image')[:80]}"]
    refs: dict[str, str] = {}
    pending_control: list[tuple[dict, str]] = []
    for comp in raw["components"]:
        letter = COMPONENT_TYPES[comp["type"]]
        base = re.sub(r"[^A-Za-z0-9_]", "", comp["ref"]) or "P"
        ref = base if base[0].upper() == letter else f"{letter}{base}"
        while ref.lower() in refs:
            ref += "x"
        refs[ref.lower()] = ref
        comp["_ref"] = ref
        n = [node(x) for x in comp["nodes"]]
        value = comp["value"].strip()
        if letter in "RCL":
            lines.append(f"{ref} {n[0]} {n[1]} {value}")
        elif letter in "VI":
            lines.append(f"{ref} {n[0]} {n[1]} DC {value}")
        elif letter in "EG":
            lines.append(f"{ref} {n[0]} {n[1]} {n[2]} {n[3]} {value}")
        elif letter in "FH":
            pending_control.append((comp, f"{ref} {n[0]} {n[1]} {{ctl}} {value}"))
        elif letter == "D":
            lines.append(f"{ref} {n[0]} {n[1]} D1N4148")
        elif letter == "X":
            lines.append(f"{ref} {n[0]} {n[1]} {n[2]} IDEAL_OPAMP")

    # Current-controlled sources sense current through a 0 V source in series with the
    # controlling element (SPICE's way of measuring a branch current).
    for comp, template in pending_control:
        target = refs.get(_clean_ref(comp.get("control_element") or "", refs))
        if not target:
            warnings.append(f"{comp['_ref']}: controlling element not found; source skipped.")
            continue
        sense = f"Vsense_{target}"
        for i, line in enumerate(lines):
            parts = line.split()
            if parts[0] == target:
                mid = f"sense_{target.lower()}"
                parts[2], tail = mid, parts[2]
                lines[i] = " ".join(parts)
                lines.append(f"{sense} {mid} {tail} DC 0")
                break
        lines.append(template.replace("{ctl}", sense))

    try:
        circuit = parse_netlist("\n".join(lines) + "\n")
    except NetlistError as e:
        raise ExtractionError(f"could not build a netlist from the reading: {e}") from None

    layout = {
        "nodes": {node(n["name"]): [n["x"], n["y"]] for n in raw["nodes"]},
        "components": {c["_ref"]: [c["x"], c["y"], c["orientation"]] for c in raw["components"]},
    }
    labels = {
        "nodes": {node(n["name"]): n["label"] for n in raw["nodes"] if n.get("label")},
        "components": {c["_ref"]: {"label": c["label"],
                                   "direction": [node(x) for x in c["label_direction"]]
                                   if c.get("label_direction") else None}
                       for c in raw["components"] if c.get("label")},
    }
    return circuit, layout, labels, warnings


def _clean_ref(name: str, refs: dict) -> str:
    key = re.sub(r"[^A-Za-z0-9_]", "", name).lower()
    if key in refs:
        return key
    return next((k for k in refs if k.endswith(key) and key), key)


def extract_circuit(llm: JsonLLM, image: bytes, media_type: str) -> dict:
    """Returns {"raw", "circuit", "layout", "labels", "warnings", "cost"}."""
    if media_type not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
        raise ExtractionError(f"unsupported image type {media_type}")
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                     "data": base64.standard_b64encode(image).decode()}},
        {"type": "text", "text": "Transcribe this circuit."},
    ]
    raw, _, cost = llm.json(SYSTEM, [{"role": "user", "content": content}], EXTRACT_SCHEMA)
    if not raw["is_circuit"] or not raw["components"]:
        raise ExtractionError("That image doesn't look like a circuit diagram I can read. "
                              + (raw.get("notes") or ""))
    circuit, layout, labels, warnings = to_netlist(raw)
    return {"raw": raw, "circuit": circuit, "layout": layout, "labels": labels,
            "warnings": warnings, "cost": cost}


def check_given_answers(raw: dict, circuit: Circuit, sim) -> list[dict]:
    """Compare answers printed in the image with our simulation (a check on the reading)."""
    out = []
    names = set(circuit.nodes(include_ground=True))
    for g in raw.get("given_answers", []):
        target = g["target"].strip().lower()
        measured = None
        if g["kind"] == "node_voltage":
            t = "0" if target not in names and target in ("gnd", "ground") else _clean_name(target)
            if t in names and sim.ok:
                measured = sim.voltage(t)
        else:
            comp = next((c for c in circuit.components if c.ref.lower() == target), None)
            if comp is not None and sim.ok:
                from .scene import _two_terminal_current
                v = {n: sim.voltage(n) for n in names}
                cur = _two_terminal_current(comp, sim, v) if len(comp.nodes) == 2 else None
                measured = abs(cur) if cur is not None else None
                g = {**g, "value": abs(g["value"])}
        ok = measured is not None and abs(measured - g["value"]) <= max(0.02 * abs(g["value"]), 0.01)
        out.append({"quantity": g["quantity"], "given": g["value"], "simulated": measured,
                    "match": ok})
    return out
