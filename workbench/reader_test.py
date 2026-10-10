"""Measure the screenshot reader on a folder of real circuit problems.

  python -m workbench reader-test test_images          # reads every image, writes a report
  python -m workbench reader-test test_images --dry-run

For each image: Claude reads it, the circuit is simulated, and any answers printed in the
image are compared with the simulation. You can also add answers for an image in
`<image name>.answers.json` (e.g. {"V2": 4.69, "I3": 0.625}) for problems that don't print
them; keys are matched against node and part labels from the reading.

Readings are cached per image (by content hash) in <folder>/.reader_cache, so rerunning the
report only pays for new or changed images.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
from pathlib import Path

from .llm import ClaudeJSON
from .simulator import simulate
from .scene import build_scene
from .vision import ExtractionError, check_given_answers, extract_circuit, to_netlist

IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
EST_COST = 0.08  # measured cost of one read with Claude Opus 5


def _read_cached(folder: Path, image: Path, llm: ClaudeJSON | None) -> dict:
    data = image.read_bytes()
    key = hashlib.sha256(data).hexdigest()[:20]
    cache = folder / ".reader_cache" / f"{key}.json"
    if cache.exists():
        return {**json.loads(cache.read_text(encoding="utf-8")), "cached": True}
    if llm is None:
        raise RuntimeError("not cached")
    media = mimetypes.guess_type(image.name)[0] or "image/png"
    try:
        result = extract_circuit(llm, data, media)
        entry = {"raw": result["raw"], "cost": result["cost"], "error": None}
    except ExtractionError as e:
        entry = {"raw": None, "cost": 0.0, "error": str(e)}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(entry, indent=1, ensure_ascii=False), encoding="utf-8")
    return {**entry, "cached": False}


def _manual_checks(answers: dict, scene: dict) -> list[dict]:
    """Compare user-provided answers with node voltages / labeled currents by label."""
    by_label: dict[str, float] = {}
    for n in scene["nodes"]:
        for key in {n["label"], n["name"]}:
            by_label[str(key).lower().split(" ")[0]] = n["voltage"]
    for c in scene["components"]:
        if c.get("label") and c["current"] is not None:
            cur = c["current"]
            d = c.get("labelDirection")
            if d and d == [c["nodes"][1], c["nodes"][0]]:
                cur = -cur
            by_label[c["label"].lower()] = cur
        if c["current"] is not None:
            by_label.setdefault(f"i({c['ref'].lower()})", c["current"])
    out = []
    for name, want in answers.items():
        got = by_label.get(name.lower())
        ok = got is not None and abs(got - want) <= max(0.02 * abs(want), 0.01)
        out.append({"quantity": name, "given": want, "simulated": got, "match": ok})
    return out


def run(folder: Path, dry_run: bool = False, log=print) -> dict:
    images = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_TYPES)
    if not images:
        log(f"No images in {folder}. Supported: {', '.join(sorted(IMAGE_TYPES))}")
        return {}
    new = []
    for p in images:
        key = hashlib.sha256(p.read_bytes()).hexdigest()[:20]
        if not (folder / ".reader_cache" / f"{key}.json").exists():
            new.append(p)
    log(f"{len(images)} images, {len(new)} not read yet (about ${EST_COST * len(new):.2f} to read them)")
    if dry_run:
        return {}

    llm = ClaudeJSON(effort="high") if new else None
    rows = []
    for p in images:
        entry = _read_cached(folder, p, llm)
        row = {"image": p.name, "cost": entry["cost"], "cached": entry["cached"]}
        if entry["error"]:
            rows.append({**row, "status": "not read", "detail": entry["error"]})
            log(f"  {p.name}: NOT READ - {entry['error']}")
            continue
        raw = entry["raw"]
        circuit, layout, labels, warnings = to_netlist(raw)
        sim = simulate(circuit)
        scene = build_scene(circuit, sim, layout, labels)
        checks = check_given_answers(raw, circuit, sim)
        manual = p.with_name(p.stem + ".answers.json")
        if manual.exists():
            checks += _manual_checks(json.loads(manual.read_text(encoding="utf-8")), scene)
        if not sim.ok:
            status = "simulation failed"
        elif not checks:
            status = "no answers to check"
        elif all(c["match"] for c in checks):
            status = "correct"
        else:
            status = "MISMATCH"
        rows.append({**row, "status": status, "summary": raw["summary"], "question": raw.get("question"),
                     "notes": raw.get("notes"), "warnings": warnings, "checks": checks,
                     "netlist": circuit.to_spice()})
        log(f"  {p.name}: {status}" + (f"  ({sum(c['match'] for c in checks)}/{len(checks)} answers match)" if checks else ""))

    checked = [r for r in rows if r["status"] in ("correct", "MISMATCH")]
    summary = {
        "images": len(rows),
        "read": sum(r["status"] != "not read" for r in rows),
        "checked_against_answers": len(checked),
        "correct": sum(r["status"] == "correct" for r in checked),
        "spent_this_run": round(sum(r["cost"] for r in rows if not r["cached"]), 4),
    }
    report = folder / "report.md"
    report.write_text(_markdown(summary, rows), encoding="utf-8")
    (folder / "report.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1,
                                                   ensure_ascii=False), encoding="utf-8")
    log(f"\nRead {summary['read']}/{summary['images']}; correct on "
        f"{summary['correct']}/{summary['checked_against_answers']} with answers to check. "
        f"Spent ${summary['spent_this_run']:.2f}. Report: {report}")
    return summary


def _markdown(summary: dict, rows: list[dict]) -> str:
    lines = ["# Screenshot reader test", "",
             f"- Images: {summary['images']}, read: {summary['read']}",
             f"- Correct (all answers match): {summary['correct']} / {summary['checked_against_answers']} "
             "with answers to check",
             f"- Spent this run: ${summary['spent_this_run']:.2f}", ""]
    for r in rows:
        lines += [f"## {r['image']}: {r['status']}", ""]
        if r.get("detail"):
            lines += [r["detail"], ""]
            continue
        lines += [r["summary"], ""]
        for c in r["checks"]:
            sim = "–" if c["simulated"] is None else f"{c['simulated']:.4g}"
            lines.append(f"- {'✓' if c['match'] else '✗'} {c['quantity']}: answer {c['given']}, simulated {sim}")
        if r.get("notes") and r["notes"] != "none":
            lines += ["", f"Notes: {r['notes']}"]
        lines += ["", "```", r["netlist"].rstrip(), "```", ""]
    return "\n".join(lines) + "\n"
