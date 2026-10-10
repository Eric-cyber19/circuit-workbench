"""Run a diagnoser over the benchmark and grade it against the hidden oracle specs.

Metrics
  detection rate     faulty cases flagged as faulty                     (higher is better)
  false alarm rate   clean cases flagged as faulty                      (lower is better)
  localization @1/3  true faulty part ranked first / in the top 3       (faulty cases)
  fix pass rate      proposed fix makes the circuit pass the oracle    (faulty cases)
  fix exact rate     proposed fix restores the original design exactly  (faulty cases)

Rates come with 95 % Wilson intervals: the benchmark is a few hundred cases, so a few
points of difference between methods can be noise.
"""

from __future__ import annotations

import json
import math
import threading
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ..diagnose.base import CaseInput, Diagnoser, Diagnosis
from ..edits import EditError, apply_edits
from ..netlist import Circuit, parse_netlist
from ..simulator import simulate
from ..spec import check_spec, load_spec
from ..units import try_parse_value
from .build import BENCH_DIR, ROOT, load_cases

MAX_FIX_EDITS = 3  # a "fix" that rewrites the whole circuit isn't a fix


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def _canonical(c: Circuit) -> set[tuple]:
    out = set()
    for comp in c.components:
        v = try_parse_value(comp.value) if comp.kind in "RCL" else None
        value = round(v, 15) if v is not None else comp.value.lower()
        out.add((comp.ref.lower(), tuple(comp.nodes), value))
    return out


def grade_case(case: dict, diag: Diagnosis, original: Circuit | None) -> dict:
    spec = load_spec(ROOT / case["spec"])
    circuit = parse_netlist(case["netlist"])
    rec = {"id": case["id"], "base": case["base"], "split": case["split"],
           "label": case["label"], "fault_type": case["fault"]["type"] if case["fault"] else None,
           "predicted_faulty": diag.faulty, "suspects": diag.suspects[:5], "sims": diag.sims,
           "cost_usd": round(diag.cost_usd, 5),
           "truncated": bool(diag.extras.get("truncated") or diag.extras.get("spec_failed")),
           "fix": [e.to_dict() for e in diag.fix] if diag.fix else None,
           "notes": diag.notes[:6]}
    if case["label"] != "faulty":
        return rec

    truth = {r.lower() for r in case["fault"]["refs"]}
    ranked = [s.lower() for s in diag.suspects]
    rec["top1"] = bool(ranked) and ranked[0] in truth
    rec["top3"] = any(s in truth for s in ranked[:3])
    rec["fix_pass"], rec["fix_exact"], err = _grade_fix(diag.fix, circuit, spec, original)
    if err:
        rec["fix_error"] = err
    if "first_fix" in diag.extras:
        rec["fix_pass_first"], _, _ = _grade_fix(diag.extras["first_fix"], circuit, spec, original)
    return rec


def _grade_fix(fix, circuit: Circuit, spec, original: Circuit | None) -> tuple[bool, bool, str | None]:
    """(passes the oracle spec, restores the original exactly, error message)."""
    if not fix or len(fix) > MAX_FIX_EDITS:
        return False, False, None
    try:
        fixed = apply_edits(circuit, fix)
    except EditError as e:
        return False, False, str(e)
    report = check_spec(spec, simulate(fixed, spec.analyses), fixed)
    exact = original is not None and _canonical(fixed) == _canonical(original)
    return report.passed, exact, None


