"""End-to-end: every example meets its spec, and a known fault in each one is caught."""

from pathlib import Path

import pytest

from workbench import Edit, apply_edits, check_spec, load_netlist, load_spec, simulate
from workbench.simulator import ngspice_available

pytestmark = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")

EXAMPLES = Path(__file__).parent.parent / "examples"

# One representative fault per example; the benchmark generates many more.
FAULTS = {
    "voltage_divider": [Edit("set_value", ref="R2", value="68k")],          # wrong value (x10)
    "rc_lowpass": [Edit("set_value", ref="C1", value="1u")],                # cutoff off by 10x
    "led_driver": [Edit("swap_pins", ref="D1", pins=(0, 1))],               # LED backwards
    "inverting_amp": [Edit("swap_pins", ref="X1", pins=(0, 1))],            # op-amp inputs swapped
    "half_wave_rectifier": [Edit("swap_pins", ref="D1", pins=(0, 1))],      # diode backwards
}


def run(name, edits=()):
    circuit = apply_edits(load_netlist(EXAMPLES / name / "circuit.cir"), list(edits))
    spec = load_spec(EXAMPLES / name / "spec.json")
    return check_spec(spec, simulate(circuit, spec.analyses), circuit)


ALL_EXAMPLES = sorted(p.name for p in EXAMPLES.iterdir() if (p / "spec.json").exists())


@pytest.mark.parametrize("name", ALL_EXAMPLES)
def test_example_meets_spec(name):
    report = run(name)
    assert report.passed, [r.message for r in report.failures]


@pytest.mark.parametrize("name", sorted(FAULTS))
def test_injected_fault_is_detected(name):
    report = run(name, FAULTS[name])
    assert not report.passed


def test_divider_values():
    report = run("voltage_divider")
    assert report.results[0].measured == pytest.approx(9 * 6.8 / 18.8, rel=1e-6)


def test_swapped_opamp_inputs_latch_to_rail():
    # Positive feedback has a valid but unstable DC solution; the simulator must not report it.
    report = run("summing_amp", [Edit("swap_pins", ref="X1", pins=(0, 1))])
    assert not report.passed
    assert abs(report.results[0].measured) > 10
