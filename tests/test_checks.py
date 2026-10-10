from workbench.checks import static_checks
from workbench.netlist import parse_netlist


def kinds(text):
    return {f.kind for f in static_checks(parse_netlist(text))}


def test_clean_circuit_has_no_findings():
    assert kinds("t\nV1 in 0 9\nR1 in out 1k\nR2 out 0 1k\n") == set()


def test_no_ground():
    assert "no_ground" in kinds("t\nV1 a b 9\nR1 a b 1k\n")


def test_dangling_node():
    assert "dangling_node" in kinds("t\nV1 in 0 9\nR1 in out 1k\nR2 x 0 1k\n")


def test_node_behind_capacitor_has_no_dc_path():
    found = static_checks(parse_netlist("t\nV1 in 0 9\nR1 in a 1k\nC1 a b 1u\nR2 b c 1k\n"))
    nodes = {n for f in found if f.kind == "no_dc_path" for n in f.nodes}
    assert nodes == {"b", "c"}


def test_shorted_component():
    assert "shorted_component" in kinds("t\nV1 a 0 9\nR1 a 0 1k\nR2 a a 1k\n")
