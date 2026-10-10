"""Rules-only baseline: no spec, no description, no LLM.

It flags a circuit using only things that are wrong regardless of intent: topology errors
and physically implausible operating points (an LED that never lights, a part dissipating
watts, an op-amp pinned to a rail, a transistor that is fully off). This is the bar every
smarter method has to beat, and its false alarms show why intent matters: an oscillator's
op-amp sits at a rail by design.
"""

from __future__ import annotations

from ..checks import static_checks
from ..edits import Edit
from ..netlist import Circuit
from ..simulator import Analyses, SimResult, simulate
from .base import CaseInput, Diagnosis, dedupe, neighbors

LED_MIN_CURRENT = 0.5e-3
DIODE_MAX_CURRENT = 0.2
SOURCE_MAX_CURRENT = 0.5
RESISTOR_MAX_POWER = 1.0
RAIL_MARGIN = 0.5
BJT_CUTOFF_CURRENT = 10e-6


class RulesDiagnoser:
    name = "rules"
    uses_spec = False

    def diagnose(self, case: CaseInput) -> Diagnosis:
        c = case.circuit
        suspects: list[str] = []
        notes: list[str] = []
        fix: list[Edit] | None = None

        for f in static_checks(c):
            notes.append(f.message)
            suspects += f.refs
            for node in f.nodes:
                suspects += [ref for ref, _ in c.connections().get(node, [])]

        sim = simulate(c, Analyses(op=True))
        if not sim.ok:
            notes.append("operating point failed to converge: " + "; ".join(sim.errors[:2]))
            return Diagnosis(True, dedupe(suspects), None, notes, sims=1)

        for comp in c.components:
            ref = comp.ref
            if comp.kind == "D":
                i = sim.current(ref) or 0.0
                va, vk = (sim.voltage(n) for n in comp.nodes)
                model = comp.value.upper()
                if model.startswith("LED") and i < LED_MIN_CURRENT:
                    notes.append(f"{ref} (LED) carries only {i * 1e3:.3f} mA, so it is dark")
                    suspects += [ref] + neighbors(c, [ref])
                    if va < vk - 0.5:
                        notes.append(f"{ref} is reverse biased; it is probably in backwards")
                        fix = fix or [Edit("swap_pins", ref=ref, pins=(0, 1))]
                if model.startswith("DZ") and i > 1e-3 and va > vk:
                    notes.append(f"Zener {ref} is forward biased; it is probably in backwards")
                    suspects.append(ref)
                    fix = fix or [Edit("swap_pins", ref=ref, pins=(0, 1))]
                if abs(i) > DIODE_MAX_CURRENT:
                    notes.append(f"{ref} carries {abs(i):.2f} A, enough to destroy it")
                    suspects += [ref] + neighbors(c, [ref])
            elif comp.kind == "R":
                i, r = sim.current(ref), comp.numeric_value
                if i is not None and r and i * i * r > RESISTOR_MAX_POWER:
                    notes.append(f"{ref} dissipates {i * i * r:.1f} W")
                    suspects += [ref] + neighbors(c, [ref])
            elif comp.kind == "V":
                i = sim.current(ref)
                if i is not None and abs(i) > SOURCE_MAX_CURRENT:
                    notes.append(f"{ref} supplies {abs(i):.1f} A; something is shorted")
                    suspects += neighbors(c, [ref]) + [ref]
            elif comp.kind == "Q":
                ic = sim.op.get(f"@{ref.lower()}[ic]")
                if ic is not None and abs(ic) < BJT_CUTOFF_CURRENT:
                    notes.append(f"{ref} is in cutoff (Ic = {ic * 1e6:.2f} uA)")
                    suspects += [ref] + neighbors(c, [ref])
            elif comp.kind == "X" and comp.value.upper() == "OPAMP" and len(comp.nodes) == 5:
                suspects += self._check_opamp(c, sim, comp.ref, notes)

        return Diagnosis(bool(notes), dedupe(suspects), fix, notes, sims=1)

    @staticmethod
    def _check_opamp(c: Circuit, sim: SimResult, ref: str, notes: list[str]) -> list[str]:
        inp, inn, out, vcc, vee = c.component(ref).nodes
        v_out, v_cc, v_ee = sim.voltage(out), sim.voltage(vcc), sim.voltage(vee)
        if v_cc - v_ee < 1.0:
            notes.append(f"{ref} has no supply voltage across its power pins")
            return [ref] + neighbors(c, [ref])
        if v_out > v_cc - RAIL_MARGIN or v_out < v_ee + RAIL_MARGIN:
            notes.append(f"{ref} output is stuck at a supply rail ({v_out:.2f} V)")
            return [ref] + neighbors(c, [ref])
        return []
