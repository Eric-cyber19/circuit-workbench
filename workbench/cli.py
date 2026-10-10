"""Command-line entry point.

  python -m workbench check examples/voltage_divider            # a folder with circuit.cir + spec.json
  python -m workbench check my.cir --spec my.spec.json --json
  python -m workbench deck my.cir --spec my.spec.json          # print the generated ngspice deck
  python -m workbench bench build                              # regenerate benchmark/cases.jsonl
  python -m workbench bench run rules                          # evaluate a diagnoser
  python -m workbench bench run llm_sim --ids voltage_divider/wrong_value-1
  python -m workbench bench report                             # write benchmark/RESULTS.md
  python -m workbench debug my.cir "should output 3.3 V from a 9 V battery"   # AI debugging
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .checks import static_checks
from .diagnose import DIAGNOSER_NAMES
from .netlist import load_netlist
from .simulator import build_deck, simulate
from .spec import check_spec, load_spec


def _resolve(target: str, spec_arg: str | None) -> tuple[Path, Path]:
    p = Path(target)
    if p.is_dir():
        return p / "circuit.cir", Path(spec_arg) if spec_arg else p / "spec.json"
    if not spec_arg:
        sys.exit("--spec is required when the target is a netlist file")
    return p, Path(spec_arg)


def cmd_check(args) -> int:
    cir_path, spec_path = _resolve(args.target, args.spec)
    circuit = load_netlist(cir_path)
    spec = load_spec(spec_path)
    findings = static_checks(circuit)
    sim = simulate(circuit, spec.analyses)
    report = check_spec(spec, sim, circuit)

    if args.json:
        print(json.dumps({"circuit": circuit.to_dict(),
                          "static_findings": [f.to_dict() for f in findings],
                          "report": report.to_dict()}, indent=2))
        return 0 if report.passed else 1

    print(f"Circuit: {circuit.title}  ({len(circuit.components)} components)")
    if spec.description:
        print(f"Intent:  {spec.description}")
    print()
    if findings:
        print("Static checks:")
        for f in findings:
            print(f"  [{f.severity.upper()}] {f.message}")
        print()
    if not sim.ok:
        print("Simulation FAILED:")
        for e in sim.errors:
            print(f"  {e}")
        print()
    print("Spec:")
    for r in report.results:
        print(f"  {'PASS' if r.passed else 'FAIL'}  {r.message}")
    print()
    print("RESULT:", "circuit meets spec" if report.passed else
          f"{len(report.failures)} discrepanc{'y' if len(report.failures) == 1 else 'ies'} found")
    return 0 if report.passed else 1


def cmd_deck(args) -> int:
    cir_path, spec_path = _resolve(args.target, args.spec)
    print(build_deck(load_netlist(cir_path), load_spec(spec_path).analyses))
    return 0


def cmd_bench_build(args) -> int:
    from .bench.build import build
    manifest = build()
    print(json.dumps(manifest, indent=2))
    return 0


def cmd_bench_run(args) -> int:
    from .bench.evaluate import format_summary, run_benchmark, save_results
    from .diagnose import build_diagnoser
    from .bench.build import BENCH_DIR
    diagnoser = build_diagnoser(args.diagnoser, args.model, args.effort)
    full_run = not (args.limit or args.ids)
    checkpoint = None
    if full_run:
        checkpoint = BENCH_DIR / "results" / f"{diagnoser.name}_{args.split}.partial.jsonl"
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
    result = run_benchmark(diagnoser, split=args.split, workers=args.workers, limit=args.limit,
                           ids=args.ids.split(",") if args.ids else None, checkpoint=checkpoint)
    path = save_results(result) if full_run else None
    if checkpoint and checkpoint.exists() and not result["summary"].get("errors"):
        checkpoint.unlink()  # complete run saved; the partial file has served its purpose
    print()
    print(format_summary(result))
    if path:
        print(f"\nsaved {path}")
    return 0


def cmd_debug(args) -> int:
    """The student-facing flow: netlist + plain-English intent in, diagnosis + verified fix out."""
    from .diagnose import CaseInput, build_diagnoser
    from .edits import apply_edits
    from .spec import Spec
    from .spec_compiler import SpecCache

    circuit = load_netlist(args.netlist)
    diagnoser = build_diagnoser("llm_sim", args.model, args.effort)
    d = diagnoser.diagnose(CaseInput(circuit, args.description))
    entry_spec, _ = diagnoser.cache.get_or_compile(diagnoser.llm, circuit, args.description)
    spec = Spec.from_dict(entry_spec)

    print(f"Circuit: {circuit.title}")
    print(f"Intent:  {args.description}\n")
    print("What I'll check (compiled from your description):")
    if entry_spec.get("description"):
        print(f"  {entry_spec['description']}")
    for a in spec.assertions:
        print(f"  - {a.raw.get('description') or a.id}: {a.bound.describe()}")
    print()
    print("Verdict:", "FAULT FOUND" if d.faulty else "circuit does what you described")
    for n in d.notes:
        print(f"  {n}")
    if d.suspects:
        print("Most likely culprits:", ", ".join(d.suspects[:3]))
    if d.fix:
        verified = d.extras.get("verified")
        print(f"\nProposed fix ({'verified in simulation' if verified else 'NOT verified'}):")
        for e in d.fix:
            print(f"  - {e.describe()}")
        print("\nCorrected netlist:")
        print(apply_edits(circuit, d.fix).to_spice())
    print(f"(LLM cost: ${d.cost_usd:.4f}, {d.sims} simulations)")
    return 0


def cmd_serve(args) -> int:
    import uvicorn
    uvicorn.run("workbench.server:app", host=args.host, port=args.port)
    return 0


def cmd_bench_report(args) -> int:
    from .bench.evaluate import write_report
    print(write_report().read_text(encoding="utf-8"))
    return 0


def main(argv: list[str] | None = None) -> int:
    # Windows consoles default to cp1252, which can't print arrows, ±, Ω, etc.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="workbench", description="AI circuit debugging workbench")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="simulate a circuit and check it against its spec")
    p.add_argument("target", help="example folder, or a .cir file")
    p.add_argument("--spec", help="spec JSON (defaults to spec.json in the folder)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("deck", help="print the ngspice deck that would be simulated")
    p.add_argument("target")
    p.add_argument("--spec")
    p.set_defaults(func=cmd_deck)

    p = sub.add_parser("bench", help="benchmark of circuits with injected faults")
    bsub = p.add_subparsers(dest="bench_command", required=True)
    b = bsub.add_parser("build", help="regenerate benchmark/cases.jsonl")
    b.set_defaults(func=cmd_bench_build)
    b = bsub.add_parser("run", help="evaluate a diagnoser")
    b.add_argument("diagnoser", choices=DIAGNOSER_NAMES)
    b.add_argument("--split", default="all", choices=["all", "dev", "test"])
    b.add_argument("--workers", type=int, default=4)
    b.add_argument("--limit", type=int, help="only the first N cases (quick check, not saved)")
    b.add_argument("--ids", help="comma-separated case ids (quick check, not saved)")
    b.add_argument("--model", help="Claude model for LLM diagnosers (default claude-opus-5)")
    b.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    b.set_defaults(func=cmd_bench_run)
    b = bsub.add_parser("report", help="write benchmark/RESULTS.md from saved runs")
    b.set_defaults(func=cmd_bench_report)

    p = sub.add_parser("reader-test", help="measure the screenshot reader on a folder of images")
    p.add_argument("folder")
    p.add_argument("--dry-run", action="store_true", help="only report how many images would be read")
    p.set_defaults(func=lambda a: (__import__("workbench.reader_test", fromlist=["run"])
                                   .run(Path(a.folder), a.dry_run), 0)[1])

    p = sub.add_parser("serve", help="run the 3D web app (API + built frontend)")
    p.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))  # hosts set PORT
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("debug", help="AI debugging: describe what the circuit should do")
    p.add_argument("netlist", help="SPICE netlist file")
    p.add_argument("description", help="what the circuit is supposed to do, in plain English")
    p.add_argument("--model")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    p.set_defaults(func=cmd_debug)

    args = parser.parse_args(argv)
    return args.func(args)
