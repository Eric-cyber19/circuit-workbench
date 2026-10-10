"""LLM diagnosers.

  llm_only         Claude reads the netlist and description and reasons, no simulator.
  llm_sim          Claude compiles the description into a spec, the simulator checks it,
                   Claude diagnoses from the measured discrepancies and proposes a fix,
                   the fix is re-simulated, and failures are fed back (up to 3 attempts).
                   The first attempt's fix is kept too, so one run also yields the
                   "no verify-and-retry" ablation.
  llm_spec_search  Claude only compiles the spec; brute-force search does the repair.
"""

from __future__ import annotations

import dataclasses

from ..checks import static_checks
from ..edits import Edit, EditError, apply_edits
from ..llm import JsonLLM, LLMTruncated
from ..netlist import Circuit
from ..simulator import SimResult, simulate
from ..spec import Spec, SpecReport, check_spec
from ..spec_compiler import SpecCache
from ..units import format_value
from .base import CaseInput, Diagnosis, dedupe
from .search import SearchDiagnoser

_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}

EDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": ["set_value", "rewire", "swap_pins", "remove", "add"]},
        "ref": _STR, "value": _STR, "node": _STR, "line": _STR,
        "pin": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "pins": {"anyOf": [{"type": "array", "items": {"type": "integer"}}, {"type": "null"}]},
    },
    "required": ["op", "ref", "value", "node", "line", "pin", "pins"],
    "additionalProperties": False,
}

DIAGNOSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "faulty": {"type": "boolean"},
        "suspects": {"type": "array", "items": {"type": "string"}},
        "fix": {"type": "array", "items": EDIT_SCHEMA},
        "explanation": {"type": "string"},
    },
    "required": ["faulty", "suspects", "fix", "explanation"],
    "additionalProperties": False,
}

EDIT_HELP = """Fixes are a list of at most 3 edits, using these operations (pins are 0-based \
indices into the component's pin list shown below; set unused fields to null):
- {"op": "set_value", "ref": "R2", "value": "10k"}       change a value (SPICE notation)
- {"op": "swap_pins", "ref": "D1", "pins": [0, 1]}       flip a part (diode, transistor C/E: [0, 2], op-amp inputs: [0, 1], battery)
- {"op": "rewire", "ref": "R1", "pin": 1, "node": "out"} move one pin to another node
- {"op": "remove", "ref": "R5"}                          remove a part that shouldn't be there
- {"op": "add", "line": "C3 out 0 100n"}                 add a missing part (a SPICE line)
Prefer the smallest fix that restores what the student evidently meant to build. Do not \
redesign the circuit, and do not remove parts the description relies on."""

SYSTEM_SIM = f"""You are a circuit-debugging assistant for students. You get a student's \
netlist, their description of what it should do, a specification compiled from that \
description, and real ngspice simulation results checked against the spec.

Decide whether the circuit has a construction fault, rank the components most likely at \
fault (most likely first; use reference designators exactly as in the netlist), and \
propose a fix. Your fix will be applied and re-simulated against the spec.

Ground your reasoning in the measured numbers: compare them with what the intended circuit \
would produce and work out which single mistake explains all the discrepancies. Typical \
student mistakes: a value off by 10x or 1000x (color bands, k vs M, n vs u), a part in \
backwards, op-amp inputs swapped, a leg not inserted (open), a stray short across a part, \
a pin in the wrong breadboard row.

If every failing assertion looks like an over-strict or mistaken spec rather than a real \
fault in the circuit, you may set faulty to false.

{EDIT_HELP}

`explanation` is for the student: two or three plain sentences saying what is wrong, how \
the simulation shows it, and what to change."""

SYSTEM_NO_SIM = f"""You are a circuit-debugging assistant for students. You get a student's \
netlist and their description of what it should do. You have no simulator: reason from the \
circuit itself.

Decide whether the circuit has a construction fault that stops it doing what the student \
describes. Real parts have about 5 % tolerance; that alone is not a fault. Typical student \
mistakes: a value off by 10x or 1000x (color bands, k vs M, n vs u), a part in backwards, \
op-amp inputs swapped, a leg not inserted (open), a stray short across a part, a pin in \
the wrong breadboard row.

If you find a fault, rank the components most likely at fault (most likely first; use \
reference designators exactly as in the netlist) and propose a fix. If the circuit is \
fine, set faulty to false, leave suspects and fix empty.

{EDIT_HELP}

`explanation` is for the student: two or three plain sentences."""


