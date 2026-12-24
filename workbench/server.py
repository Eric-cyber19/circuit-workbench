"""Web API for the 3D workbench.

  GET  /api/status            AI availability and this visitor's remaining quota
  GET  /api/examples          example circuits (free: precomputed or simulated only)
  GET  /api/examples/{id}
  POST /api/simulate          netlist (+ layout/labels) -> 3D scene          free
  POST /api/extract           screenshot -> netlist + scene                  AI, limited
  POST /api/debug             netlist + intent -> diagnosis + fixed scene    AI, limited
  POST /api/chat              question about the loaded circuit              AI, limited
  GET  /api/results           benchmark summary

Run:  python -m workbench serve   (serves the built frontend from web/dist too)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .bench.build import BENCH_DIR, EXAMPLES
from .edits import apply_edits
from .layout import auto_layout
from .llm import LLMError, credentials_available
from .netlist import Circuit, NetlistError, load_netlist, parse_netlist
from .ratelimit import LimitExceeded, SpendGuard
from .scene import build_scene
from .simulator import Analyses, simulate
from .spec import Spec, check_spec, load_spec

ROOT = Path(__file__).resolve().parents[1]
WEB_DIST = ROOT / "web" / "dist"
EXPLAIN_DIR = EXAMPLES / "explain"
STATE_DIR = Path(os.environ.get("WORKBENCH_STATE_DIR", ROOT / ".state"))

MAX_NETLIST_CHARS = 20_000
MAX_COMPONENTS = 60
MAX_IMAGE_BYTES = 5 * 1024 * 1024

app = FastAPI(title="Circuit Workbench")
guard = SpendGuard(STATE_DIR / "spend.json")

_llm_singletons: dict = {}


def _llm(kind: str):
    """Lazily build shared AI clients (so the server starts without credentials)."""
    if kind not in _llm_singletons:
        if kind == "extract":
            from .llm import ClaudeJSON
            _llm_singletons[kind] = ClaudeJSON(effort="high")
        elif kind == "chat":
            from .chat import CircuitChat
            _llm_singletons[kind] = CircuitChat()
        elif kind == "debug":
            from .diagnose import build_diagnoser
            _llm_singletons[kind] = build_diagnoser("llm_sim")
    return _llm_singletons[kind]


def _inside(base: Path, *parts: str) -> Path:
    """Resolve a path from URL parts and refuse anything that escapes `base`."""
    path = base.joinpath(*parts).resolve()
    if not path.is_relative_to(base.resolve()):
        raise HTTPException(404, "No such example.")
    return path


def client_ip(request: Request) -> str:
    """The visitor's address, for quotas.

    Proxies append to X-Forwarded-For, so its first entries are whatever the visitor sent
    and can't be trusted. Render sits behind Cloudflare, which overwrites CF-Connecting-IP.
    Without that header, use the last entry: at worst visitors share a quota, but nobody
    can invent a new address to escape theirs.
    """
    if os.environ.get("WORKBENCH_TRUST_PROXY") == "1":
        ip = request.headers.get("cf-connecting-ip", "").strip()
        if ip:
            return ip
        fwd = ",".join(request.headers.getlist("x-forwarded-for"))
        if fwd.strip(", "):
            return fwd.strip(", ").split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def _parse(netlist: str) -> Circuit:
    if len(netlist) > MAX_NETLIST_CHARS:
        raise HTTPException(413, "Netlist is too large for the demo.")
    try:
        circuit = parse_netlist(netlist)
    except NetlistError as e:
        raise HTTPException(400, f"Couldn't read that netlist: {e}") from None
    if len(circuit.components) > MAX_COMPONENTS:
        raise HTTPException(413, f"The demo handles up to {MAX_COMPONENTS} parts.")
    return circuit


def _require_ai(action: str, request: Request) -> str:
    if not credentials_available():
        raise HTTPException(503, "AI features aren't configured on this server.")
    ip = client_ip(request)
    try:
        guard.check(action, ip)
    except LimitExceeded as e:
        raise HTTPException(429, str(e)) from None
    return ip


@app.exception_handler(LLMError)
async def _llm_error(request: Request, exc: LLMError):
    return JSONResponse(status_code=502, content={"detail": f"The AI request failed: {exc}"})


# ---------------------------------------------------------------- free endpoints

@app.get("/api/health")
def health():
    """For the host's health check: the app is up and ngspice is installed."""
    from .simulator import ngspice_available
    return {"ok": True, "ngspice": ngspice_available()}


@app.get("/api/status")
def status(request: Request):
    return {"ai_configured": credentials_available(), **guard.status(client_ip(request))}


def _debug_examples() -> list[dict]:
    out = []
    for d in sorted(p for p in EXAMPLES.iterdir() if (p / "spec.json").exists()):
        spec = json.loads((d / "spec.json").read_text(encoding="utf-8"))
        out.append({"id": d.name, "kind": "debug", "title": load_netlist(d / "circuit.cir").title,
                    "description": spec.get("description", "")})
    return out


def _explain_examples() -> list[dict]:
    out = []
    if EXPLAIN_DIR.exists():
        for d in sorted(p for p in EXPLAIN_DIR.iterdir() if (p / "example.json").exists()):
            meta = json.loads((d / "example.json").read_text(encoding="utf-8"))
            out.append({"id": f"explain/{d.name}", "kind": "explain", "title": meta["title"],
                        "description": meta.get("summary", "")})
    return out


@app.get("/api/examples")
def examples():
    return _explain_examples() + _debug_examples()


