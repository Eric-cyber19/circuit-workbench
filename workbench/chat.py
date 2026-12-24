"""Ask questions about a circuit. Claude answers with the simulation results in front of it
and can run the simulator itself for "what if" questions, so numbers are computed, not
guessed.

Modes: "tutor" (default) explains the method and gives hints before final numbers;
"direct" answers straight away.
"""

from __future__ import annotations

import json

import anthropic

from .diagnose.llm import EDIT_SCHEMA, _edits
from .edits import EditError, apply_edits
from .llm import DEFAULT_MODEL, FALLBACK_BETA, Usage, api_errors, make_client, unescape_text
from .netlist import Circuit
from .scene import build_scene
from .simulator import simulate
from .units import format_value

MAX_TOOL_ROUNDS = 4

TOOLS = [{
    "name": "simulate_change",
    "description": ("Re-simulate the circuit with hypothetical changes and get every node "
                    "voltage and part current. Use for what-if questions (change a value, "
                    "remove or add a part, flip a source). Changes are applied to the "
                    "ORIGINAL circuit each time."),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"edits": {"type": "array", "items": EDIT_SCHEMA}},
        "required": ["edits"],
        "additionalProperties": False,
    },
}]

STYLE = {
    "tutor": """You are a patient circuits tutor. The student may be working on homework, so \
teach rather than hand over answers: explain the relevant method (KCL/KVL, node-voltage, \
mesh, Thevenin, ...), set up the equations with them, and give hints. Give a final number \
when they ask for it directly or have clearly made an attempt, and then show how it follows \
from the equations.""",
    "direct": """Answer directly and concisely, with the numbers. Briefly show the key \
equation or reasoning behind each number.""",
}

BASE = """You help people understand a specific circuit. The circuit has been simulated with \
ngspice and the results are below; they are exact for this circuit, so rely on them instead \
of re-deriving numbers by hand (but do explain the reasoning). Use the problem's own labels \
(e.g. V2, I3) when they exist. Conventional current; "->" gives the direction of positive \
current. For what-if questions, call simulate_change rather than estimating. Keep answers \
short: a few sentences or a compact equation list; use plain text and simple Unicode, not \
LaTeX."""


def describe_results(scene: dict) -> str:
    lines = ["Node voltages (relative to the reference node, 0 V):"]
    for n in scene["nodes"]:
        tag = f" [{n['label']}]" if n["label"] not in (n["name"], "ground") else ""
        lines.append(f"  {n['name']}{tag}: {format_value(n['voltage'])}V")
    lines.append("Parts (current from first node to second; power absorbed, negative = delivered):")
    for c in scene["components"]:
        desc = f"  {c['ref']} ({c['kindName']}, {c['value']}) between {' and '.join(c['nodes'])}"
        if c["current"] is not None:
            desc += (f": I = {format_value(c['current'])}A {c['nodes'][0]}->{c['nodes'][1]},"
                     f" P = {format_value(c['power'])}W")
        if c.get("label"):
            d = c.get("labelDirection")
            desc += f"  [labeled {c['label']}" + (f", arrow {d[0]}->{d[1]}" if d else "") + "]"
        lines.append(desc)
    if scene.get("warnings"):
        lines.append("Topology warnings: " + "; ".join(scene["warnings"]))
    return "\n".join(lines)


class CircuitChat:
    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "medium",
                 client: anthropic.Anthropic | None = None):
        self.model = model
        self.effort = effort
        self.client = client or make_client()
        self.usage = Usage()

    def answer(self, circuit: Circuit, scene: dict, question: str, history: list[dict],
               context: str = "", mode: str = "tutor") -> tuple[str, float]:
        system = "\n\n".join([
            BASE, STYLE.get(mode, STYLE["tutor"]),
            f"Problem context: {context}" if context else "",
            "Netlist:\n" + circuit.to_spice(),
            describe_results(scene),
        ])
        messages = [{"role": m["role"], "content": m["content"]}
                    for m in history[-12:] if m.get("role") in ("user", "assistant") and m.get("content")]
        messages.append({"role": "user", "content": question})
        extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"} if self.model == "claude-opus-5" else {}
        cost = 0.0

        for _ in range(MAX_TOOL_ROUNDS + 1):
            with api_errors(), self.client.beta.messages.stream(
                model=self.model, max_tokens=16000,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=messages, tools=TOOLS,
                output_config={"effort": self.effort}, **extra,
            ) as stream:
                response = stream.get_final_message()
            cost += self.usage.add(response.usage, response.model)
            if response.stop_reason == "refusal":
                return "Sorry, I can't help with that request.", cost
            if response.stop_reason != "tool_use":
                text = "".join(b.text for b in response.content if b.type == "text").strip()
                return unescape_text(text) or "(no answer)", cost

            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                **self._run_tool(circuit, block.input)})
            messages.append({"role": "user", "content": results})
        return "I ran out of simulation steps for that question; try asking it more narrowly.", cost

    @staticmethod
    def _run_tool(circuit: Circuit, args: dict) -> dict:
        try:
            edits = _edits(args.get("edits", []))
            changed = apply_edits(circuit, edits)
        except (EditError, KeyError, ValueError, TypeError) as e:
            return {"content": f"Could not apply those changes: {e}", "is_error": True}
        sim = simulate(changed)
        if not sim.ok:
            return {"content": "Simulation failed: " + "; ".join(sim.errors[:3]), "is_error": True}
        scene = build_scene(changed, sim)
        summary = "Changes: " + "; ".join(e.describe() for e in edits) + "\n" + describe_results(scene)
        return {"content": summary}


def scene_to_json(scene: dict) -> str:
    return json.dumps(scene)
