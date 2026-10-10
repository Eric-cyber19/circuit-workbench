"""Generate the benchmark: clean variants plus observable injected faults for every base circuit.

Each case gives a diagnoser only what a student would provide (netlist + description). The
base circuit's spec.json is the hidden oracle used for grading. A fault is kept only if it
actually violates the oracle spec; mutations that don't change behavior aren't faults.

Output: benchmark/cases.jsonl (one case per line) and benchmark/manifest.json.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..edits import EditError, apply_edits
from ..netlist import Circuit, load_netlist
from ..simulator import simulate
from ..spec import Spec, check_spec, load_spec
from ..units import format_value
from .faults import FAULT_GENERATORS, Fault

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
BENCH_DIR = ROOT / "benchmark"

# The original five examples are the dev split (fine to look at while tuning prompts);
# the remaining circuits are held out as the test split.
DEV_BASES = {"voltage_divider", "rc_lowpass", "led_driver", "inverting_amp", "half_wave_rectifier"}

SEED = 7
CLEAN_VARIANTS = 4        # tolerance-perturbed copies per base, in addition to the original
FAULTS_PER_TYPE = 3       # observable faults kept per (base, fault type)
MAX_TRIES_PER_TYPE = 40   # candidates simulated per (base, fault type) before giving up


def passes(circuit: Circuit, spec: Spec) -> bool:
    return check_spec(spec, simulate(circuit, spec.analyses), circuit).passed


def clean_variants(base: Circuit, spec: Spec, rng: random.Random) -> list[Circuit]:
    """Same design built from real parts: values drift within ±5 % tolerance, parts listed
    in a different order. These must NOT be flagged; they measure false alarms."""
    out = []
    for _ in range(CLEAN_VARIANTS * 3):
        if len(out) == CLEAN_VARIANTS:
            break
        v = base.copy()
        for comp in v.components:
            x = comp.numeric_value
            if x is not None:
                comp.value = format_value(x * rng.uniform(0.95, 1.05), digits=3)
        rng.shuffle(v.components)
        if passes(v, spec):
            out.append(v)
    return out


def observable_faults(base: Circuit, spec: Spec, rng: random.Random,
                      pool: ThreadPoolExecutor) -> tuple[list[tuple[Fault, Circuit]], Counter]:
    kept: list[tuple[Fault, Circuit]] = []
    benign: Counter = Counter()
    for ftype, gen in FAULT_GENERATORS.items():
        cands = list(gen(base))
        rng.shuffle(cands)
        cands = cands[:MAX_TRIES_PER_TYPE]

        def trial(f: Fault):
            try:
                broken = apply_edits(base, f.edits)
            except EditError:
                return f, None, False
            return f, broken, not passes(broken, spec)

        n = 0
        for f, broken, observable in pool.map(trial, cands):
            if broken is None:
                continue
            if not observable:
                benign[ftype] += 1
            elif n < FAULTS_PER_TYPE:
                kept.append((f, broken))
                n += 1
    return kept, benign


def build(out_dir: Path = BENCH_DIR, log=print) -> dict:
    rng = random.Random(SEED)
    out_dir.mkdir(parents=True, exist_ok=True)
    cases = []
    benign_total: Counter = Counter()

    with ThreadPoolExecutor(16) as pool:
        for base_dir in sorted(p for p in EXAMPLES.iterdir() if (p / "spec.json").exists()):
            name = base_dir.name
            base = load_netlist(base_dir / "circuit.cir")
            spec = load_spec(base_dir / "spec.json")
            split = "dev" if name in DEV_BASES else "test"
            if not passes(base, spec):
                raise RuntimeError(f"base circuit {name} fails its own spec")

            common = {"base": name, "split": split, "description": spec.description,
                      "spec": f"examples/{name}/spec.json"}
            cleans = [base] + clean_variants(base, spec, rng)
            for i, v in enumerate(cleans):
                cases.append({"id": f"{name}/clean-{i}", "label": "clean", "fault": None,
                              "netlist": v.to_spice(), **common})

            faults, benign = observable_faults(base, spec, rng, pool)
            benign_total += benign
            per_type: Counter = Counter()
            for f, broken in faults:
                per_type[f.type] += 1
                cases.append({"id": f"{name}/{f.type}-{per_type[f.type]}", "label": "faulty",
                              "fault": f.to_dict(), "netlist": broken.to_spice(), **common})
            log(f"{name:24s} {split:4s}  clean={len(cleans)}  "
                f"faults={len(faults)}  " + " ".join(f"{k}={v}" for k, v in sorted(per_type.items())))

    with open(out_dir / "cases.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for c in cases:
            f.write(json.dumps(c) + "\n")

    labels = Counter(c["label"] for c in cases)
    manifest = {
        "seed": SEED,
        "n_cases": len(cases),
        "by_label": dict(labels),
        "by_split": dict(Counter(c["split"] for c in cases)),
        "by_fault_type": dict(Counter(c["fault"]["type"] for c in cases if c["fault"])),
        "benign_mutations_discarded": dict(benign_total),
        "dev_bases": sorted(DEV_BASES),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def load_cases(path: Path = BENCH_DIR / "cases.jsonl") -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
