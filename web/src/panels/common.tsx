import type { Scene, SceneComponent } from "../api";
import { fmt, valueWithUnit } from "../api";
import type { Hover } from "../scene/CircuitScene";

/** Current in the direction the problem's label arrow points, if it has one. */
export function labeledCurrent(c: SceneComponent): { value: number | null; from: string; to: string } {
  const [n0, n1] = c.nodes;
  if (c.current === null) return { value: null, from: n0, to: n1 };
  if (c.labelDirection && c.labelDirection[0] === n1 && c.labelDirection[1] === n0) {
    return { value: -c.current, from: n1, to: n0 };
  }
  return { value: c.current, from: n0, to: n1 };
}

export function Tooltip({ hover, x, y, scene }: { hover: Hover; x: number; y: number; scene: Scene }) {
  if (!hover) return null;
  const label = (n: string) => scene.nodes.find((m) => m.name === n)?.label ?? n;
  let body;
  if (hover.kind === "node") {
    const n = hover.node;
    const parts = scene.components.filter((c) => c.nodes.includes(n.name)).map((c) => c.ref);
    body = (
      <>
        <div className="tt-title">{n.ground ? "Reference node (ground)" : `Node ${n.label}`}</div>
        <div className="tt-big">{fmt(n.voltage, "V", 4)}</div>
        <div className="tt-dim">connects {parts.join(", ")}</div>
      </>
    );
  } else {
    const c = hover.comp;
    const cur = labeledCurrent(c);
    const delivering = c.power !== null && c.power < -1e-12;
    body = (
      <>
        <div className="tt-title">
          {c.ref} · {c.kindName}
          {c.label ? <span className="tt-tag">{c.label}</span> : null}
        </div>
        <div className="tt-row"><span>Value</span><b>{valueWithUnit(c)}</b></div>
        {c.nodes.length === 2 ? (
          <>
            <div className="tt-row"><span>Current</span><b>{fmt(cur.value, "A", 4)}</b></div>
            <div className="tt-dim">{label(cur.from)} → {label(cur.to)}{cur.value !== null && cur.value < 0 ? " (flows the other way)" : ""}</div>
            <div className="tt-row"><span>Voltage across</span><b>{fmt(nodeV(scene, c.nodes[0]) - nodeV(scene, c.nodes[1]), "V", 4)}</b></div>
            <div className="tt-row">
              <span>Power</span>
              <b>{fmt(c.power === null ? null : Math.abs(c.power), "W", 4)} {c.power === null ? "" : delivering ? "supplied" : "absorbed"}</b>
            </div>
          </>
        ) : (
          <div className="tt-dim">pins: {c.pins.map((p, i) => `${p}=${label(c.nodes[i])}`).join(", ")}</div>
        )}
      </>
    );
  }
  const flipX = x > window.innerWidth - 300;
  return (
    <div className="tooltip" style={{ left: flipX ? x - 270 : x + 18, top: Math.min(y + 14, window.innerHeight - 190) }}>
      {body}
    </div>
  );
}

function nodeV(scene: Scene, name: string) {
  return scene.nodes.find((n) => n.name === name)?.voltage ?? 0;
}

export function ResultsTable({ scene }: { scene: Scene }) {
  const labeled = scene.components.filter((c) => c.label && c.nodes.length === 2);
  const sources = scene.components.filter((c) => (c.kind === "V" || c.kind === "I") && c.power !== null);
  return (
    <div className="results">
      <h4>Node voltages</h4>
      <table>
        <tbody>
          {scene.nodes.filter((n) => !n.ground).map((n) => (
            <tr key={n.name}><td>{n.label}</td><td className="num">{fmt(n.voltage, "V", 4)}</td></tr>
          ))}
        </tbody>
      </table>
      {labeled.length > 0 && (
        <>
          <h4>Labeled currents</h4>
          <table>
            <tbody>
              {labeled.map((c) => {
                const cur = labeledCurrent(c);
                return (
                  <tr key={c.ref}><td>{c.label} <span className="dim">({c.ref})</span></td><td className="num">{fmt(cur.value, "A", 4)}</td></tr>
                );
              })}
            </tbody>
          </table>
        </>
      )}
      {sources.length > 0 && (
        <>
          <h4>Sources</h4>
          <table>
            <tbody>
              {sources.map((c) => (
                <tr key={c.ref}>
                  <td>{c.ref} <span className="dim">({valueWithUnit(c)})</span></td>
                  <td className="num">{fmt(Math.abs(c.power!), "W", 4)} <span className="dim">{c.power! < 0 ? "supplies" : "absorbs"}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      <p className="hint">Hover anything in the 3D view for its current, voltage and power.</p>
    </div>
  );
}

export function ErrorNote({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="error">{error}</div>;
}
