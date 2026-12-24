"""Run ngspice in batch mode and load the results into numpy arrays.

We generate a `.control` block per run and have ngspice write each analysis to a
whitespace-separated file with `wrdata`, which is far easier to parse reliably than its
console output.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .netlist import Circuit
from .safety import validate_circuit
from .units import parse_value

STANDARD_LIB = Path(__file__).parent / "models" / "standard.lib"

_CANDIDATE_PATHS = [
    r"C:\Spice64\bin\ngspice_con.exe",
    r"C:\Program Files\Spice64\bin\ngspice_con.exe",
    "/usr/bin/ngspice",
    "/usr/local/bin/ngspice",
    "/opt/homebrew/bin/ngspice",
]


class SimulatorNotFound(RuntimeError):
    pass


def find_ngspice() -> str:
    """Locate the console ngspice binary. Override with the NGSPICE environment variable."""
    env = os.environ.get("NGSPICE")
    if env and Path(env).exists():
        return env
    for name in ("ngspice_con", "ngspice"):
        found = shutil.which(name)
        if found:
            return found
    for path in _CANDIDATE_PATHS:
        if Path(path).exists():
            return path
    raise SimulatorNotFound(
        "ngspice not found. Install it (C:\\Spice64 on Windows) or set NGSPICE to the binary path."
    )


def ngspice_available() -> bool:
    try:
        find_ngspice()
        return True
    except SimulatorNotFound:
        return False


@dataclass
class AcSweep:
    start: float = 1.0
    stop: float = 1e6
    points_per_decade: int = 50


@dataclass
class TranSweep:
    step: float
    stop: float
    start: float = 0.0  # data before this time is discarded (lets oscillators settle)


@dataclass
class Analyses:
    op: bool = True
    ac: AcSweep | None = None
    tran: TranSweep | None = None

    @classmethod
    def from_dict(cls, d: dict | None) -> "Analyses":
        d = d or {}
        num = lambda v: parse_value(v) if isinstance(v, str) else float(v)  # noqa: E731
        ac = d.get("ac")
        tran = d.get("tran")
        return cls(
            op=d.get("op", True),
            ac=AcSweep(num(ac.get("start", 1)), num(ac.get("stop", 1e6)),
                       int(ac.get("points_per_decade", 50))) if ac else None,
            tran=TranSweep(num(tran["step"]), num(tran["stop"]), num(tran.get("start", 0)))
            if tran else None,
        )


@dataclass
class Sweep:
    """One swept analysis: x is frequency (AC) or time (transient)."""
    x: np.ndarray
    signals: dict[str, np.ndarray]  # "v(out)" -> values (complex for AC)

    def node(self, name: str) -> np.ndarray:
        if name == "0":
            return np.zeros_like(self.x, dtype=complex if self._complex else float)
        return self.signals[f"v({name.lower()})"]

    @property
    def _complex(self) -> bool:
        return any(np.iscomplexobj(v) for v in self.signals.values())


@dataclass
class SimResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    op: dict[str, float] = field(default_factory=dict)  # "v(out)" / "i(v1)" / "@r1[i]" -> value
    ac: Sweep | None = None
    tran: Sweep | None = None
    log: str = ""
    notes: list[str] = field(default_factory=list)

    def voltage(self, node: str) -> float:
        node = node.lower()
        if node in ("0", "gnd"):
            return 0.0
        return self.op[f"v({node})"]

    def current(self, ref: str) -> float | None:
        """DC current through a two-terminal element, flowing from its first node to its second.

        For voltage sources this is the current flowing *into* the + terminal, which is
        negative when the source is delivering power (SPICE convention).
        """
        ref = ref.lower()
        for key in (f"@{ref}[i]", f"@{ref}[id]", f"i({ref})"):
            if key in self.op:
                return self.op[key]
        return None


def _probe_vectors(circuit: Circuit) -> list[str]:
    vecs = [f"v({n})" for n in circuit.nodes()]
    for c in circuit.components:
        ref = c.ref.lower()
        if c.kind in {"V", "L"}:
            vecs.append(f"i({ref})")
        elif c.kind in {"R", "C"}:
            vecs.append(f"@{ref}[i]")
        elif c.kind == "D":
            vecs.append(f"@{ref}[id]")
        elif c.kind == "Q":
            vecs += [f"@{ref}[ic]", f"@{ref}[ib]"]
    return vecs


STABILITY_WINDOW = "tran 1u 2m"
KICK = "PULSE(0 1u 10u 1n 1n 1u 1)"  # 1 uA for 1 us: ~1 pC, invisible to a stable circuit


def _opamp_outputs(circuit: Circuit) -> list[str]:
    return [c.nodes[2] for c in circuit.components
            if c.kind == "X" and c.value.upper() == "OPAMP" and len(c.nodes) == 5]


def build_deck(circuit: Circuit, analyses: Analyses, stability_probe: bool = False,
               nodeset: dict[str, float] | None = None) -> str:
    """The full ngspice input: user circuit, standard library, and our control block.

    stability_probe: also kick every op-amp output and watch it for 2 ms (written to
    stab.txt), so the caller can tell a stable operating point from an unstable one.
    nodeset: initial guesses for the DC solution (used to land on the latched state).
    """
    validate_circuit(circuit)  # last line of defense: every simulation goes through here
    probes = _probe_vectors(circuit)
    node_vecs = [f"v({n})" for n in circuit.nodes()]
    device_vecs = [p for p in probes if p.startswith("@")]
    lib = STANDARD_LIB.as_posix()

    extra = []
    if stability_probe:
        extra += [f"Iwbkick{i} 0 {node} {KICK}" for i, node in enumerate(_opamp_outputs(circuit))]
    if nodeset:
        extra.append(".nodeset " + " ".join(f"v({n})={v:.6g}" for n, v in nodeset.items()))

    control = ["set wr_singlescale", "set wr_vecnames", "set noaskquit"]
    if device_vecs:
        control.append("save all " + " ".join(device_vecs))
    if stability_probe:
        control += [STABILITY_WINDOW, "wrdata stab.txt " + " ".join(node_vecs)]
    if analyses.op:
        control += ["op", "wrdata op.txt " + " ".join(probes)]
    if analyses.ac:
        a = analyses.ac
        control += [f"ac dec {a.points_per_decade} {a.start:g} {a.stop:g}",
                    "wrdata ac.txt " + " ".join(node_vecs)]
    if analyses.tran:
        t = analyses.tran
        control += [f"tran {t.step:g} {t.stop:g} {t.start:g}",
                    "wrdata tran.txt " + " ".join(node_vecs)]
    control.append("quit")

    body = circuit.to_spice(include_end=False)
    lines = [body.rstrip("\n"), *extra, f'.include "{lib}"', ".control", *control, ".endc", ".end"]
    return "\n".join(lines) + "\n"


def _read_wrdata(path: Path, complex_ok: bool) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Parse a wrdata file written with wr_singlescale + wr_vecnames.

    The first column is the scale. A complex vector appears as two consecutive columns
    with the same header name (real, imaginary).
    """
    with open(path) as f:
        header = f.readline().split()
    data = np.loadtxt(path, skiprows=1, ndmin=2)
    x = data[:, 0]
    signals: dict[str, np.ndarray] = {}
    i = 1
    while i < len(header):
        name = header[i].lower()
        if complex_ok and i + 1 < len(header) and header[i + 1].lower() == name:
            signals[name] = data[:, i] + 1j * data[:, i + 1]
            i += 2
        else:
            signals[name] = data[:, i]
            i += 1
    return x, signals


