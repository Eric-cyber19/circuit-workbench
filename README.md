# Circuit Workbench

**Live demo: https://circuit-workbench-ju5j.onrender.com** (free hosting: the first visit after a quiet spell takes about a minute to wake up)

![Demo: a circuit rebuilt in 3D with node height = voltage, hover details, and an AI fix verified in simulation](docs/demo.gif)

An AI circuit-debugging workbench. A student uploads a small circuit and describes what it
should do. The workbench simulates it, highlights where behavior differs from intent,
proposes a correction, and **verifies the correction by re-simulating it** before showing it.

A benchmark of circuits with injected faults measures how well this works: fault detection
rate, false-alarm rate, fault localization, and how often proposed fixes pass simulation.

## Design principle

Discrepancies come from simulation, not from LLM opinion. The plain-English intent is
compiled into a machine-checkable **spec** (assertions such as "V(out) = 3.3 V ± 5 %" or
"−3 dB cutoff = 1.6 kHz ± 10 %"). A circuit is faulty only if ngspice output violates an
assertion or a static topology check fires. A fix counts only if the edited circuit passes
the same spec.

```
netlist + intent ─► spec ─► ngspice ─► assertion results ─► diagnosis ─► fix (structured edits)
                                ▲                                              │
                                └──────────── re-simulate & verify ◄───────────┘
```

## Status

| Stage | What | Status |
|---|---|---|
| 1 | Netlist parser, ngspice runner, spec checker, static checks, edit ops, CLI | ✅ done |
| 2 | Fault injector + benchmark set + rules-only baseline + oracle search reference | ✅ done |
| 3 | LLM spec compiler, diagnosis, verify-and-retry fix loop, ablations | ✅ done |
| 4 | 3D web app: voltage landscape, hover details, screenshot reader, chat, debug UI, spend limits | ✅ done |
| 5 | Results table, demo GIF, deploy | |

## Web app

A 3D workbench in the browser (React + React Three Fiber, FastAPI backend):

* **Explain a circuit from a screenshot.** Drop or paste a picture of a textbook or homework
  circuit. Claude vision transcribes it into structured JSON (parts, values, node
  connections, source polarities, the problem's own labels and arrow directions, and where
  each part sits in the drawing). The workbench turns that into a netlist, solves it with
  ngspice and rebuilds it in 3D in the same layout as the original figure. If the image
  shows answers, they are checked against the simulation automatically, so a misread part
  shows up as a mismatch. You can edit the netlist and re-simulate for free.
* **Voltage landscape.** Every node is raised to a height proportional to its voltage, so
  the wires of a node form a flat plateau and each part is a ramp or a lift between
  plateaus. Animated dots show current, and hovering a part shows its current, direction,
  voltage and power.
* **Ask questions.** A chat assistant sees the simulated results and can re-simulate
  what-if changes itself. Tutor mode (the default) explains the method before giving numbers.
* **Debug against intent.** The `llm_sim` pipeline in the browser: the culprit glows red,
  and a slider morphs the landscape from the broken circuit to the verified fix.

Four original practice problems (node voltage, mesh, superposition, ideal op-amp) ship as
free built-in examples, each checked against a hand solution.

**Screenshot reader accuracy.** On 7 real homework problems from an introductory circuits
course (node voltage, mesh, superposition; 5 to 7 parts each, including a mesh problem
asking for six branch currents), the reader transcribed **7/7 circuits correctly** and
**20/20 labeled answers** (I1, Ix, io, ...) came out with the right value and direction.
"Correct" is checked against hand-written ground-truth netlists by comparing every part's
current and voltage, which is independent of how nodes are named; a single flipped source
fails it. When a problem labels a current in a plain wire, the reader inserts a 0 V source
as an ammeter, the standard SPICE technique. Run your own test with
`python -m workbench reader-test <folder>` (images stay out of git). Seven problems from
one course is a small sample: unusual drawings, hand sketches and dependent sources are
still untested.

### Running a public demo

The AI endpoints spend real money, so the server enforces two limits, both persisted in
`.state/spend.json`:

| Setting (environment variable) | Default |
|---|---|
| `WORKBENCH_DAILY_BUDGET_USD`: total AI spend per day; when reached, AI features pause until tomorrow while the viewer, examples and simulation keep working | 3 |
| `WORKBENCH_QUOTA_EXTRACT` / `_CHAT` / `_DEBUG`: per-visitor daily quotas (IPs are hashed) | 5 / 25 / 3 |
| `WORKBENCH_TRUST_PROXY=1`: behind a proxy, take the client IP from `CF-Connecting-IP` (Cloudflare, Render), else the last `X-Forwarded-For` entry | off |

