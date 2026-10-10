"""Web app backend: free endpoints, spend limits, screenshot-reading conversion, and the
built-in explain examples (each must reproduce its answer key)."""

import json
from pathlib import Path

import pytest

from workbench.netlist import parse_netlist
from workbench.ratelimit import LimitExceeded, SpendGuard
from workbench.simulator import ngspice_available, simulate
from workbench.vision import check_given_answers, to_netlist

needs_sim = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
EXPLAIN = Path(__file__).parent.parent / "examples" / "explain"


# ---------------------------------------------------------------- spend guard

def test_quota_per_visitor(tmp_path):
    g = SpendGuard(tmp_path / "s.json", daily_budget_usd=10, quotas={"chat": 2})
    for _ in range(2):
        g.check("chat", "1.2.3.4")
        g.record("chat", "1.2.3.4", 0.01)
    with pytest.raises(LimitExceeded):
        g.check("chat", "1.2.3.4")
    g.check("chat", "5.6.7.8")  # other visitors unaffected


def test_global_budget_and_persistence(tmp_path):
    path = tmp_path / "s.json"
    g = SpendGuard(path, daily_budget_usd=0.05)
    g.check("extract", "203.0.113.77")
    g.record("extract", "203.0.113.77", 0.06)
    with pytest.raises(LimitExceeded, match="budget"):
        g.check("chat", "someone-else")
    # a restart must not reset today's spend
    assert SpendGuard(path, daily_budget_usd=0.05).status("x")["ai_available"] is False
    assert "203.0.113.77" not in path.read_text()  # visitor IPs are hashed, not stored


def test_new_day_resets(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"day": "2000-01-01", "spent": 99, "visitors": {}}))
    assert SpendGuard(path, daily_budget_usd=1).status("x")["ai_available"]


# ---------------------------------------------------------------- vision conversion

def _node(name, ref=False, label=None):
    return {"name": name, "label": label, "x": 0.5, "y": 0.5, "is_reference": ref}


def _comp(ref, type_, value, nodes, **kw):
    base = {"ref": ref, "type": type_, "value": value, "nodes": nodes, "control_element": None,
            "label": None, "label_direction": None, "x": 0.5, "y": 0.5, "orientation": "horizontal"}
    return {**base, **kw}


@needs_sim
def test_to_netlist_node_voltage_problem():
    raw = {
        "summary": "node voltage problem", "question": None, "notes": "none",
        "nodes": [_node("v1", label="V1"), _node("v2", label="V2"), _node("v3"), _node("ref", True), _node("a")],
        "components": [
            _comp("V10", "voltage_source", "10", ["v1", "ref"]),
            _comp("I1", "current_source", "2", ["v1", "v2"]),
            _comp("R12", "resistor", "12", ["v1", "v3"], label="I3", label_direction=["v1", "v3"]),
            _comp("R5", "resistor", "5", ["v2", "v3"]),
            _comp("R3", "resistor", "3", ["v2", "ref"]),
            _comp("V6", "voltage_source", "6", ["a", "v3"]),
            _comp("R8", "resistor", "8", ["a", "ref"]),
        ],
        "given_answers": [{"quantity": "V2", "value": 4.69, "kind": "node_voltage", "target": "v2"},
                          {"quantity": "I3", "value": 0.625, "kind": "current", "target": "R12"}],
    }
    circuit, layout, labels, warnings = to_netlist(raw)
    assert warnings == []
    assert circuit.component("R3").nodes == ["v2", "0"]  # reference node became ground
    assert labels["components"]["R12"] == {"label": "I3", "direction": ["v1", "v3"]}
    sim = simulate(circuit)
    assert sim.voltage("v2") == pytest.approx(4.6875, abs=1e-3)
    assert all(a["match"] for a in check_given_answers(raw, circuit, sim))


