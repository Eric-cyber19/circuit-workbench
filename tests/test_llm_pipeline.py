"""LLM pipeline plumbing, tested with a scripted fake LLM (no API calls, no cost)."""

from pathlib import Path

import pytest

from workbench import Edit, apply_edits, load_netlist
from workbench.bench.evaluate import grade_case
from workbench.diagnose import CaseInput
from workbench.diagnose.llm import LLMOnlyDiagnoser, LLMSimDiagnoser, LLMSpecSearchDiagnoser
from workbench.simulator import ngspice_available
from workbench.spec_compiler import SpecCache, compile_spec

EXAMPLES = Path(__file__).parent.parent / "examples"
needs_sim = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")

NULLS = {k: None for k in ("node", "ref_node", "input", "element", "response", "freq",
                           "expected", "tol", "tol_pct", "min", "max")}


def assertion(**kw):
    return {**NULLS, "description": kw.pop("description", "check"), **kw}


DIVIDER_SPEC = {
    "design_notes": "Vout = 9 * R2 / (R1 + R2) should be about 3.3 V.",
    "analyses": {"op": True, "ac": None, "tran": None},
    "assertions": [assertion(type="dc_voltage", node="out", expected=3.3, tol_pct=5)],
}


def edit(**kw):
    return {"op": None, "ref": None, "value": None, "node": None, "line": None,
            "pin": None, "pins": None, **kw}


def diagnosis(faulty=True, suspects=("R2",), fix=()):
    return {"faulty": faulty, "suspects": list(suspects),
            "fix": list(fix), "explanation": "R2 is the wrong value."}


class FakeLLM:
    model = "fake-model"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def json(self, system, messages, schema):
        self.calls.append(messages)
        out = self.responses.pop(0)
        return out, [{"type": "text", "text": "..."}], 0.01


def divider():
    return load_netlist(EXAMPLES / "voltage_divider" / "circuit.cir")


def test_compile_spec_retries_on_unknown_node():
    bad = {**DIVIDER_SPEC, "assertions": [assertion(type="dc_voltage", node="vout", expected=3.3, tol_pct=5)]}
    llm = FakeLLM([bad, DIVIDER_SPEC])
    spec, cost = compile_spec(llm, divider(), "3.3 V out")
    assert spec["assertions"][0]["node"] == "out"
    assert "tol" not in spec["assertions"][0]  # nulls stripped
    assert cost == pytest.approx(0.02)
    assert "does not exist" in llm.calls[1][-1]["content"]


def test_compile_spec_gives_up():
    bad = {**DIVIDER_SPEC, "assertions": [assertion(type="dc_voltage", node="nope", expected=1)]}
    with pytest.raises(ValueError):
        compile_spec(FakeLLM([bad, bad]), divider(), "x")


def test_spec_cache_reuses_compilation(tmp_path):
    cache = SpecCache(tmp_path)
    llm = FakeLLM([DIVIDER_SPEC])
    s1, c1 = cache.get_or_compile(llm, divider(), "3.3 V out")
    s2, c2 = cache.get_or_compile(llm, divider(), "3.3 V out")  # no second response needed
    assert s1 == s2 and c1 == c2 == pytest.approx(0.01)


@needs_sim
def test_llm_sim_skips_diagnosis_when_spec_passes(tmp_path):
    llm = FakeLLM([DIVIDER_SPEC])  # only the spec call; a diagnosis call would raise
    d = LLMSimDiagnoser(llm, SpecCache(tmp_path)).diagnose(CaseInput(divider(), "3.3 V out"))
    assert not d.faulty