_ERROR_MARKERS = ("error", "singular matrix", "timestep too small", "no convergence", "unknown")


def _errors_from_log(log: str) -> list[str]:
    errs = []
    for line in log.splitlines():
        low = line.lower()
        if any(m in low for m in _ERROR_MARKERS) and "no compatibility mode" not in low:
            errs.append(line.strip())
    return errs


def _simulator_env() -> dict[str, str]:
    """ngspice has no business seeing API keys."""
    secret = ("KEY", "TOKEN", "SECRET", "PASSWORD")
    return {k: v for k, v in os.environ.items() if not any(s in k.upper() for s in secret)}


def _run(exe: str, deck: str, analyses: Analyses, timeout: float,
         want_stab: bool) -> tuple[SimResult, dict[str, float] | None]:
    with tempfile.TemporaryDirectory(prefix="wb_sim_") as tmp:
        tmpdir = Path(tmp)
        # ngspice wants plain ASCII; titles from screenshots can contain Ω, µ, etc.
        (tmpdir / "deck.cir").write_text(deck, encoding="ascii", errors="replace")
        try:
            proc = subprocess.run([exe, "-b", "deck.cir"], cwd=tmpdir, capture_output=True,
                                  text=True, timeout=timeout, env=_simulator_env())
            log = proc.stdout + proc.stderr
        except subprocess.TimeoutExpired:
            return SimResult(ok=False, errors=[f"simulation timed out after {timeout:g}s"]), None

        result = SimResult(ok=True, log=log)
        expected = [("op", analyses.op), ("ac", analyses.ac), ("tran", analyses.tran)]
        for name, wanted in expected:
            if not wanted:
                continue
            path = tmpdir / f"{name}.txt"
            if not path.exists() or path.stat().st_size == 0:
                result.ok = False
                result.errors.append(f"{name} analysis produced no output")
                continue
            x, signals = _read_wrdata(path, complex_ok=(name == "ac"))
            if name == "op":
                result.op = {k: float(v[0]) for k, v in signals.items()}
            elif name == "ac":
                result.ac = Sweep(x, signals)
            else:
                result.tran = Sweep(x, signals)

        settled = None
        stab = tmpdir / "stab.txt"
        if want_stab and stab.exists() and stab.stat().st_size > 0:
            _, signals = _read_wrdata(stab, complex_ok=False)
            settled = {k[2:-1]: float(v[-1]) for k, v in signals.items()}  # "v(out)" -> "out"

        if not result.ok:
            result.errors += _errors_from_log(log)
        return result, settled


def simulate(circuit: Circuit, analyses: Analyses | None = None, timeout: float = 60.0) -> SimResult:
    """Simulate, making sure DC results describe a *stable* operating point.

    Newton iteration converges to any equilibrium, stable or not; an op-amp with swapped
    inputs (positive feedback) has a valid-but-unstable solution at the "correct" output
    voltage, which no real circuit can sit at. So when op-amps are present we kick their
    outputs and watch for 2 ms. If the circuit runs away, we re-solve starting from where
    it ended up (the latched state), and all analyses use that operating point.
    """
    analyses = analyses or Analyses()
    exe = find_ngspice()
    probe = bool(analyses.op and _opamp_outputs(circuit))
    result, settled = _run(exe, build_deck(circuit, analyses, stability_probe=probe),
                           analyses, timeout, want_stab=probe)
    if not (probe and result.ok and settled):
        return result

    moved = [n for n, v in settled.items()
             if abs(v - result.op.get(f"v({n})", v)) > 0.05 + 0.02 * abs(v)]
    if not moved:
        return result
    latched, _ = _run(exe, build_deck(circuit, analyses, nodeset=settled), analyses, timeout,
                      want_stab=False)
    latched.notes.append("DC operating point was unstable; circuit latched to "
                         + ", ".join(f"V({n})={settled[n]:.3g}" for n in moved[:4]))
    return latched