@needs_sim
def test_to_netlist_current_controlled_source_gets_sense_source():
    # CCCS: output = 2 * current through R1 (v1 -> mid), injected into node out
    raw = {
        "summary": "cccs", "question": None, "notes": "none", "given_answers": [],
        "nodes": [_node("v1"), _node("mid"), _node("out"), _node("gnd", True)],
        "components": [
            _comp("Vs", "voltage_source", "10", ["v1", "gnd"]),
            _comp("R1", "resistor", "1k", ["v1", "mid"]),
            _comp("R2", "resistor", "1k", ["mid", "gnd"]),
            _comp("F1", "cccs", "2", ["gnd", "out"], control_element="R1"),
            _comp("RL", "resistor", "1k", ["out", "gnd"]),
        ],
    }
    circuit, *_ = to_netlist(raw)
    sim = simulate(circuit)
    # 10 V across 2k -> 5 mA through R1; F pushes 2 * 5 mA into out -> 10 V across RL
    assert sim.voltage("out") == pytest.approx(10.0, rel=1e-3)
    assert sim.voltage("mid") == pytest.approx(5.0, rel=1e-3)


# ---------------------------------------------------------------- built-in examples

ANSWER_CHECKS = {  # solved by hand
    "node_voltage_two_sources": lambda v, c: (v["a"], 216 / 37),
    "mesh_two_sources": lambda v, c: (c["R6"]["current"], 25 / 9),
    "superposition_two_sources": lambda v, c: (v["a"], 20.0),
    "ideal_opamp_summer": lambda v, c: (v["out"], -4.5),
}


@needs_sim
@pytest.mark.parametrize("name", sorted(ANSWER_CHECKS))
def test_explain_example_matches_answer_key(name):
    from workbench.scene import build_scene
    meta = json.loads((EXPLAIN / name / "example.json").read_text(encoding="utf-8"))
    circuit = parse_netlist(meta["netlist"])
    scene = build_scene(circuit, simulate(circuit), meta["layout"], meta["labels"])
    v = {n["name"]: n["voltage"] for n in scene["nodes"]}
    c = {x["ref"]: x for x in scene["components"]}
    got, want = ANSWER_CHECKS[name](v, c)
    assert got == pytest.approx(want, abs=0.01)


# ---------------------------------------------------------------- API

@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import workbench.server as server
    monkeypatch.setattr(server, "guard", SpendGuard(tmp_path / "s.json", daily_budget_usd=1,
                                                    quotas={"extract": 0, "chat": 0, "debug": 0}))
    return TestClient(server.app)


@needs_sim
def test_free_endpoints(client):
    ex = client.get("/api/examples").json()
    assert {e["kind"] for e in ex} == {"explain", "debug"}
    scene = client.get("/api/examples/explain/node_voltage_two_sources").json()["scene"]
    assert any(n["label"] == "VA" for n in scene["nodes"])
    r = client.post("/api/simulate", json={"netlist": "t\nV1 a 0 9\nR1 a b 1k\nR2 b 0 2k\n"})
    assert r.status_code == 200
    assert {n["name"]: round(n["voltage"], 3) for n in r.json()["nodes"]}["b"] == 6.0


def test_bad_input_is_rejected(client):
    assert client.post("/api/simulate", json={"netlist": "only a title"}).status_code == 400
    assert client.post("/api/simulate", json={"netlist": "x" * 30_000}).status_code == 413
    # traversal attempts with encoded slashes reach the handler and must be refused
    assert client.get("/api/examples/..%2F..%2Fworkbench").status_code == 404
    assert client.get("/api/examples/explain/..%2F..%2F..%2Fworkbench").status_code == 404
    r = client.get("/api/example-image/..%2F..%2F..%2F/pyproject.toml")
    assert r.status_code == 404 and "circuit-workbench" not in r.text
    assert client.get("/api/example-image/..%2F..%2F..%2Fworkbench/server.py").status_code == 404


def test_ai_endpoints_respect_quota(client, monkeypatch):
    import workbench.server as server
    monkeypatch.setattr(server, "credentials_available", lambda: True)
    r = client.post("/api/chat", json={"netlist": "t\nV1 a 0 1\nR1 a 0 1\n", "question": "hi"})
    assert r.status_code == 429


def test_ai_endpoints_without_credentials(client, monkeypatch):
    import workbench.server as server
    monkeypatch.setattr(server, "credentials_available", lambda: False)
    r = client.post("/api/debug", json={"netlist": "t\nV1 a 0 1\nR1 a 0 1\n", "description": "x"})
    assert r.status_code == 503


@needs_sim
def test_non_ascii_title_simulates():
    # titles come from screenshot summaries and can contain Ω (crashed the simulator once)
    c = parse_netlist("* 12 Ω and 5 µF circuit\nV1 a 0 DC 9\nR1 a 0 3\n")
    assert simulate(c).ok
