from .base import CaseInput, Diagnoser, Diagnosis
from .rules import RulesDiagnoser
from .search import SearchDiagnoser

LLM_DIAGNOSERS = ("llm_only", "llm_sim", "llm_spec_search")
DIAGNOSER_NAMES = ("rules", "search") + LLM_DIAGNOSERS


def build_diagnoser(name: str, model: str | None = None, effort: str | None = None, llm=None):
    """Construct a diagnoser by name. LLM diagnosers share one client and the spec cache."""
    if name == "rules":
        return RulesDiagnoser()
    if name == "search":
        return SearchDiagnoser()
    if name not in LLM_DIAGNOSERS:
        raise ValueError(f"unknown diagnoser {name!r}")

    from ..bench.build import BENCH_DIR
    from ..llm import DEFAULT_EFFORT, DEFAULT_MODEL, ClaudeJSON
    from ..spec_compiler import SpecCache
    from .llm import LLMOnlyDiagnoser, LLMSimDiagnoser, LLMSpecSearchDiagnoser

    llm = llm or ClaudeJSON(model or DEFAULT_MODEL, effort or DEFAULT_EFFORT)
    cache = SpecCache(BENCH_DIR / "cache" / "specs")
    if name == "llm_only":
        return LLMOnlyDiagnoser(llm)
    if name == "llm_sim":
        return LLMSimDiagnoser(llm, cache)
    return LLMSpecSearchDiagnoser(llm, cache)


__all__ = ["CaseInput", "DIAGNOSER_NAMES", "Diagnoser", "Diagnosis", "RulesDiagnoser",
           "SearchDiagnoser", "build_diagnoser"]
