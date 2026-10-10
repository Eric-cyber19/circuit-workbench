import pytest

from workbench.netlist import NetlistError, parse_netlist

DIVIDER = """* divider
V1 in 0 DC 9
R1 in out 12k ; top leg
R2 out GND 6.8k
.op
.end
"""


def test_parse_basic():
    c = parse_netlist(DIVIDER)
    assert c.title == "divider"
    assert [x.ref for x in c.components] == ["V1", "R1", "R2"]
    assert c.component("r2").nodes == ["out", "0"]  # gnd normalized, lookup case-insensitive
    assert c.component("R1").numeric_value == 12e3
    assert c.component("V1").value == "DC 9"
    assert c.analyses == [".op"]
    assert c.nodes() == ["in", "out"]


def test_round_trip():
    c = parse_netlist(DIVIDER)
    again = parse_netlist(c.to_spice())
    assert [x.to_line() for x in again.components] == [x.to_line() for x in c.components]


def test_continuation_and_parenthesized_source():
    c = parse_netlist("t\nV1 in 0 SIN(0 1\n+ 1k)\nR1 in 0 1k\n")
    assert c.component("V1").value == "SIN(0 1 1k)"


def test_subckt_kept_verbatim_and_instance_parsed():
    text = """t
.subckt BUF a y
R1 a y 1
.ends BUF
X1 in out BUF
R2 out 0 1k
V1 in 0 1
"""
    c = parse_netlist(text)
    assert [x.ref for x in c.components] == ["X1", "R2", "V1"]  # subckt internals not top-level
    assert c.component("X1").nodes == ["in", "out"]
    assert c.component("X1").value == "BUF"
    assert c.directives[0].lower().startswith(".subckt")


def test_control_block_stripped():
    c = parse_netlist("t\nR1 a 0 1\nV1 a 0 1\n.control\nrun\nplot v(a)\n.endc\n")
    assert c.directives == []


def test_errors():
    with pytest.raises(NetlistError):
        parse_netlist("t\nR1 a 0 1\nR1 a 0 2\n")  # duplicate ref
    with pytest.raises(NetlistError):
        parse_netlist("t\nR1 a\n")  # missing node
    with pytest.raises(NetlistError):
        parse_netlist("only a title\n")