@app.get("/api/examples/{example_id:path}")
def example(example_id: str):
    if example_id.startswith("explain/"):
        d = _inside(EXPLAIN_DIR, example_id.split("/", 1)[1])
        if not (d / "example.json").exists():
            raise HTTPException(404, "No such example.")
        meta = json.loads((d / "example.json").read_text(encoding="utf-8"))
        circuit = parse_netlist(meta["netlist"])
        scene = build_scene(circuit, simulate(circuit), meta.get("layout"), meta.get("labels"),
                            title=meta["title"])
        image = next((p.name for p in d.iterdir() if p.stem == "image"), None)
        return {**meta, "kind": "explain", "scene": scene,
                "image": f"/api/example-image/{d.name}/{image}" if image else None}
    d = _inside(EXAMPLES, example_id)
    if not (d / "spec.json").exists():
        raise HTTPException(404, "No such example.")
    circuit = load_netlist(d / "circuit.cir")
    spec = json.loads((d / "spec.json").read_text(encoding="utf-8"))
    return {"kind": "debug", "title": circuit.title, "netlist": circuit.to_spice(),
            "description": spec.get("description", ""),
            "scene": build_scene(circuit, simulate(circuit))}


@app.get("/api/example-image/{name}/{filename}")
def example_image(name: str, filename: str):
    path = _inside(EXPLAIN_DIR, name, filename)
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


class SimulateRequest(BaseModel):
    netlist: str
    layout: dict | None = None
    labels: dict | None = None


@app.post("/api/simulate")
def simulate_endpoint(req: SimulateRequest):
    circuit = _parse(req.netlist)
    return build_scene(circuit, simulate(circuit, Analyses(op=True)), req.layout, req.labels)


@app.get("/api/results")
def results():
    out = []
    for p in sorted((BENCH_DIR / "results").glob("*_all.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        out.append({"diagnoser": r["diagnoser"], "model": r.get("model"),
                    "n_cases": r["n_cases"], "summary": r["summary"]})
    return out


# ---------------------------------------------------------------- AI endpoints

@app.post("/api/extract")
async def extract(request: Request, image: UploadFile = File(...)):
    ip = _require_ai("extract", request)
    data = await image.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "Image is larger than 5 MB.")
    from .vision import ExtractionError, check_given_answers, extract_circuit
    llm = _llm("extract")
    try:
        result = extract_circuit(llm, data, image.content_type or "")
    except ExtractionError as e:
        guard.record("extract", ip, 0.02)
        raise HTTPException(422, str(e)) from None
    guard.record("extract", ip, result["cost"])
    circuit = result["circuit"]
    sim = simulate(circuit, Analyses(op=True))
    raw = result["raw"]
    return {
        "netlist": circuit.to_spice(), "layout": result["layout"], "labels": result["labels"],
        "summary": raw["summary"], "question": raw.get("question"), "notes": raw.get("notes"),
        "warnings": result["warnings"], "answerCheck": check_given_answers(raw, circuit, sim),
        "scene": build_scene(circuit, sim, result["layout"], result["labels"],
                             title=raw["summary"][:80]),
        "cost": round(result["cost"], 4),
    }


class DebugRequest(BaseModel):
    netlist: str
    description: str = Field(max_length=2000)


@app.post("/api/debug")
def debug(req: DebugRequest, request: Request):
    circuit = _parse(req.netlist)
    ip = _require_ai("debug", request)
    from .diagnose import CaseInput
    diagnoser = _llm("debug")
    d = diagnoser.diagnose(CaseInput(circuit, req.description))
    guard.record("debug", ip, d.cost_usd)

    spec_dict, _ = diagnoser.cache.get_or_compile(diagnoser.llm, circuit, req.description)
    spec = Spec.from_dict(spec_dict)
    layout = auto_layout(circuit)

    def checks(c: Circuit) -> list[dict]:
        report = check_spec(spec, simulate(c, spec.analyses), c)
        return [{"description": r.assertion.raw.get("description") or r.assertion.id,
                 "passed": r.passed, "message": r.message} for r in report.results]

    fixed = apply_edits(circuit, d.fix) if d.fix else None
    return {
        "faulty": d.faulty, "suspects": d.suspects[:3],
        "explanation": d.notes[-1] if d.notes else "",
        "designNotes": spec_dict.get("description", ""),
        "checks": checks(circuit),
        "fix": [e.describe() for e in d.fix] if d.fix else [],
        "fixVerified": bool(d.extras.get("verified")),
        "fixedNetlist": fixed.to_spice() if fixed else None,
        "fixedChecks": checks(fixed) if fixed else None,
        "scene": build_scene(circuit, simulate(circuit, Analyses(op=True)), layout),
        "fixedScene": build_scene(fixed, simulate(fixed, Analyses(op=True)), layout) if fixed else None,
        "cost": round(d.cost_usd, 4),
    }


class ChatMessage(BaseModel):
    role: str
    content: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    netlist: str
    question: str = Field(max_length=1500)
    history: list[ChatMessage] = Field(default_factory=list, max_length=20)
    layout: dict | None = None
    labels: dict | None = None
    context: str = Field(default="", max_length=2000)
    mode: str = "tutor"


@app.post("/api/chat")
def chat(req: ChatRequest, request: Request):
    circuit = _parse(req.netlist)
    ip = _require_ai("chat", request)
    scene = build_scene(circuit, simulate(circuit, Analyses(op=True)), req.layout, req.labels)
    text, cost = _llm("chat").answer(circuit, scene, req.question,
                                     [m.model_dump() for m in req.history], req.context, req.mode)
    guard.record("chat", ip, cost)
    return {"answer": text, "cost": round(cost, 4)}


# ---------------------------------------------------------------- frontend

if WEB_DIST.exists():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "Unknown API route.")
        target = (WEB_DIST / path).resolve()
        if path and target.is_file() and target.is_relative_to(WEB_DIST.resolve()):
            return FileResponse(target)
        return FileResponse(WEB_DIST / "index.html")
