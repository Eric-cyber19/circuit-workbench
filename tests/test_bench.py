from pathlib import Path

import pytest

from workbench import Edit, apply_edits, load_netlist, load_spec
from workbench.bench.evaluate import _canonical, grade_case, wilson
from workbench.bench.faults import FAULT_GENERATORS
from workbench.diagnose import CaseInput, Diagnosis, RulesDiagnoser, SearchDiagnoser
from workbench.simulator import ngspice_available

EXAMPLES = Path(__file__).parent.parent / "examples"
needs_sim = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


def base(name):
    return load_netlist(EXAMPLES / name / "circuit.cir"), load_spec(EXAMPLES / name / "spec.json")


@pytest.mark.parametrize("name", ["led_driver", "inverting_amp", "common_emitter_amp"])
def test_every_fault_repair_restores_original(name):
    c, _ = base(name)
    for gen in FAULT_GENERATORS.values():
        for f in gen(c):
            restored = apply_edits(apply_edits(c, f.edits), f.repair)
            assert _canonical(restored) == _canonical(c), f.description


def test_injected_faults_leave_no_hints_in_netlist():
    c, _ = base("inverting_amp")
    for gen in FAULT_GENERATORS.values():
        for f in gen(c):
            text = apply_edits(c, f.edits).to_spice().lower()
            assert "short" not in text and "nc_" not in text and "fault" not in text


def test_fault_types_cover_polarized_and_opamp_parts():
    c, _ = base("inverting_amp")
    assert any(True for _ in FAULT_GENERATORS["swapped_inputs"](c))
    led, _ = base("led_driver")
    reversed_refs = {f.refs[0] for f in FAULT_GENERATORS["reversed"](led)}
    assert reversed_refs == {"D1", "V1"}


def test_wilson_interval():
    lo, hi = wilson(50, 100)
    assert lo < 0.5 < hi and hi - lo == pytest.approx(0.19, abs=0.01)
    assert wilson(0, 0) == (0.0, 0.0)


@needs_sim
def test_rules_catches_reversed_led_and_fixes_it():
    c, spec = base("led_driver")
    bad = apply_edits(c, [Edit("swap_pins", ref="D1", pins=(0, 1))])
    d = RulesDiagnoser().diagnose(CaseInput(bad, spec.description))
    assert d.faulty and d.suspects[0] == "D1"
    assert d.fix == [Edit("swap_pins", ref="D1", pins=(0, 1))]


@needs_sim
def test_rules_is_quiet_on_clean_divider():
    c, spec = base("voltage_divider")
    assert not RulesDiagnoser().diagnose(CaseInput(c, spec.description)).faulty


@needs_sim
def test_search_repairs_wrong_value_and_grades_as_exact():
    c, spec = base("voltage_divider")
    bad = apply_edits(c, [Edit("set_value", ref="R2", value="68k")])
    d = SearchDiagnoser(workers=8).diagnose(CaseInput(bad, spec.description, spec))
    assert d.faulty and d.fix
    case = {"id": "t", "base": "voltage_divider", "split": "dev", "label": "faulty",
            "spec": "examples/voltage_divider/spec.json", "netlist": bad.to_spice(),
            "fault": {"type": "wrong_value", "refs": ["R2"]}}
    rec = grade_case(case, d, c)
    assert rec["fix_pass"]
    assert rec["top3"]


@needs_sim
def test_grading_rejects_a_fix_that_does_not_work():
    c, _ = base("voltage_divider")
    bad = apply_edits(c, [Edit("set_value", ref="R2", value="68k")])
    case = {"id": "t", "base": "voltage_divider", "split": "dev", "label": "faulty",
            "spec": "examples/voltage_divider/spec.json", "netlist": bad.to_spice(),
            "fault": {"type": "wrong_value", "refs": ["R2"]}}
    wrong = Diagnosis(True, ["R1"], [Edit("set_value", ref="R1", value="1")])
    rec = grade_case(case, wrong, c)
    assert not rec["top1"] and not rec["fix_pass"] and not rec["fix_exact"]


@needs_sim
def test_benchmark_checkpoint_resumes_without_rerunning(tmp_path):
    from workbench.bench.evaluate import run_benchmark

    ids = ["voltage_divider/clean-0", "led_driver/reversed-1", "rc_lowpass/open-1"]
    ckpt = tmp_path / "run.partial.jsonl"
    first = run_benchmark(RulesDiagnoser(), ids=ids, checkpoint=ckpt, log=lambda *_: None)
    assert len(ckpt.read_text().splitlines()) == 3

    class MustNotRun:
        name, uses_spec = "rules", False

        def diagnose(self, case):
            raise AssertionError("resumed case was re-diagnosed")

    second = run_benchmark(MustNotRun(), ids=ids, checkpoint=ckpt, log=lambda *_: None)
    assert [r["id"] for r in second["records"]] == [r["id"] for r in first["records"]]
    assert second["summary"] == first["summary"]