def run_benchmark(diagnoser: Diagnoser, split: str = "all", workers: int = 4,
                  limit: int | None = None, ids: list[str] | None = None,
                  checkpoint: Path | None = None, log=print) -> dict:
    cases = [c for c in load_cases() if split == "all" or c["split"] == split]
    if ids:
        cases = [c for c in cases if c["id"] in set(ids)]
    if limit:
        cases = cases[:limit]
    originals = {c["base"]: parse_netlist(c["netlist"]) for c in load_cases()
                 if c["id"].endswith("/clean-0")}

    def run_one(case: dict) -> dict:
        spec = load_spec(ROOT / case["spec"]) if diagnoser.uses_spec else None
        inp = CaseInput(parse_netlist(case["netlist"]), case["description"], spec)
        t0 = time.time()
        try:
            diag = diagnoser.diagnose(inp)
        except Exception as e:  # a crash counts as "no fault found", and is reported
            diag = Diagnosis(False, notes=[f"diagnoser error: {e!r}"])
            traceback.print_exc()
        rec = grade_case(case, diag, originals.get(case["base"]))
        if any(n.startswith("diagnoser error") for n in diag.notes):
            rec["error"] = True
        rec["seconds"] = round(time.time() - t0, 2)
        return rec

    # Checkpointing: every finished case is appended to a JSONL file immediately, and a
    # rerun skips cases already there. A crash, hang or Ctrl-C then costs at most the cases
    # in flight, not the whole run (which matters when each case costs API money).
    done: dict[str, dict] = {}
    if checkpoint and checkpoint.exists():
        for line in checkpoint.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                done[rec["id"]] = rec
        log(f"  resuming: {len(done)} cases already done in {checkpoint.name}")
    todo = [c for c in cases if c["id"] not in done]
    lock = threading.Lock()

    t0 = time.time()
    records = [done[c["id"]] for c in cases if c["id"] in done]
    with ThreadPoolExecutor(workers) as pool:
        futures = [pool.submit(run_one, c) for c in todo]
        for i, fut in enumerate(as_completed(futures), 1):
            rec = fut.result()
            records.append(rec)
            if checkpoint and not rec.get("error"):  # errored cases get retried on resume
                with lock, open(checkpoint, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
            if i % 25 == 0 or i == len(todo):
                log(f"  {len(records)}/{len(cases)} cases  ({time.time() - t0:.0f}s)")

    order = {c["id"]: i for i, c in enumerate(cases)}
    records.sort(key=lambda r: order[r["id"]])
    llm = getattr(diagnoser, "llm", None)
    meta = {"model": llm.model, "effort": getattr(llm, "effort", None),
            "actual_spend": llm.usage.to_dict() if hasattr(llm, "usage") else None} if llm else {}
    return {"diagnoser": diagnoser.name, "split": split, "n_cases": len(records), **meta,
            "summary": summarize(records), "records": records}


def _rate(k: int, n: int) -> dict:
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "rate": k / n if n else 0.0, "ci95": [lo, hi]}


def summarize(records: list[dict]) -> dict:
    faulty = [r for r in records if r["label"] == "faulty"]
    clean = [r for r in records if r["label"] == "clean"]

    def block(fs: list[dict], cs: list[dict] | None = None) -> dict:
        b = {
            "detection": _rate(sum(r["predicted_faulty"] for r in fs), len(fs)),
            "top1": _rate(sum(r["top1"] for r in fs), len(fs)),
            "top3": _rate(sum(r["top3"] for r in fs), len(fs)),
            "fix_pass": _rate(sum(r["fix_pass"] for r in fs), len(fs)),
            "fix_exact": _rate(sum(r["fix_exact"] for r in fs), len(fs)),
        }
        if any("fix_pass_first" in r for r in fs):
            b["fix_pass_first"] = _rate(sum(r.get("fix_pass_first", False) for r in fs), len(fs))
        if cs is not None:
            b["false_alarm"] = _rate(sum(r["predicted_faulty"] for r in cs), len(cs))
        return b

    by_type: dict[str, list[dict]] = defaultdict(list)
    for r in faulty:
        by_type[r["fault_type"]].append(r)
    by_split = {s: block([r for r in faulty if r["split"] == s],
                         [r for r in clean if r["split"] == s])
                for s in sorted({r["split"] for r in records})}
    return {
        "overall": block(faulty, clean),
        "by_split": by_split,
        "by_fault_type": {t: block(rs) for t, rs in sorted(by_type.items())},
        "mean_sims_per_case": sum(r["sims"] for r in records) / max(len(records), 1),
        "mean_cost_per_case": sum(r.get("cost_usd", 0) for r in records) / max(len(records), 1),
        "errors": sum(r.get("error", False) for r in records),
        "no_answer": sum(r.get("truncated", False) for r in records),
    }


def save_results(result: dict, out_dir: Path = BENCH_DIR / "results") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{result['diagnoser']}_{result['split']}.json"
    path.write_text(json.dumps(result, indent=1) + "\n")
    return path


