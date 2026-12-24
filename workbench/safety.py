"""Keep untrusted netlists from reaching beyond the circuit simulator.

ngspice can read files (`.include`, `file=`), write files and run shell commands (its
`.control` language), and the text we send it comes from visitors and from AI-proposed
edits. So nothing is passed through unless it is on a short list of things circuits need.

`validate_circuit` runs when a netlist is parsed, after edits are applied, and again in
`build_deck`, the one place every simulation goes through.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .netlist import Circuit


class UnsafeNetlist(ValueError):
    pass


ALLOWED_DIRECTIVES = {".model", ".subckt", ".ends", ".param", ".func", ".ic", ".nodeset",
                      ".global", ".temp", ".option", ".options"}
ALLOWED_MODELS = {"r", "c", "l", "d", "npn", "pnp", "njf", "pjf", "nmf", "pmf",
                  "nmos", "pmos", "vdmos", "sw", "csw"}
ALLOWED_SUBCKT_ELEMENTS = set("RCLDVIBFHQJMEGSWXK")  # notably not A (XSPICE: file access)

# Names are pasted into ngspice commands, where ; > ` $ ! and brackets are special.
_NAME = re.compile(r"[A-Za-z0-9_.+\-:/#]+")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]")  # all but tab
_FILE_ARGUMENT = re.compile(r"\b\w*file\s*=|\bpwlfile\b", re.IGNORECASE)


def _check_text(text: str) -> None:
    if _CONTROL_CHARS.search(text):
        raise UnsafeNetlist("a value contains a line break or control character")
    if '"' in text or "`" in text:
        raise UnsafeNetlist("quotes and backticks aren't supported")
    if _FILE_ARGUMENT.search(text):
        raise UnsafeNetlist("reading from files isn't supported")


def _check_name(name: str, what: str) -> None:
    if not _NAME.fullmatch(name):
        raise UnsafeNetlist(f"{what} {name[:40]!r} contains unsupported characters "
                            "(use letters, digits and _ . + - : / #)")


def _check_directive(line: str) -> None:
    _check_text(line)
    tokens = line.split()
    if not tokens:
        return
    word = tokens[0].lower()
    if word.startswith("."):
        if word not in ALLOWED_DIRECTIVES:
            raise UnsafeNetlist(f"{tokens[0][:40]} isn't supported here")
        if word == ".model":
            kind = re.match(r"\.model\s+\S+\s+([a-z]+)", line.strip(), re.IGNORECASE)
            if not kind or kind.group(1).lower() not in ALLOWED_MODELS:
                raise UnsafeNetlist(f"unsupported model: {line[:60]!r}")
    elif word[0].upper() not in ALLOWED_SUBCKT_ELEMENTS:
        raise UnsafeNetlist(f"unsupported element {tokens[0][:40]!r} in a subcircuit")


def validate_circuit(circuit: "Circuit") -> None:
    """Raise UnsafeNetlist unless every line is plain circuit description."""
    for line in circuit.directives:
        _check_directive(line)
    for c in circuit.components:
        _check_name(c.ref, "part name")
        for n in c.nodes:
            _check_name(n, "node name")
        _check_text(c.value)
        _check_text(c.params)
