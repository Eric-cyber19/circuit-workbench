// Turns a simulated circuit into 3D geometry.
//
// The drawing lies in the x-z plane (x right, z toward the viewer, matching a schematic's
// x right / y down). With the voltage landscape on, every node is raised to a height
// proportional to its voltage: all wires of a node sit on one flat "plateau" (they are
// equipotential), and each component is a ramp or lift between two plateaus.

import type { Scene, SceneComponent, SceneNode } from "../api";

export type V3 = [number, number, number];

export interface NodeGeom {
  node: SceneNode;
  point: V3;
  wires: [V3, V3][]; // segments belonging to this node (drawn in its color)
}

export interface ComponentGeom {
  comp: SceneComponent;
  /** Body endpoints: a = terminal on nodes[0] side, b = nodes[1] side (2-terminal parts). */
  a: V3;
  b: V3;
  center: V3;
  pinPoints: V3[]; // multi-terminal parts: where each pin's lead meets the body
  /** Path from nodes[0]'s junction to nodes[1]'s junction through the part (for particles). */
  path: V3[];
}

export interface Geometry {
  nodes: NodeGeom[];
  components: ComponentGeom[];
  vMin: number;
  vMax: number;
  floorY: number;
  heightOf: (v: number) => number;
}

const BODY_LEN = 1.3;
const MAX_HEIGHT = 3.2;

const sub = (a: number[], b: number[]) => [a[0] - b[0], a[1] - b[1]];
const len2 = (v: number[]) => Math.hypot(v[0], v[1]);
const near = (a: number[], b: number[]) => Math.abs(a[0] - b[0]) < 1e-6 && Math.abs(a[1] - b[1]) < 1e-6;

// Ground-referenced diverging palette tuned for a light background:
// 0 V is neutral slate, positive warms through amber to red, negative cools to indigo.
const POS_STOPS = ["#94a3b8", "#f59e0b", "#ef4444"];
const NEG_STOPS = ["#94a3b8", "#3b82f6", "#4338ca"];

