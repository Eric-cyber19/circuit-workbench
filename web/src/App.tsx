import { memo, useCallback, useEffect, useRef, useState } from "react";
import type { DebugResult, ExampleSummary, Scene, Status } from "./api";
import { api } from "./api";
import { CircuitScene, type Hover, type SceneHandle, type ViewOptions } from "./scene/CircuitScene";
import { voltageColor } from "./scene/geometry";
import { ChatPanel } from "./panels/ChatPanel";
import { Tooltip } from "./panels/common";
import { DebugPanel } from "./panels/DebugPanel";
import { ExplainPanel, type LoadedCircuit } from "./panels/ExplainPanel";
import { ResultsPanel } from "./panels/ResultsPanel";

type Tab = "explain" | "debug" | "results";
const FIRST_EXAMPLE = "explain/node_voltage_two_sources";

const MemoScene = memo(CircuitScene);

export default function App() {
  const [tab, setTab] = useState<Tab>("explain");
  const [examples, setExamples] = useState<ExampleSummary[]>([]);
  const [status, setStatus] = useState<Status | null>(null);
  const [circuit, setCircuit] = useState<LoadedCircuit | null>(null);
  const [debugResult, setDebugResult] = useState<DebugResult | null>(null);
  const [mix, setMix] = useState(0);
  const [hover, setHover] = useState<Hover>(null);
  const [options, setOptions] = useState<ViewOptions>({ landscape: true, labels: true, flow: true, autoRotate: true });
  const sceneRef = useRef<SceneHandle>(null);

  const refreshStatus = useCallback(() => {
    api.status().then(setStatus).catch(() => setStatus(null));
  }, []);

  useEffect(() => {
    api.examples().then(setExamples).catch(() => setExamples([]));
    refreshStatus();
    api.example(FIRST_EXAMPLE).then((e) =>
      setCircuit({
        scene: e.scene, netlist: e.netlist, layout: e.layout, labels: e.labels,
        context: [e.summary, e.question].filter(Boolean).join(" Question: "),
        image: e.image ?? null, explained: e,
      }),
    ).catch(() => {});
  }, [refreshStatus]);

  const onHover = useCallback((h: Hover) => setHover(h), []);
  const onUserInteract = useCallback(() => setOptions((o) => (o.autoRotate ? { ...o, autoRotate: false } : o)), []);
  const toggle = (k: keyof ViewOptions) => setOptions((o) => ({ ...o, [k]: !o[k] }));

  const loadPlain = (scene: Scene, netlist: string, description: string) => {
    setDebugResult(null);
    setCircuit({ scene, netlist, layout: null, labels: null, context: description, image: null, explained: null });
  };

  const aiReady = !!status?.ai_configured && !!status?.ai_available;
  const left = (k: string) => (status ? status.remaining[k] ?? 0 : null);
  const scene = circuit?.scene ?? null;
  const showingDebug = tab === "debug" && debugResult && scene === debugResult.scene;

  return (
    <div className="app">
      <header>
        <div className="brand">
          <div className="brand-mark">
            <svg width="18" height="18" viewBox="0 0 32 32" aria-hidden="true"><path d="M3 16h6l3-7 6 14 3-7h8" stroke="currentColor" strokeWidth="3.2" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
          </div>
          <span className="brand-name">Circuit Workbench</span>
        </div>
        <nav>
          {(["explain", "debug", "results"] as Tab[]).map((t) => (
            <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
              {t === "explain" ? "Explain" : t === "debug" ? "Debug" : "Benchmark"}
            </button>
          ))}
        </nav>
        <div className={`ai-status ${aiReady ? "ok" : "off"}`}>
          {status === null ? "…" : !status.ai_configured ? "AI not configured" : status.ai_available ? "AI available" : "AI paused for today"}
        </div>
      </header>

      <aside>
        {tab === "explain" && (
          <ExplainPanel
            examples={examples.filter((e) => e.kind === "explain")}
            loaded={circuit?.explained ? circuit : null}
            onLoad={(c) => { setDebugResult(null); setCircuit(c); }}
            aiLeft={left("extract")} aiReady={aiReady} onAiUsed={refreshStatus}
          />
        )}
        {tab === "debug" && (
          <DebugPanel
            examples={examples.filter((e) => e.kind === "debug")}
            result={debugResult}
            onScene={loadPlain}
            onResult={(r, netlist, description) => {
              setDebugResult(r);
              setCircuit({ scene: r.scene, netlist, layout: null, labels: null, context: description, image: null, explained: null });
            }}
            mix={mix} setMix={setMix}
            aiLeft={left("debug")} aiReady={aiReady} onAiUsed={refreshStatus}
          />
        )}
        {tab === "results" && <ResultsPanel />}
      </aside>

      <main>
        <div className="stage">
        {scene ? (
          <>
            <MemoScene
              ref={sceneRef}
              scene={scene}
              other={showingDebug ? debugResult!.fixedScene : null}
              mix={showingDebug ? mix : 0}
              options={options}
              suspects={showingDebug && mix < 0.5 ? debugResult!.suspects : []}
              onHover={onHover}
              onUserInteract={onUserInteract}
            />
            <div className="scene-title">{scene.title}</div>
            <div className="toolbar">
              <ToolButton on={options.landscape} onClick={() => toggle("landscape")} title="Raise each node to its voltage" icon={ICONS.height} label="Voltage heights" />
              <ToolButton on={options.flow} onClick={() => toggle("flow")} title="Animate current flow" icon={ICONS.flow} label="Current" />
              <ToolButton on={options.labels} onClick={() => toggle("labels")} title="Show labels" icon={ICONS.label} label="Labels" />
              <ToolButton on={options.autoRotate} onClick={() => toggle("autoRotate")} title="Slowly turn the circuit" icon={ICONS.rotate} label="Rotate" />
              <span className="sep" />
              <ToolButton on={false} onClick={() => sceneRef.current?.resetView()} title="Reset the camera" icon={ICONS.reset} label="Reset" />
            </div>
            <Legend scene={scene} />
            <div className="help">Drag to orbit · scroll to zoom · right-drag to pan · hover for details</div>
            <TooltipLayer hover={hover} scene={scene} />
            {!scene.simOk && <div className="sim-error">Simulation failed: {scene.simErrors.join("; ")}</div>}
          </>
        ) : (
          <div className="empty"><span className="spinner" /> Loading…</div>
        )}
        </div>
      </main>

      <ChatPanel circuit={circuit} aiLeft={left("chat")} aiReady={aiReady} onAiUsed={refreshStatus} />
    </div>
  );
}