def format_summary(result: dict) -> str:
    s = result["summary"]
    pct = lambda r: f"{100 * r['rate']:5.1f}%  [{100 * r['ci95'][0]:.0f}-{100 * r['ci95'][1]:.0f}]  ({r['k']}/{r['n']})"  # noqa: E731
    o = s["overall"]
    lines = [f"Diagnoser: {result['diagnoser']}   split: {result['split']}   cases: {result['n_cases']}",
             f"  detection rate    {pct(o['detection'])}",
             f"  false alarm rate  {pct(o['false_alarm'])}",
             f"  localization @1   {pct(o['top1'])}",
             f"  localization @3   {pct(o['top3'])}",
             f"  fix pass rate     {pct(o['fix_pass'])}",
             f"  fix exact match   {pct(o['fix_exact'])}",
             *([f"  fix pass, 1st try {pct(o['fix_pass_first'])}"] if "fix_pass_first" in o else []),
             f"  sims per case     {s['mean_sims_per_case']:.1f}",
             f"  LLM $ per case    {s['mean_cost_per_case']:.4f}"
             + (f"   (run total ${result['actual_spend']['cost_usd']:.2f} actually spent)"
                if result.get("actual_spend") else ""),
             *([f"  diagnoser errors  {s['errors']}"] if s.get("errors") else []),
             *([f"  LLM gave no answer {s['no_answer']} (ran out of output budget)"]
               if s.get("no_answer") else []),
             "", f"  {'fault type':16s} {'n':>4s} {'detect':>7s} {'loc@1':>7s} {'loc@3':>7s} {'fix':>7s}"]
    for t, b in s["by_fault_type"].items():
        lines.append(f"  {t:16s} {b['detection']['n']:4d} " + " ".join(
            f"{100 * b[k]['rate']:6.0f}%" for k in ("detection", "top1", "top3", "fix_pass")))
    return "\n".join(lines)


DIAGNOSER_LABELS = {
    "rules": "Rules only (no spec, no LLM)",
    "llm_only": "LLM only (no simulator)",
    "llm_sim": "LLM + simulation + verify-and-retry",
    "llm_spec_search": "LLM-compiled spec + repair search",
    "search": "Spec search with oracle spec (upper bound)",
}
_ORDER = list(DIAGNOSER_LABELS)


def write_report(results_dir: Path = BENCH_DIR / "results", out: Path = BENCH_DIR / "RESULTS.md") -> Path:
    """Collect every saved run into one markdown table."""
    runs = [json.loads(p.read_text()) for p in results_dir.glob("*_all.json")]
    runs.sort(key=lambda r: _ORDER.index(r["diagnoser"]) if r["diagnoser"] in _ORDER else 99)
    pct = lambda r: f"{100 * r['rate']:.1f}% <sub>[{100 * r['ci95'][0]:.0f}–{100 * r['ci95'][1]:.0f}]</sub>"  # noqa: E731
    manifest = json.loads((BENCH_DIR / "manifest.json").read_text())
    lines = [
        "# Benchmark results",
        "",
        f"{manifest['n_cases']} cases: {manifest['by_label']['faulty']} faulty, "
        f"{manifest['by_label']['clean']} clean, from {len(set(c['base'] for c in load_cases()))} "
        "base circuits. Brackets are 95 % Wilson intervals.",
        "Generated by `python -m workbench bench report`; do not edit by hand.",
        "",
        "| Method | Detection ↑ | False alarm ↓ | Loc@1 ↑ | Loc@3 ↑ | Fix passes sim ↑ | Fix = original ↑ | Sims/case | LLM $/case |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        o, s = r["summary"]["overall"], r["summary"]
        lines.append(f"| {DIAGNOSER_LABELS.get(r['diagnoser'], r['diagnoser'])} | {pct(o['detection'])} | "
                     f"{pct(o['false_alarm'])} | {pct(o['top1'])} | {pct(o['top3'])} | "
                     f"{pct(o['fix_pass'])} | {pct(o['fix_exact'])} | {s['mean_sims_per_case']:.0f} | "
                     f"{'$%.3f' % s.get('mean_cost_per_case', 0) if r.get('model') else '–'} |")
        if "fix_pass_first" in o:
            lines.append(f"| ↳ same, first fix only (no retry) | | | | | {pct(o['fix_pass_first'])} | | | |")
    types = sorted({t for r in runs for t in r["summary"]["by_fault_type"]})
    lines += ["", "## Detection / fix pass rate by fault type", "",
              "| Fault type | n | " + " | ".join(r["diagnoser"] for r in runs) + " |",
              "|---|---|" + "---|" * len(runs)]
    for t in types:
        cells = []
        n = 0
        for r in runs:
            b = r["summary"]["by_fault_type"].get(t)
            if b:
                n = b["detection"]["n"]
                cells.append(f"{100 * b['detection']['rate']:.0f}% / {100 * b['fix_pass']['rate']:.0f}%")
            else:
                cells.append("–")
        lines.append(f"| {t} | {n} | " + " | ".join(cells) + " |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