function hexToRgb(h: string): number[] {
  const n = parseInt(h.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function ramp(stops: string[], t: number): string {
  const x = Math.max(0, Math.min(1, t)) * (stops.length - 1);
  const i = Math.min(Math.floor(x), stops.length - 2);
  const f = x - i;
  const a = hexToRgb(stops[i]);
  const b = hexToRgb(stops[i + 1]);
  const c = a.map((v, k) => Math.round(v + (b[k] - v) * f));
  return `rgb(${c[0]}, ${c[1]}, ${c[2]})`;
}

export function voltageColor(v: number, vMin: number, vMax: number): string {
  const span = Math.max(Math.abs(vMin), Math.abs(vMax), 1e-9);
  const t = v / span;
  return t >= 0 ? ramp(POS_STOPS, t) : ramp(NEG_STOPS, -t);
}

export function buildGeometry(scene: Scene, heightScale: number, other?: Scene | null, mix = 0): Geometry {
  // Optional before/after blend. Node voltages morph smoothly by name. Parts switch from the
  // "before" circuit to the "after" one halfway: a fix can flip or rewire a part, which
  // changes which direction counts as positive current, so blending currents is meaningless.
  const otherV = new Map(other?.nodes.map((n) => [n.name, n.voltage]));
  const nodes = scene.nodes.map((n) =>
    other && otherV.has(n.name) ? { ...n, voltage: n.voltage + (otherV.get(n.name)! - n.voltage) * mix } : n,
  );
  const known = new Set(nodes.map((n) => n.name));
  const comps = other && mix >= 0.5
    ? other.components.filter((c) => c.nodes.every((n) => known.has(n)))
    : scene.components;

  const volts = nodes.map((n) => n.voltage).concat(other ? other.nodes.map((n) => n.voltage) : []);
  const vMin = Math.min(0, ...volts);
  const vMax = Math.max(0, ...volts);
  const span = Math.max(vMax - vMin, 1e-9);
  const heightOf = (v: number) => (v / span) * MAX_HEIGHT * heightScale;

  const nodeByName = new Map(nodes.map((n) => [n.name, n]));
  const nodePoint = (name: string): V3 => {
    const n = nodeByName.get(name)!;
    return [n.pos[0], heightOf(n.voltage), n.pos[1]];
  };
  const wires = new Map<string, [V3, V3][]>(nodes.map((n) => [n.name, []]));

  const components: ComponentGeom[] = comps.map((c) => {
    const center2 = c.pos;
    if (c.nodes.length !== 2) return multiTerminal(c, center2, nodePoint, wires, heightOf, nodeByName);

    const p0 = nodeByName.get(c.nodes[0])!.pos;
    const p1 = nodeByName.get(c.nodes[1])!.pos;
    let dir: number[];
    let bodyLen = BODY_LEN;
    if (c.orientation === "horizontal") dir = [1, 0];
    else if (c.orientation === "vertical") dir = [0, 1];
    else {
      const d = sub(p1, p0);
      const L = len2(d) || 1;
      dir = [d[0] / L, d[1] / L];
      bodyLen = Math.min(BODY_LEN, 0.6 * L);
    }
    const t1 = [center2[0] - (dir[0] * bodyLen) / 2, center2[1] - (dir[1] * bodyLen) / 2];
    const t2 = [center2[0] + (dir[0] * bodyLen) / 2, center2[1] + (dir[1] * bodyLen) / 2];
    // attach each body end to the nearer node
    const straight = len2(sub(t1, p0)) + len2(sub(t2, p1));
    const swapped = len2(sub(t2, p0)) + len2(sub(t1, p1));
    const [ta, tb] = straight <= swapped ? [t1, t2] : [t2, t1];

    const lead = (term: number[], node: string): V3[] => {
      const p = nodeByName.get(node)!.pos;
      const y = heightOf(nodeByName.get(node)!.voltage);
      let pts2: number[][];
      if (!c.orientation) pts2 = [p, term];
      else {
        const corner = c.orientation === "horizontal" ? [p[0], term[1]] : [term[0], p[1]];
        pts2 = [p, corner, term].filter((q, i, arr) => i === 0 || !near(q, arr[i - 1]));
      }
      const pts = pts2.map((q) => [q[0], y, q[1]] as V3);
      for (let i = 0; i + 1 < pts.length; i++) wires.get(node)!.push([pts[i], pts[i + 1]]);
      return pts;
    };
    const leadA = lead(ta, c.nodes[0]);
    const leadB = lead(tb, c.nodes[1]);
    const a = leadA[leadA.length - 1];
    const b = leadB[leadB.length - 1];
    const center: V3 = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2];
    return { comp: c, a, b, center, pinPoints: [], path: [...leadA, ...[...leadB].reverse()] };
  });

  const allY = nodes.map((n) => heightOf(n.voltage));
  const floorY = Math.min(0, ...allY) - 1.6;
  return {
    nodes: nodes.map((n) => ({ node: n, point: nodePoint(n.name), wires: wires.get(n.name)! })),
    components,
    vMin,
    vMax,
    floorY,
    heightOf,
  };
}

function multiTerminal(
  c: SceneComponent,
  center2: [number, number],
  nodePoint: (n: string) => V3,
  wires: Map<string, [V3, V3][]>,
  heightOf: (v: number) => number,
  nodeByName: Map<string, SceneNode>,
): ComponentGeom {
  const ys = c.nodes.map((n) => heightOf(nodeByName.get(n)!.voltage));
  const y = ys.reduce((s, v) => s + v, 0) / ys.length;
  // op-amp-style pin placement: inputs on the left, output on the right, supplies top/bottom
  const offsets: Record<string, [number, number]> = {
    "in+": [-0.6, 0.22], "in-": [-0.6, -0.22], out: [0.6, 0], "V+": [0, -0.45], "V-": [0, 0.45],
    collector: [0.3, -0.45], base: [-0.5, 0], emitter: [0.3, 0.45],
    drain: [0.3, -0.45], gate: [-0.5, 0], source: [0.3, 0.45], bulk: [0.5, 0],
  };
  const pinPoints: V3[] = c.pins.map((pin, i) => {
    const o = offsets[pin] ?? [Math.cos((i / c.pins.length) * 2 * Math.PI) * 0.5, Math.sin((i / c.pins.length) * 2 * Math.PI) * 0.5];
    return [center2[0] + o[0], y, center2[1] + o[1]];
  });
  c.nodes.forEach((n, i) => wires.get(n)!.push([nodePoint(n), pinPoints[i]]));
  const center: V3 = [center2[0], y, center2[1]];
  return { comp: c, a: center, b: center, center, pinPoints, path: [] };
}

/** Points along a polyline at fraction t (0..1) of its length. */
export function pointAt(path: V3[], lengths: number[], total: number, t: number): V3 {
  let d = t * total;
  for (let i = 0; i < lengths.length; i++) {
    if (d <= lengths[i] || i === lengths.length - 1) {
      const f = lengths[i] ? Math.min(1, d / lengths[i]) : 0;
      const p = path[i];
      const q = path[i + 1];
      return [p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f, p[2] + (q[2] - p[2]) * f];
    }
    d -= lengths[i];
  }
  return path[path.length - 1];
}

export function segmentLengths(path: V3[]): { lengths: number[]; total: number } {
  const lengths: number[] = [];
  for (let i = 0; i + 1 < path.length; i++) {
    const p = path[i];
    const q = path[i + 1];
    lengths.push(Math.hypot(q[0] - p[0], q[1] - p[1], q[2] - p[2]));
  }
  return { lengths, total: lengths.reduce((s, l) => s + l, 0) };
}