def describe_circuit(c: Circuit) -> str:
    rows = []
    for comp in c.components:
        pins = ", ".join(f"pin {i} {name}={node}" for i, (name, node)
                         in enumerate(zip(comp.pin_names(), comp.nodes)))
        rows.append(f"  {comp.ref}: {comp.value}{(' ' + comp.params) if comp.params else ''}  [{pins}]")
    return "Netlist:\n" + c.to_spice() + "\nComponents and pins:\n" + "\n".join(rows)


def describe_operating_point(c: Circuit, sim: SimResult) -> str:
    if not sim.ok:
        return "Simulation failed: " + "; ".join(sim.errors[:3])
    if not sim.op:
        return ""
    lines = ["DC operating point:"]
    lines.append("  " + ", ".join(f"V({n})={format_value(sim.voltage(n))}V" for n in c.nodes()))
    currents = []
    for comp in c.components:
        i = sim.current(comp.ref)
        if i is not None:
            currents.append(f"I({comp.ref})={format_value(i)}A")
    if currents:
        lines.append("  " + ", ".join(currents))
    lines += [f"  note: {n}" for n in sim.notes]
    return "\n".join(lines)


def describe_report(report: SpecReport) -> str:
    lines = ["Spec check against simulation:"]
    lines += [f"  {'PASS' if r.passed else 'FAIL'}  {r.message}" for r in report.results]
    if not report.sim_ok:
        lines.append("  simulation errors: " + "; ".join(report.sim_errors[:3]))
    return "\n".join(lines)


def _edits(raw: list[dict]) -> list[Edit]:
    return [Edit.from_dict({k: v for k, v in e.items() if v is not None}) for e in raw]


def _diagnosis_from(out: dict, fix: list[Edit] | None, cost: float, sims: int,
                    notes: list[str], extras: dict | None = None) -> Diagnosis:
    return Diagnosis(bool(out["faulty"]), dedupe(out["suspects"]), fix or None,
                     notes + [out["explanation"]], sims=sims, cost_usd=cost,
                     extras=extras or {})


class LLMOnlyDiagnoser:
    uses_spec = False

    def __init__(self, llm: JsonLLM, name: str = "llm_only"):
        self.llm = llm
        self.name = name

    def diagnose(self, case: CaseInput) -> Diagnosis:
        msg = f"Intended behavior (from the student):\n{case.description}\n\n{describe_circuit(case.circuit)}"
        try:
            out, _, cost = self.llm.json(SYSTEM_NO_SIM, [{"role": "user", "content": msg}],
                                         DIAGNOSIS_SCHEMA)
        except LLMTruncated as e:
            return Diagnosis(False, notes=[f"no answer: {e}"], cost_usd=e.cost,
                             extras={"truncated": True})
        fix = _edits(out["fix"]) if out["faulty"] else None
        return _diagnosis_from(out, fix, cost, sims=0, notes=[])


