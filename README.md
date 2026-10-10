# Circuit Workbench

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
| 2 | Fault injector + benchmark set + rules-only baseline | next |
| 3 | LLM spec compiler, diagnosis, verify-and-retry fix loop, ablations | |
| 4 | 3D frontend (React Three Fiber): node height = voltage, current particles, fault glow | |
| 5 | Results table, demo GIF, deploy | |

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
examples/         circuit.cir + spec.json pairs
tests/
```

## Spec assertion types

| type | measures | key fields |
|---|---|---|
| `dc_voltage` | operating-point voltage | `node`, optional `ref_node` |
| `dc_current` | DC current through an element (magnitude unless `signed`) | `element` |
| `ac_gain_db` | gain at a frequency | `node`, `input`, `freq` |
| `cutoff_freq` | −3 dB point relative to passband peak | `node`, `input`, `response` (`lowpass`/`highpass`) |
| `tran_max` / `tran_min` / `tran_pkpk` / `tran_mean` / `tran_final` | waveform statistics | `node` |
| `tran_frequency` | oscillation frequency | `node` |

Every assertion takes either `expected` with `tol` (absolute) or `tol_pct`, or `min`/`max`.
Values accept SPICE notation (`"10k"`, `"100n"`).
