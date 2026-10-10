"""2D placement of a circuit for the 3D view.

Circuits read from a screenshot come with positions from the drawing. Netlists don't, so
this computes a deterministic force-directed layout: nodes repel, components pull the
nodes they connect together, and parallel parts between the same two nodes are fanned out
so they don't overlap.

Layout format (also what the screenshot extractor produces):
  {"nodes": {name: [x, y]}, "components": {ref: [x, y, orientation | None]}}
with x to the right and y downward, as in a drawing. Orientation is "horizontal",
"vertical" or None (follow the line between the part's nodes).
"""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from .netlist import Circuit


def auto_layout(circuit: Circuit, seed: int = 3, iterations: int = 400) -> dict:
    nodes = circuit.nodes(include_ground=True)
    index = {n: i for i, n in enumerate(nodes)}
    # Multi-terminal parts (transistors, op-amps) get a hub vertex so their pins cluster.
    hubs = [c for c in circuit.components if len(c.nodes) > 2]
    n_vert = len(nodes) + len(hubs)
    edges: list[tuple[int, int]] = []
    for c in circuit.components:
        if len(c.nodes) == 2 and c.nodes[0] != c.nodes[1]:
            edges.append((index[c.nodes[0]], index[c.nodes[1]]))
    for h, c in enumerate(hubs):
        for n in set(c.nodes):
            edges.append((len(nodes) + h, index[n]))

    rng = np.random.default_rng(seed)
    pos = rng.uniform(-1, 1, size=(n_vert, 2))
    if "0" in index:
        pos[index["0"]] = [0.0, 1.0]  # start ground at the bottom
    k = 1.0 / math.sqrt(max(n_vert, 1))
    temp = 0.3
    for _ in range(iterations):
        delta = pos[:, None, :] - pos[None, :, :]
        dist = np.linalg.norm(delta, axis=-1) + 1e-9
        disp = (delta / dist[..., None] * (k * k / dist)[..., None]).sum(axis=1)
        for a, b in edges:
            d = pos[a] - pos[b]
            dn = np.linalg.norm(d) + 1e-9
            f = d / dn * (dn * dn / k)
            disp[a] -= f
            disp[b] += f
        if "0" in index:
            disp[index["0"]][1] += 0.5 * k  # gentle pull downward: ground reads as "bottom"
        length = np.linalg.norm(disp, axis=1) + 1e-9
        pos += disp / length[:, None] * np.minimum(length, temp)[:, None]
        temp *= 0.985

    pos -= pos.mean(axis=0)
    span = np.abs(pos).max() or 1.0
    pos /= span

    node_pos = {n: [float(pos[i][0]), float(pos[i][1])] for n, i in index.items()}
    comp_pos: dict[str, list] = {}
    groups: dict[frozenset, list] = defaultdict(list)
    for c in circuit.components:
        if len(c.nodes) == 2:
            groups[frozenset(c.nodes)].append(c)
    for h, c in enumerate(hubs):
        p = pos[len(nodes) + h]
        comp_pos[c.ref] = [float(p[0]), float(p[1]), None]
    for members in groups.values():
        for j, c in enumerate(members):
            a, b = (np.array(node_pos[n]) for n in c.nodes)
            mid = (a + b) / 2
            d = b - a
            perp = np.array([-d[1], d[0]]) / (np.linalg.norm(d) + 1e-9)
            offset = (j - (len(members) - 1) / 2) * 0.28  # fan out parallel parts
            p = mid + perp * offset
            comp_pos[c.ref] = [float(p[0]), float(p[1]), None]
    return {"nodes": node_pos, "components": comp_pos}


def complete_layout(circuit: Circuit, layout: dict | None) -> dict:
    """Use the given layout where it covers the circuit, filling gaps automatically
    (e.g. a part added by a fix, or a sense node inserted for a dependent source)."""
    auto = auto_layout(circuit)
    if not layout:
        return auto
    nodes = dict(auto["nodes"])
    comps = dict(auto["components"])
    given_nodes = layout.get("nodes", {})
    if given_nodes:
        # map the auto layout into the drawing's coordinate range before mixing
        xs = [p[0] for p in given_nodes.values()]
        ys = [p[1] for p in given_nodes.values()]
        cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
        s = max(max(xs) - min(xs), max(ys) - min(ys), 1e-6) / 2
        nodes = {n: [cx + p[0] * s, cy + p[1] * s] for n, p in nodes.items()}
        comps = {r: [cx + p[0] * s, cy + p[1] * s, p[2]] for r, p in comps.items()}
    nodes.update({n: list(p) for n, p in given_nodes.items() if n in nodes})
    for ref, p in layout.get("components", {}).items():
        match = next((c.ref for c in circuit.components if c.ref.lower() == ref.lower()), None)
        if match:
            comps[match] = [p[0], p[1], p[2] if len(p) > 2 else None]
    return {"nodes": nodes, "components": comps}
