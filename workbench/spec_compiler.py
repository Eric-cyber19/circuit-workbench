"""Compile a student's plain-English intent into a machine-checkable Spec with Claude.

This is the step that makes "does the circuit do what I meant?" answerable by simulation.
The LLM sees the netlist (so it knows the node and part names) but is told the netlist
may be wrong: targets must come from the stated intent and standard design equations,
not from re-deriving whatever the possibly-broken component values happen to produce.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .llm import JsonLLM
from .netlist import Circuit
from .spec import MEASURES, Spec

_NUM = {"anyOf": [{"type": "number"}, {"type": "null"}]}
_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}

SPEC_SCHEMA = {
    "type": "object",
    "properties": {
        "design_notes": {"type": "string"},
        "analyses": {
            "type": "object",
            "properties": {
                "op": {"type": "boolean"},
                "ac": {"anyOf": [{"type": "null"}, {
                    "type": "object",
                    "properties": {"start": {"type": "number"}, "stop": {"type": "number"},
                                   "points_per_decade": {"type": "integer"}},
                    "required": ["start", "stop", "points_per_decade"],
                    "additionalProperties": False}]},
                "tran": {"anyOf": [{"type": "null"}, {
                    "type": "object",
                    "properties": {"step": {"type": "number"}, "stop": {"type": "number"},
                                   "start": {"type": "number"}},
                    "required": ["step", "stop", "start"],
                    "additionalProperties": False}]},
            },
            "required": ["op", "ac", "tran"],
            "additionalProperties": False,
        },
        "assertions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": sorted(MEASURES)},
                    "description": {"type": "string"},
                    "node": _STR, "ref_node": _STR, "input": _STR, "element": _STR,
                    "response": {"anyOf": [{"type": "string", "enum": ["lowpass", "highpass"]},
                                           {"type": "null"}]},
                    "freq": _NUM, "expected": _NUM, "tol": _NUM, "tol_pct": _NUM,
                    "min": _NUM, "max": _NUM,
                },
                "required": ["type", "description", "node", "ref_node", "input", "element",
                             "response", "freq", "expected", "tol", "tol_pct", "min", "max"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["design_notes", "analyses", "assertions"],
    "additionalProperties": False,
}

SYSTEM = """You turn a student's description of what their circuit should do into a \
machine-checkable specification that a SPICE simulator (ngspice) will test.

The student's netlist is included so you know the node names, part names and which \
sources exist. The netlist MAY CONTAIN A MISTAKE (a wrong value, a reversed part, a \
miswired pin, an open or short). Your spec must describe the INTENDED behavior. Derive \
targets from the description and from standard design equations for the evident circuit \
topology. Never compute a target from a component value that may be the mistake; if the \
description gives a number, use it.

Assertion types (node names are lowercase; ground is "0"):
- dc_voltage: operating-point voltage at `node` (optionally relative to `ref_node`). Needs analyses.op.
- dc_current: DC current magnitude through two-terminal `element` (resistor, diode, LED, voltage source). Needs analyses.op.
- ac_gain_db: gain |V(node)/V(input)| in dB at `freq` Hz. Needs analyses.ac and an AC source.
- cutoff_freq: -3 dB frequency relative to the passband peak; `response` is "lowpass" or "highpass". Needs analyses.ac.
- peak_freq: frequency of maximum gain (resonance). Needs analyses.ac.
- tran_max, tran_min, tran_pkpk, tran_mean, tran_final: statistics of V(node) over the transient window. Needs analyses.tran.
- tran_frequency: oscillation frequency of V(node) in the transient window. Needs analyses.tran.

Bounds: give either `expected` with a tolerance (`tol` absolute, or `tol_pct`), or `min` \
and/or `max`. Set every unused field to null.