Also set a spend limit in the Anthropic Console as a hard ceiling outside the app.

Netlists from visitors and AI-proposed edits are checked against an allowlist before they
reach ngspice (`workbench/safety.py`): no file access, no `.control` commands. ngspice also
runs without the server's API keys in its environment.
Measured costs: a screenshot read is about $0.08, a chat answer $0.01–0.03, and a debug
run about $0.05–0.08.

```bash
cd web && npm install && npm run build && cd ..
python -m workbench serve            # http://127.0.0.1:8000
```

For frontend development, run `npm run dev` in `web/` (port 5173, proxies `/api` to 8000).

## Benchmark

15 base circuits (dividers, RC/RLC filters, op-amp amplifiers, a summer, an oscillator,
rectifiers, a Zener regulator, BJT switch and amplifier, a Wheatstone bridge), each with a
plain-English description and a hidden **oracle spec** used only for grading.

From these, `bench build` generates ~315 cases:

* **Faulty cases.** Seven student-style fault types are injected: wrong value (×10),
  unit-prefix error (×1000), reversed part (diode, transistor, battery), swapped op-amp
  inputs, open pin, short across a part, and a pin in the wrong breadboard row. A mutation
  is kept only if it actually violates the oracle spec; harmless mutations are discarded
  and counted. Injected parts and nodes get neutral names, so the netlist leaves no clues.
* **Clean cases.** The original design plus copies with values drifted within ±5 %
  tolerance and parts reordered. These measure false alarms.
* **Splits.** The 5 original examples form `dev` (fine to look at while tuning prompts);
  the other 10 circuits are held out as `test`.

A diagnoser sees only the netlist and the description. It returns a verdict, ranked
suspect components, and optionally a fix as structured edits. The grader then measures:

| Metric | Meaning |
|---|---|
| Detection | faulty cases flagged |
| False alarm | clean cases flagged |
| Loc@1 / Loc@3 | the truly faulty part ranked first / in the top 3 |
| Fix passes sim | the edited circuit passes the hidden oracle spec in ngspice (≤ 3 edits) |
| Fix = original | the edit restores the original design exactly (stricter) |

Results, with 95 % confidence intervals, are in [benchmark/RESULTS.md](benchmark/RESULTS.md).

### Findings (Claude Opus 5, 315 cases)

| Method | Detection | False alarm | Fix passes sim | LLM $/case |
|---|---|---|---|---|
| Rules only (no AI) | 46.3 % | 6.8 % | 1.2 % | – |
| LLM only (no simulator) | 99.2 % | 0.0 % | 99.2 % | $0.013 |
| LLM + simulation + verify-and-retry | 99.2 % | 2.7 % | 97.1 % | $0.076 |
| LLM-compiled spec + repair search | 99.2 % | 4.1 % | 93.0 % | $0.029 |

1. **A frontier LLM nearly saturates single-fault textbook circuits by reading alone.**
   Every fault type except one is solved at ~100 % without a simulator. This benchmark is
   too easy to show that simulation helps on average; harder cases (several faults at once,
   subtle 2x errors, larger circuits) are the next step.
2. **Simulation catches what reading misses.** The one fault type the LLM got wrong on its
   own was swapped op-amp inputs (2 of 4 missed: it declared the wiring correct). With the
   simulator in the loop, all 4 were caught, because a latched rail is unmistakable in
   the measurements. Small sample, but it is the failure mode the design targets.
3. **The LLM-written spec is the weak link, and it fails on dynamic circuits.** Almost every
   `llm_sim` failure is the relaxation oscillator: both false alarms, 5 of 7 failed fixes,
   and all 10 runaway responses. A DC operating point is meaningless for an oscillator,
   but the pipeline still showed one to the model, and the compiled spec sometimes rejected
   correct fixes. That is why the first-attempt fix (99.2 %) beat the final one (97.1 %):
   verify-and-retry against a wrong spec throws away good answers. Outside the oscillator,
   `llm_sim` failed 2 of 219 faulty cases.
4. **Intent beats brute force at localization.** Repair search with even the *oracle* spec
   names the faulty part first only 85 % of the time (R1 too small and R2 too big look the
   same to a spec). The LLM, reading the circuit, reaches 96–98 %.

Diagnosers:

* **`llm_sim`** (the workbench itself): Claude compiles the description into a spec, ngspice
  checks it, Claude diagnoses from the *measured* discrepancies and proposes a fix as
  structured edits, the fix is re-simulated, and failures are fed back for up to three
  attempts. The first attempt's fix is graded too, which gives the "no verify-and-retry"
  ablation from the same run.
