"""Parse a SPICE netlist into an editable Circuit model and serialize it back.

Only the top level is parsed into components. `.subckt` blocks, `.model` cards and other
supported directives are kept verbatim so they round-trip unchanged. Analysis and output
commands (`.op`, `.tran`, `.print`) and `.control` blocks are stripped: the simulator
generates its own. Anything that could touch files is refused (see safety.py).
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from .safety import UnsafeNetlist, validate_circuit
from .units import try_parse_value

GROUND_NAMES = {"0", "gnd"}

# Number of node tokens that follow the reference designator, by element letter.
# X (subcircuit) is variable and handled separately.
NODE_COUNT = {
    "R": 2, "C": 2, "L": 2, "D": 2, "V": 2, "I": 2, "B": 2, "F": 2, "H": 2,
    "Q": 3, "J": 3, "M": 4, "E": 4, "G": 4, "S": 4, "W": 2,
}

# Element kinds whose whole tail (after the nodes) is one opaque value string.
_RAW_TAIL = {"V", "I", "B", "E", "G", "F", "H"}

ANALYSIS_DIRECTIVES = {".op", ".ac", ".tran", ".dc", ".noise", ".tf", ".sens", ".pz", ".disto"}

# Output commands: harmless but pointless here, so they are dropped.
IGNORED_DIRECTIVES = {".print", ".plot", ".probe", ".save", ".meas", ".measure", ".four",
                      ".width", ".title", ".backanno"}

PIN_NAMES = {
    "D": ["anode", "cathode"],
    "Q": ["collector", "base", "emitter"],
    "M": ["drain", "gate", "source", "bulk"],
    "J": ["drain", "gate", "source"],
    "V": ["pos", "neg"],
    "I": ["pos", "neg"],
    "E": ["out+", "out-", "ctrl+", "ctrl-"],
    "G": ["out+", "out-", "ctrl+", "ctrl-"],
}


class NetlistError(ValueError):
    pass


def normalize_node(name: str) -> str:
    name = name.lower()
    return "0" if name in GROUND_NAMES else name


@dataclass
class Component:
    ref: str            # reference designator as written, e.g. "R1"
    nodes: list[str]    # normalized (lowercase, ground = "0")
    value: str          # value, model name, subckt name, or source spec
    params: str = ""    # anything after the value, kept verbatim

    @property
    def kind(self) -> str:
        return self.ref[0].upper()

    @property
    def numeric_value(self) -> float | None:
        """Numeric value for R/C/L, else None."""
        if self.kind in {"R", "C", "L"}:
            return try_parse_value(self.value)
        return None

    def pin_names(self) -> list[str]:
        if self.kind == "X" and self.value.upper() == "OPAMP" and len(self.nodes) == 5:
            return ["in+", "in-", "out", "V+", "V-"]
        if self.kind == "X" and self.value.upper() == "IDEAL_OPAMP" and len(self.nodes) == 3:
            return ["in+", "in-", "out"]
        names = PIN_NAMES.get(self.kind)
        if names and len(names) == len(self.nodes):
            return names
        return [f"pin{i + 1}" for i in range(len(self.nodes))]

    def to_line(self) -> str:
        parts = [self.ref, *self.nodes, self.value]
        if self.params:
            parts.append(self.params)
        return " ".join(p for p in parts if p)


@dataclass
class Circuit:
    title: str
    components: list[Component] = field(default_factory=list)
    directives: list[str] = field(default_factory=list)  # .model / .subckt blocks / .param / ...
    analyses: list[str] = field(default_factory=list)    # analysis lines found in the source, as hints

    def copy(self) -> "Circuit":
        return copy.deepcopy(self)

    def component(self, ref: str) -> Component:
        for c in self.components:
            if c.ref.lower() == ref.lower():
                return c
        raise KeyError(f"no component {ref!r}")

    def has_component(self, ref: str) -> bool:
        return any(c.ref.lower() == ref.lower() for c in self.components)

    def nodes(self, include_ground: bool = False) -> list[str]:
        seen: dict[str, None] = {}
        for c in self.components:
            for n in c.nodes:
                if include_ground or n != "0":
                    seen.setdefault(n)
        return list(seen)

    def connections(self) -> dict[str, list[tuple[str, int]]]:
        """node -> [(component ref, pin index), ...]"""
        out: dict[str, list[tuple[str, int]]] = {}
        for c in self.components:
            for i, n in enumerate(c.nodes):
                out.setdefault(n, []).append((c.ref, i))
        return out

    def to_spice(self, include_end: bool = True) -> str:
        title = " ".join(self.title.split())  # a line break here would start a new SPICE line
        lines = [f"* {title}" if not title.startswith("*") else title]
        lines += self.directives
        lines += [c.to_line() for c in self.components]
        if include_end:
            lines.append(".end")
        return "\n".join(lines) + "\n"

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "components": [
                {"ref": c.ref, "kind": c.kind, "nodes": c.nodes, "pins": c.pin_names(),
                 "value": c.value, "params": c.params}
                for c in self.components
            ],
            "nodes": self.nodes(include_ground=True),
        }


def _logical_lines(text: str) -> list[str]:
    """Strip comments and join '+' continuation lines."""
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        stripped = line.lstrip()
        if stripped.startswith("*"):
            out.append(stripped)  # kept so the title line survives; filtered later
            continue
        line = re.split(r"\s;|^;|\s\$\s", line, maxsplit=1)[0].rstrip()
        if stripped.startswith("+"):
            if not out:
                raise NetlistError("continuation line with nothing to continue")
            out[-1] += " " + stripped[1:].strip()
        elif line.strip():
            out.append(line.strip())
    return out


def _split_tokens(line: str) -> list[str]:
    """Whitespace split that keeps parenthesized groups like SIN(0 1 1k) together."""
    tokens, depth, cur = [], 0, ""
    for ch in line:
        if ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        if ch.isspace() and depth == 0:
            if cur:
                tokens.append(cur)
                cur = ""
        else:
            cur += ch
    if cur:
        tokens.append(cur)
    return tokens


def parse_component(line: str) -> Component:
    tokens = _split_tokens(line)
    ref = tokens[0]
    kind = ref[0].upper()
    if kind == "X":
        # X<name> n1 n2 ... subckt [param=value ...]
        params_start = next((i for i, t in enumerate(tokens) if "=" in t), len(tokens))
        if params_start < 3:
            raise NetlistError(f"bad subcircuit instance: {line!r}")
        nodes = tokens[1:params_start - 1]
        return Component(ref, [normalize_node(n) for n in nodes], tokens[params_start - 1],
                         " ".join(tokens[params_start:]))
    if kind not in NODE_COUNT:
        raise NetlistError(f"unsupported element {ref!r} in line {line!r}")
    n = NODE_COUNT[kind]
    if len(tokens) < 1 + n:
        raise NetlistError(f"{ref}: expected {n} nodes in line {line!r}")
    nodes = [normalize_node(t) for t in tokens[1:1 + n]]
    tail = tokens[1 + n:]
    if kind in _RAW_TAIL:
        return Component(ref, nodes, " ".join(tail))
    if not tail:
        raise NetlistError(f"{ref}: missing value in line {line!r}")
    return Component(ref, nodes, tail[0], " ".join(tail[1:]))


def parse_netlist(text: str) -> Circuit:
    lines = _logical_lines(text)
    if not lines:
        raise NetlistError("empty netlist")

    # SPICE convention: the first line is the title, whatever it contains.
    title = lines[0].lstrip("*").strip() or "untitled"
    circuit = Circuit(title=title)

    in_subckt = False
    in_control = False
    for line in lines[1:]:
        low = line.lower()
        if in_control:
            in_control = not low.startswith(".endc")
            continue
        if line.startswith("*"):
            continue
        if in_subckt:
            circuit.directives.append(line)
            in_subckt = not low.startswith(".ends")
            continue
        if low.startswith(".control"):
            in_control = True
        elif low.startswith(".subckt"):
            in_subckt = True
            circuit.directives.append(line)
        elif low.startswith(".end"):
            break
        elif line.startswith("."):
            if low.split()[0] in ANALYSIS_DIRECTIVES:
                circuit.analyses.append(line)
            elif low.split()[0] not in IGNORED_DIRECTIVES:
                circuit.directives.append(line)
        else:
            comp = parse_component(line)
            if circuit.has_component(comp.ref):
                raise NetlistError(f"duplicate reference designator {comp.ref}")
            circuit.components.append(comp)

    if in_subckt:
        raise NetlistError("unterminated .subckt block")
    if not circuit.components:
        raise NetlistError("netlist has no components")
    try:
        validate_circuit(circuit)
    except UnsafeNetlist as e:
        raise NetlistError(str(e)) from None
    return circuit


def load_netlist(path) -> Circuit:
    with open(path, encoding="utf-8") as f:
        return parse_netlist(f.read())