@needs_sim
def test_llm_sim_retries_until_fix_verifies(tmp_path):
    broken = apply_edits(divider(), [Edit("set_value", ref="R2", value="68k")])
    llm = FakeLLM([
        DIVIDER_SPEC,
        diagnosis(suspects=["R1"], fix=[edit(op="set_value", ref="R1", value="1")]),   # wrong
        diagnosis(suspects=["R2", "R1"], fix=[edit(op="set_value", ref="R2", value="6.8k")]),
    ])
    d = LLMSimDiagnoser(llm, SpecCache(tmp_path)).diagnose(CaseInput(broken, "3.3 V out"))
    assert d.faulty and d.extras["verified"] and d.extras["attempts"] == 2
    assert d.fix == [Edit("set_value", ref="R2", value="6.8k")]
    assert "does not meet the spec" in llm.calls[-1][-1]["content"]  # failure was fed back
    assert d.cost_usd == pytest.approx(0.03)

    case = {"id": "t", "base": "voltage_divider", "split": "dev", "label": "faulty",
            "spec": "examples/voltage_divider/spec.json", "netlist": broken.to_spice(),
            "fault": {"type": "wrong_value", "refs": ["R2"]}}
    rec = grade_case(case, d, divider())
    assert rec["fix_pass"] and rec["fix_exact"] and rec["top1"]
    assert rec["fix_pass_first"] is False  # the ablation: first fix alone would have failed


@needs_sim
def test_llm_sim_bad_edit_is_reported_back(tmp_path):
    broken = apply_edits(divider(), [Edit("set_value", ref="R2", value="68k")])
    llm = FakeLLM([
        DIVIDER_SPEC,
        diagnosis(fix=[edit(op="set_value", ref="R99", value="1k")]),
        diagnosis(fix=[edit(op="set_value", ref="R2", value="6.8k")]),
    ])
    d = LLMSimDiagnoser(llm, SpecCache(tmp_path)).diagnose(CaseInput(broken, "3.3 V out"))
    assert d.extras["verified"]
    assert "could not be applied" in llm.calls[-1][-1]["content"]


def test_llm_only_parses_fix():
    llm = FakeLLM([diagnosis(fix=[edit(op="swap_pins", ref="D1", pins=[0, 1])])])
    d = LLMOnlyDiagnoser(llm).diagnose(CaseInput(divider(), "x"))
    assert d.faulty and d.fix == [Edit("swap_pins", ref="D1", pins=(0, 1))]


@needs_sim
def test_llm_spec_search_uses_compiled_spec(tmp_path):
    broken = apply_edits(divider(), [Edit("set_value", ref="R2", value="68k")])
    d = LLMSpecSearchDiagnoser(FakeLLM([DIVIDER_SPEC]), SpecCache(tmp_path)).diagnose(
        CaseInput(broken, "3.3 V out"))
    assert d.faulty and d.fix and d.cost_usd == pytest.approx(0.01)


class TruncatingLLM(FakeLLM):
    """Answers from the script until it runs out, then behaves like a runaway response."""

    def json(self, system, messages, schema):
        if not self.responses:
            from workbench.llm import LLMTruncated
            self.calls.append(messages)
            err = LLMTruncated("used all output tokens without answering")
            err.cost = 0.6
            raise err
        return super().json(system, messages, schema)


@needs_sim
def test_llm_sim_runaway_diagnosis_is_reported_not_retried(tmp_path):
    broken = apply_edits(divider(), [Edit("set_value", ref="R2", value="68k")])
    llm = TruncatingLLM([DIVIDER_SPEC])  # spec compiles, then the diagnosis call runs away
    d = LLMSimDiagnoser(llm, SpecCache(tmp_path)).diagnose(CaseInput(broken, "3.3 V out"))
    assert d.faulty                    # the spec failure was still detected and reported
    assert d.fix is None and d.extras["truncated"]
    assert len(llm.calls) == 2         # exactly one diagnosis call: no expensive retries
    assert d.cost_usd == pytest.approx(0.61)


def test_llm_only_runaway_counts_as_no_answer():
    d = LLMOnlyDiagnoser(TruncatingLLM([])).diagnose(CaseInput(divider(), "x"))
    assert not d.faulty and d.extras["truncated"] and d.cost_usd == pytest.approx(0.6)