* **`llm_spec_search`**: Claude only writes the spec; repair search does the rest.
* **`llm_only`**: Claude reads the netlist and description with no simulator at all. This
  isolates what simulation adds.
* **`rules`**: the no-AI baseline. Static topology checks plus physics sanity checks on
  the simulated operating point (dark LED, part dissipating watts, op-amp pinned to a
  rail, transistor in cutoff). It catches every open connection but almost no wrong
  values, because a 10 kΩ resistor isn't "wrong" without knowing the intent. All of its
  false alarms are the relaxation oscillator, whose op-amp sits at a rail *by design*.
* **`search`**: given a spec, tries every plausible single edit, re-simulates each one,
  ranks components by how close their best edit comes to passing, and returns the
  cheapest verified fix. Run with the oracle spec, it is an upper-bound reference. In
  stage 3 it runs on a spec the LLM writes from the description instead.

  Its 100 % detection and fix rates are true by construction: it grades with the same
  oracle that defines "faulty", and its edit vocabulary covers the fault model. The
  informative numbers are the ones below 100 %. Loc@1 of 85 % and exact-fix of 84 % show
  that some faults are genuinely **ambiguous**: halving R1 and doubling R2 give the same
  divider ratio, so even perfect knowledge of the intent can't say which resistor the
  student misread. That sets the realistic ceiling for any method on localization.

### A simulation subtlety worth knowing

An op-amp with swapped inputs has positive feedback. Its DC equations still have a
solution at the "correct" output voltage, and Newton iteration finds it, so a naive
simulator reports the faulty circuit as working. A real circuit can't sit at that unstable
point; it latches to a rail. The simulator therefore kicks each op-amp output with a 1 pC
pulse, watches for 2 ms, and if the circuit runs away it re-solves from the latched state.
Without this check, half of the swapped-input faults were invisible.

## Setup

Requires Python 3.11+ and [ngspice](https://ngspice.sourceforge.io/). On Windows, extract
the official `ngspice-XX_64.7z` so that `C:\Spice64\bin\ngspice_con.exe` exists, or set the
`NGSPICE` environment variable to the binary.

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"
.venv/Scripts/python -m pytest
```

## Usage

```bash
python -m workbench check examples/voltage_divider
python -m workbench check my_circuit.cir --spec my_spec.json --json
python -m workbench deck examples/inverting_amp      # show the generated ngspice deck

python -m workbench bench build                      # regenerate the benchmark (~30 s)
python -m workbench bench run rules                  # evaluate a diagnoser
python -m workbench bench run search --workers 3
python -m workbench bench report                     # rebuild benchmark/RESULTS.md
```

## Layout

```
workbench/
  netlist.py      SPICE netlist -> editable Circuit model (round-trips)
  simulator.py    ngspice batch runner; op / ac / tran results as numpy arrays
  spec.py         intent assertions + measurements (cutoff, gain, pk-pk, frequency, ...)
  checks.py       static topology checks (floating nodes, missing ground, shorts, ...)
  edits.py        structured edits shared by fault injection and proposed fixes
  models/         standard parts library (diodes, LEDs, BJTs, op-amp macromodel)
  diagnose/       diagnosers: rules baseline, spec-guided search (LLM agents in stage 3)
  bench/          fault injection, dataset builder, evaluator
  vision.py       screenshot -> structured circuit -> netlist (Claude vision)
  chat.py         Q&A assistant with a re-simulate tool
  scene.py, layout.py   3D scene data: positions, voltages, currents, labels
  server.py, ratelimit.py   FastAPI app and spending limits
web/              React + React Three Fiber frontend
examples/         15 base circuits: circuit.cir + spec.json (the hidden oracle)
  explain/        textbook problems for the screenshot explainer
benchmark/        cases.jsonl, manifest.json, results/, RESULTS.md
tests/
```

## Spec assertion types

| type | measures | key fields |
|---|---|---|
| `dc_voltage` | operating-point voltage | `node`, optional `ref_node` |
| `dc_current` | DC current through an element (magnitude unless `signed`) | `element` |
| `ac_gain_db` | gain at a frequency | `node`, `input`, `freq` |
| `cutoff_freq` | −3 dB point relative to passband peak | `node`, `input`, `response` (`lowpass`/`highpass`) |
| `peak_freq` | frequency of maximum gain (resonance) | `node`, `input` |
| `tran_max` / `tran_min` / `tran_pkpk` / `tran_mean` / `tran_final` | waveform statistics | `node` |
| `tran_frequency` | oscillation frequency | `node` |

Every assertion takes either `expected` with `tol` (absolute) or `tol_pct`, or `min`/`max`.
Values accept SPICE notation (`"10k"`, `"100n"`).