const ICONS = {
  height: "M4 20V10M10 20V4M16 20v-8M22 20H2",
  flow: "M3 12h13M12 6l6 6-6 6M21 5v14",
  label: "M3 7V5a2 2 0 0 1 2-2h6l10 10-8 8L3 11V7zM7.5 7.5h.01",
  rotate: "M21 12a9 9 0 1 1-3-6.7L21 8M21 3v5h-5",
  reset: "M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5",
};

function ToolButton({ on, onClick, title, icon, label }: { on: boolean; onClick: () => void; title: string; icon: string; label: string }) {
  return (
    <button className={on ? "on" : ""} onClick={onClick} title={title}>
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icon} /></svg>
      <span className="label">{label}</span>
    </button>
  );
}

function Legend({ scene }: { scene: Scene }) {
  const vs = scene.nodes.map((n) => n.voltage);
  const lo = Math.min(0, ...vs), hi = Math.max(0, ...vs);
  const stops = Array.from({ length: 7 }, (_, i) => voltageColor(lo + ((hi - lo) * i) / 6, lo, hi));
  return (
    <div className="legend">
      <div className="legend-bar" style={{ background: `linear-gradient(90deg, ${stops.join(",")})` }} />
      <div className="legend-labels"><span>{lo.toPrecision(3)} V</span><span>node voltage</span><span>{hi.toPrecision(3)} V</span></div>
    </div>
  );
}

/** Follows the mouse on its own so pointer moves don't re-render the 3D scene. */
function TooltipLayer({ hover, scene }: { hover: Hover; scene: Scene }) {
  const [pos, setPos] = useState({ x: 0, y: 0 });
  useEffect(() => {
    const move = (e: PointerEvent) => setPos({ x: e.clientX, y: e.clientY });
    window.addEventListener("pointermove", move);
    return () => window.removeEventListener("pointermove", move);
  }, []);
  return <Tooltip hover={hover} x={pos.x} y={pos.y} scene={scene} />;
}
