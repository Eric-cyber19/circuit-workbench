// Types mirror workbench/scene.py and workbench/server.py.

export interface SceneNode {
  name: string;
  label: string;
  voltage: number;
  pos: [number, number];
  ground: boolean;
}

export interface SceneComponent {
  ref: string;
  kind: string;
  kindName: string;
  value: string;
  params: string;
  nodes: string[];
  pins: string[];
  pos: [number, number];
  orientation: "horizontal" | "vertical" | null;
  current: number | null; // A, from nodes[0] to nodes[1]
  power: number | null; // W absorbed (negative = delivered)
  label: string | null;
  labelDirection: [string, string] | null;
}

export interface Scene {
  title: string;
  netlist: string;
  nodes: SceneNode[];
  components: SceneComponent[];
  simOk: boolean;
  simErrors: string[];
  simNotes: string[];
  warnings: string[];
  hasLayout: boolean;
}

export interface ExampleSummary {
  id: string;
  kind: "explain" | "debug";
  title: string;
  description: string;
}

export interface AnswerCheck {
  quantity: string;
  given: number;
  simulated: number | null;
  match: boolean;
}

export interface Explained {
  netlist: string;
  layout: object | null;
  labels: object | null;
  summary: string;
  question: string | null;
  notes?: string | null;
  warnings?: string[];
  answerCheck?: AnswerCheck[];
  answerKey?: string;
  image?: string | null;
  scene: Scene;
  cost?: number;
}

export interface Check {
  description: string;
  passed: boolean;
  message: string;
}

export interface DebugResult {
  faulty: boolean;
  suspects: string[];
  explanation: string;
  designNotes: string;
  checks: Check[];
  fix: string[];
  fixVerified: boolean;
  fixedNetlist: string | null;
  fixedChecks: Check[] | null;
  scene: Scene;
  fixedScene: Scene | null;
  cost: number;
}

export interface Status {
  ai_configured: boolean;
  ai_available: boolean;
  budget_remaining_today: number;
  remaining: Record<string, number>;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  status: () => request<Status>("/api/status"),
  examples: () => request<ExampleSummary[]>("/api/examples"),
  example: (id: string) => request<any>(`/api/examples/${id}`),
  simulate: (netlist: string, layout?: object | null, labels?: object | null) =>
    request<Scene>("/api/simulate", json({ netlist, layout, labels })),
  extract: (file: Blob, name = "screenshot.png") => {
    const form = new FormData();
    form.append("image", file, name);
    return request<Explained>("/api/extract", { method: "POST", body: form });
  },
  debug: (netlist: string, description: string) =>
    request<DebugResult>("/api/debug", json({ netlist, description })),
  chat: (body: {
    netlist: string;
    question: string;
    history: { role: string; content: string }[];
    layout?: object | null;
    labels?: object | null;
    context?: string;
    mode: "tutor" | "direct";
  }) => request<{ answer: string; cost: number }>("/api/chat", json(body)),
  results: () => request<any[]>("/api/results"),
};

// ---------------------------------------------------------------- formatting

const PREFIXES: [number, string][] = [
  [1e9, "G"], [1e6, "M"], [1e3, "k"], [1, ""], [1e-3, "m"], [1e-6, "µ"], [1e-9, "n"], [1e-12, "p"],
];

export function fmt(value: number | null | undefined, unit: string, digits = 3): string {
  if (value === null || value === undefined || !isFinite(value)) return "–";
  if (Math.abs(value) < 1e-12) return `0 ${unit}`;
  const mag = Math.abs(value);
  for (const [scale, prefix] of PREFIXES) {
    if (mag >= scale * 0.9995) {
      const v = value / scale;
      return `${Number(v.toPrecision(digits))} ${prefix}${unit}`;
    }
  }
  return `${value.toPrecision(digits)} ${unit}`;
}

/** Component value with its natural unit, e.g. "4.7k" resistor -> "4.7 kΩ". */
export function valueWithUnit(c: SceneComponent): string {
  if (c.kind === "X" || c.kind === "Q") return c.kind === "Q" ? c.value : c.kindName;
  if (c.kindName === "ammeter") return "ammeter";
  const unit: Record<string, string> = { R: "Ω", C: "F", L: "H", V: "V", I: "A" };
  const raw = c.value.replace(/^dc\s+/i, "").split(/\s+/)[0];
  const m = raw.match(/^([+-]?[\d.]+(?:e[+-]?\d+)?)(meg|[tgkmunpf])?/i);
  if (!m || !unit[c.kind]) return c.value;
  const scale: Record<string, number> = { t: 1e12, g: 1e9, meg: 1e6, k: 1e3, m: 1e-3, u: 1e-6, n: 1e-9, p: 1e-12, f: 1e-15 };
  const v = parseFloat(m[1]) * (m[2] ? scale[m[2].toLowerCase()] : 1);
  return fmt(v, unit[c.kind], 4);
}