Guidance:
- Assert what the student actually cares about: 2 to 4 assertions, each tied to a claim in \
the description. Don't assert things the description doesn't imply.
- Real parts have about 5 % tolerance. Use tolerances loose enough that a correctly built \
circuit passes (typically 5 to 10 %, or wider where the description is vague, e.g. \
"about", "roughly", "over 40 dB") but tight enough that a 2x error fails.
- Diodes drop about 0.6 to 0.8 V (rectifier), red LEDs about 1.7 to 2.0 V, the op-amp model \
swings to within 0.1 V of its rails.
- AC sweeps: cover at least a decade either side of the frequencies you assert on, \
50 points per decade. Transient: use a step of about 1/200 of the shortest period of \
interest, and set `start` late enough (several periods or RC time constants) that the \
circuit has settled before measuring.
- Only request analyses that your assertions need.
- design_notes: two or three sentences showing how you got the targets (equations and \
numbers), written for the student."""


def _user_message(circuit: Circuit, description: str) -> str:
    return (f"Intended behavior (from the student):\n{description}\n\n"
            f"Netlist:\n{circuit.to_spice()}")


def _clean(raw: dict) -> dict:
    """Drop the nulls structured output forces into every field."""
    analyses = {k: v for k, v in raw["analyses"].items() if v is not None}
    assertions = [{k: v for k, v in a.items() if v is not None} for a in raw["assertions"]]
    return {"description": raw.get("design_notes", ""), "analyses": analyses,
            "assertions": assertions}


def _problems(spec_dict: dict, circuit: Circuit) -> list[str]:
    nodes = set(circuit.nodes(include_ground=True))
    refs = {c.ref.lower() for c in circuit.components}
    out = []
    for a in spec_dict["assertions"]:
        for key in ("node", "ref_node", "input"):
            if key in a and a[key].lower() not in nodes:
                out.append(f"{a['type']}: node {a[key]!r} does not exist")
        if "element" in a and a["element"].lower() not in refs:
            out.append(f"{a['type']}: element {a['element']!r} does not exist")
        if not ({"expected", "min", "max"} & a.keys()):
            out.append(f"{a['type']}: needs expected or min/max")
    try:
        Spec.from_dict(spec_dict)
    except (ValueError, KeyError) as e:
        out.append(str(e))
    return out


def compile_spec(llm: JsonLLM, circuit: Circuit, description: str,
                 max_attempts: int = 2) -> tuple[dict, float]:
    """Returns (spec dict, cost in USD). Raises ValueError if no valid spec is produced."""
    messages = [{"role": "user", "content": _user_message(circuit, description)}]
    cost = 0.0
    problems: list[str] = []
    for _ in range(max_attempts):
        raw, content, c = llm.json(SYSTEM, messages, SPEC_SCHEMA)
        cost += c
        spec_dict = _clean(raw)
        problems = _problems(spec_dict, circuit)
        if not problems:
            return spec_dict, cost
        messages += [{"role": "assistant", "content": content},
                     {"role": "user", "content": "That spec has problems:\n- "
                      + "\n- ".join(problems) + "\nPlease return a corrected spec."}]
    raise ValueError("could not compile a valid spec: " + "; ".join(problems))


class SpecCache:
    """Disk cache of compiled specs, so several diagnosers (and reruns) share one LLM call."""

    def __init__(self, directory: Path):
        self.dir = directory

    def _path(self, model: str, circuit: Circuit, description: str) -> Path:
        h = hashlib.sha256((model + "\n" + description + "\n" + circuit.to_spice()).encode())
        return self.dir / model / f"{h.hexdigest()[:20]}.json"

    def get_or_compile(self, llm: JsonLLM, circuit: Circuit, description: str) -> tuple[dict, float]:
        """Returns (spec dict, cost of compiling it). The cost is the original compile cost
        even on a cache hit, so per-case cost reflects the real pipeline, not cache luck."""
        path = self._path(llm.model, circuit, description)
        if path.exists():
            entry = json.loads(path.read_text(encoding="utf-8"))
            return entry["spec"], entry["cost_usd"]
        spec_dict, cost = compile_spec(llm, circuit, description)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"spec": spec_dict, "cost_usd": cost}, indent=1) + "\n",
                        encoding="utf-8")
        return spec_dict, cost
