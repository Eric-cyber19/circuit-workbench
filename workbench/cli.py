"""Command-line entry point.

  python -m workbench check examples/voltage_divider            # a folder with circuit.cir + spec.json
  python -m workbench check my.cir --spec my.spec.json --json
  python -m workbench deck my.cir --spec my.spec.json          # print the generated ngspice deck
  python -m workbench bench build                              # regenerate benchmark/cases.jsonl
  python -m workbench bench run rules                          # evaluate a diagnoser
  python -m workbench bench report                             # write benchmark/RESULTS.md
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .checks import static_checks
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
    from .diagnose import DIAGNOSERS
    diagnoser = DIAGNOSERS[args.diagnoser]()
    result = run_benchmark(diagnoser, split=args.split, workers=args.workers, limit=args.limit)
    path = save_results(result) if not args.limit else None
    print()
    print(format_summary(result))
    if path:
        print(f"\nsaved {path}")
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
    b.add_argument("diagnoser", choices=["rules", "search"])
    b.add_argument("--split", default="all", choices=["all", "dev", "test"])
    b.add_argument("--workers", type=int, default=4)
    b.add_argument("--limit", type=int, help="only the first N cases (quick check, not saved)")
    b.set_defaults(func=cmd_bench_run)
    b = bsub.add_parser("report", help="write benchmark/RESULTS.md from saved runs")
    b.set_defaults(func=cmd_bench_report)

    args = parser.parse_args(argv)
    return args.func(args)
