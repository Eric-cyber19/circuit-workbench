"""Untrusted netlists must not be able to read files, write files or run commands."""

import json

import pytest

from workbench.edits import Edit, EditError, apply_edits
from workbench.netlist import NetlistError, parse_netlist
from workbench.safety import UnsafeNetlist
from workbench.simulator import Analyses, _simulator_env, build_deck, ngspice_available, simulate

BASE = "* t\nV1 a 0 DC 5\nR1 a 0 1k\n"
needs_sim = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


@pytest.mark.parametrize("line", [
    ".include /etc/passwd",
    ".INC /etc/passwd",
    ".lib /etc/passwd tt",
    "R2 a>/tmp/x 0 1k",
    "R2 a(;shell id;) 0 1k",
    "R2 a`id` 0 1k",
    "R2 a$HOME 0 1k",
    'V2 b 0 PWL file="/etc/passwd"',
    "V2 b 0 PWLFILE /etc/passwd",
    '.model m filesource (file="/etc/passwd")',
    ".model m d_process (process_file=x)",
    ".subckt s x y\n.include /etc/passwd\n.ends",
    ".subckt s x y\n.control\nshell id\n.endc\n.ends",
    ".subckt s x y\nA1 [x y] m\n.ends",
])
def test_dangerous_lines_are_refused(line):
    with pytest.raises(NetlistError):
        parse_netlist(BASE + line + "\n.end\n")


@pytest.mark.parametrize("edit", [
    Edit("set_value", ref="R1", value="1k\n.control\nshell id\n.endc"),
    Edit("rewire", ref="R1", pin=0, node="a>/tmp/x"),
    Edit("add", line="R2 a 0 (1k\n.include /etc/passwd\n)"),
])
def test_dangerous_edits_are_refused(edit):
    with pytest.raises(EditError):
        apply_edits(parse_netlist(BASE), [edit])


def test_deck_builder_checks_circuits_changed_in_code():
    c = parse_netlist(BASE)
    c.component("R1").value = "1k\n.include /etc/passwd"
    with pytest.raises(UnsafeNetlist):
        build_deck(c, Analyses())


def test_title_cannot_start_a_new_line():
    c = parse_netlist(BASE)
    c.title = "x\n.include /etc/passwd"
    assert "\n.include" not in c.to_spice()


def test_simulator_does_not_see_api_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    env = _simulator_env()
    assert "ANTHROPIC_API_KEY" not in env and "PATH" in env


@needs_sim
def test_ordinary_features_still_work():
    c = parse_netlist("""* features
.param rv=1k
.options reltol=1e-4
.model MYD D(Is=1n N=1.8)
.subckt half in out
* a comment
R1 in out 1k
R2 out 0 1k
.ends half
V1 in+ 0 DC 10
X1 in+ mid half
R3 in+ d {rv}
D1 d 0 MYD
.print dc v(mid)
.end
""")
    sim = simulate(c)
    assert sim.ok, sim.errors
    assert sim.voltage("mid") == pytest.approx(5.0, rel=1e-3)


# ---------------------------------------------------------------- the web server

NETLIST = {"netlist": BASE}


@pytest.fixture
def server(tmp_path, monkeypatch):
    import workbench.server as server
    from workbench.ratelimit import SpendGuard
    monkeypatch.setattr(server, "guard", SpendGuard(tmp_path / "s.json", daily_budget_usd=1,
                                                    quotas={"chat": 1}))
    monkeypatch.setattr(server, "credentials_available", lambda: True)
    return server


@pytest.fixture
def client(server):
    from fastapi.testclient import TestClient
    return TestClient(server.app, raise_server_exceptions=False)


def test_include_is_a_clear_400(client):
    r = client.post("/api/simulate", json={"netlist": BASE + ".include /etc/passwd\n"})
    assert r.status_code == 400 and "root:" not in r.text


@needs_sim
@pytest.mark.parametrize("headers", [
    lambda i: {"cf-connecting-ip": "1.1.1.1", "x-forwarded-for": f"9.9.9.{i}, 1.1.1.1"},
    lambda i: {"x-forwarded-for": f"9.9.9.{i}, 1.1.1.1"},
])
def test_fake_addresses_do_not_escape_the_quota(server, client, monkeypatch, headers):
    class Chat:
        def answer(self, *a, **k):
            return "ok", 0.0
    monkeypatch.setenv("WORKBENCH_TRUST_PROXY", "1")
    monkeypatch.setitem(server._llm_singletons, "chat", Chat())
    codes = [client.post("/api/chat", json={**NETLIST, "question": "q"}, headers=headers(i)).status_code
             for i in range(3)]
    assert codes == [200, 429, 429]


def test_budget_returns_the_next_day_without_a_restart(tmp_path):
    from workbench.ratelimit import SpendGuard
    g = SpendGuard(tmp_path / "s.json", daily_budget_usd=1)
    g.record("chat", "a", 5)
    assert not g.status("a")["ai_available"]
    g._state["day"] = "2000-01-01"  # as if midnight passed while the server kept running
    assert g.status("a")["ai_available"]
    g._state.update(day="2000-01-01", spent=5)
    g.record("chat", "a", 0.1)
    assert json.loads((tmp_path / "s.json").read_text())["spent"] == 0.1


@needs_sim
@pytest.mark.parametrize("status, words", [(401, "check your API key"), (429, "rate limiting"),
                                           (500, "HTTP 500")])
def test_chat_explains_api_failures(server, client, monkeypatch, status, words):
    import importlib

    import anthropic
    # the SDK moved from httpx to httpx2; use whichever one its client is built on
    base = next(c for c in anthropic.DefaultHttpxClient.__mro__ if c.__module__.startswith("httpx"))
    httpx = importlib.import_module(base.__module__.split(".")[0])
    from workbench.chat import CircuitChat
    http = httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(status, json={"type": "error", "error": {"type": "x", "message": "x"}})))
    api = anthropic.Anthropic(api_key="not-a-real-key", http_client=http, max_retries=0)
    monkeypatch.setitem(server._llm_singletons, "chat", CircuitChat(client=api))
    r = client.post("/api/chat", json={**NETLIST, "question": "q"})
    assert r.status_code == 502 and words in r.json()["detail"]