class LLMSimDiagnoser:
    uses_spec = False

    def __init__(self, llm: JsonLLM, spec_cache: SpecCache, name: str = "llm_sim",
                 max_attempts: int = 3):
        self.llm = llm
        self.cache = spec_cache
        self.name = name
        self.max_attempts = max_attempts

    def _check(self, c: Circuit, spec: Spec) -> tuple[SpecReport, SimResult]:
        analyses = dataclasses.replace(spec.analyses, op=True)  # op point is useful context
        sim = simulate(c, analyses)
        return check_spec(spec, sim, c), sim

    def diagnose(self, case: CaseInput) -> Diagnosis:
        c = case.circuit
        try:
            spec_dict, cost = self.cache.get_or_compile(self.llm, c, case.description)
        except (ValueError, LLMTruncated) as e:
            return Diagnosis(False, notes=[f"could not compile a spec: {e}"],
                             cost_usd=getattr(e, "cost", 0.0), extras={"spec_failed": True})
        spec = Spec.from_dict(spec_dict)
        report, sim = self._check(c, spec)
        findings = static_checks(c)
        sims = 1
        notes = [f"compiled spec: {len(spec.assertions)} assertions"]
        if report.passed and not findings:
            return Diagnosis(False, notes=notes + ["circuit meets the compiled spec"],
                             sims=sims, cost_usd=cost)

        context = [
            f"Intended behavior (from the student):\n{case.description}",
            describe_circuit(c),
            "Spec compiled from the description:\n  " + spec_dict.get("description", ""),
            describe_report(report),
        ]
        if findings:
            context.append("Static topology checks:\n" + "\n".join(f"  {f.message}" for f in findings))
        context.append(describe_operating_point(c, sim))
        messages = [{"role": "user", "content": "\n\n".join(x for x in context if x)}]

        first_fix: list[Edit] | None = None
        out: dict = {}
        fix: list[Edit] | None = None
        for attempt in range(self.max_attempts):
            try:
                out, content, call_cost = self.llm.json(SYSTEM_SIM, messages, DIAGNOSIS_SCHEMA)
            except LLMTruncated as e:
                # The spec already failed, so the discrepancy is real and reported; the
                # model just couldn't settle on a diagnosis. Keep any earlier attempt's answer.
                cost += e.cost
                notes.append(f"diagnosis attempt {attempt + 1} gave no answer: {e}")
                return Diagnosis(True, dedupe(out.get("suspects", [])), fix, notes, sims=sims,
                                 cost_usd=cost, extras={"first_fix": first_fix, "verified": False,
                                                        "truncated": True, "attempts": attempt + 1})
            cost += call_cost
            if not out["faulty"]:
                return _diagnosis_from(out, None, cost, sims, notes + ["judged the spec, not the circuit, to be wrong"])
            fix = _edits(out["fix"])[:3] or None
            if attempt == 0:
                first_fix = fix
            if not fix:
                break
            try:
                fixed = apply_edits(c, fix)
            except EditError as e:
                feedback = f"That fix could not be applied: {e}. Use the edit format exactly."
            else:
                new_report, new_sim = self._check(fixed, spec)
                sims += 1
                if new_report.passed:
                    notes.append(f"fix verified by simulation on attempt {attempt + 1}")
                    return _diagnosis_from(out, fix, cost, sims, notes,
                                           {"first_fix": first_fix, "verified": True,
                                            "attempts": attempt + 1})
                feedback = ("I applied your fix and re-simulated. It does not meet the spec yet.\n\n"
                            + describe_report(new_report) + "\n\n"
                            + describe_operating_point(fixed, new_sim)
                            + "\n\nReconsider the diagnosis. Your next fix is applied to the "
                              "ORIGINAL netlist, not on top of this one.")
            messages += [{"role": "assistant", "content": content},
                         {"role": "user", "content": feedback}]

        notes.append("no fix passed the compiled spec")
        return _diagnosis_from(out, fix, cost, sims, notes,
                               {"first_fix": first_fix, "verified": False,
                                "attempts": self.max_attempts})


class LLMSpecSearchDiagnoser:
    uses_spec = False

    def __init__(self, llm: JsonLLM, spec_cache: SpecCache, name: str = "llm_spec_search"):
        self.llm = llm
        self.cache = spec_cache
        self.name = name
        self.search = SearchDiagnoser()

    def diagnose(self, case: CaseInput) -> Diagnosis:
        try:
            spec_dict, cost = self.cache.get_or_compile(self.llm, case.circuit, case.description)
        except (ValueError, LLMTruncated) as e:
            return Diagnosis(False, notes=[f"could not compile a spec: {e}"],
                             cost_usd=getattr(e, "cost", 0.0), extras={"spec_failed": True})
        d = self.search.diagnose(CaseInput(case.circuit, case.description, Spec.from_dict(spec_dict)))
        d.cost_usd += cost
        return d
