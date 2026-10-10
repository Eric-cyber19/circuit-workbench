import pytest

from workbench.edits import Edit, EditError, apply_edits
from workbench.netlist import parse_netlist

C = parse_netlist("t\nV1 a 0 5\nR1 a k 220\nD1 k 0 LED_RED\n")


def test_edits_return_copy():
    out = apply_edits(C, [Edit("set_value", ref="R1", value="1k")])
    assert out.component("R1").value == "1k"
    assert C.component("R1").value == "220"


def test_swap_rewire_remove_add():
    out = apply_edits(C, [
        Edit.from_dict({"op": "swap_pins", "ref": "D1", "pins": [0, 1]}),
        Edit.from_dict({"op": "rewire", "ref": "R1", "pin": 0, "node": "GND"}),
        Edit.from_dict({"op": "add", "line": "C1 k 0 1u"}),
        Edit.from_dict({"op": "remove", "ref": "V1"}),
    ])
    assert out.component("D1").nodes == ["0", "k"]
    assert out.component("R1").nodes == ["0", "k"]
    assert [c.ref for c in out.components] == ["R1", "D1", "C1"]


def test_bad_edits_raise():
    with pytest.raises(EditError):
        apply_edits(C, [Edit("set_value", ref="R9", value="1k")])
    with pytest.raises(EditError):
        apply_edits(C, [Edit("rewire", ref="R1", pin=5, node="x")])
    with pytest.raises(EditError):
        apply_edits(C, [Edit("add", line="R1 a 0 1k")])


def test_edit_dict_round_trip():
    e = Edit("swap_pins", ref="D1", pins=(0, 1))
    assert Edit.from_dict(e.to_dict()) == e
