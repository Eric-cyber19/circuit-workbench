import { useState } from "react";
import type { DebugResult, ExampleSummary, Scene } from "../api";
import { api } from "../api";
import { ErrorNote } from "./common";

interface Props {
  examples: ExampleSummary[];
  result: DebugResult | null;
  onScene: (scene: Scene, netlist: string, description: string) => void;
  onResult: (r: DebugResult, netlist: string, description: string) => void;
  mix: number;
  setMix: (m: number) => void;
  aiLeft: number | null;
  aiReady: boolean;
  onAiUsed: () => void;
}

export function DebugPanel({ examples, result, onScene, onResult, mix, setMix, aiLeft, aiReady, onAiUsed }: Props) {
  const [netlist, setNetlist] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadExample = async (id: string) => {
    if (!id) return;
    setError(null);
    try {
      const e = await api.example(id);
      setNetlist(e.netlist);
      setDescription(e.description);
      onScene(e.scene, e.netlist, e.description);
    } catch (err: any) {
      setError(err.message);
    }
  };

  const preview = async () => {
    setError(null);
    try {
      onScene(await api.simulate(netlist), netlist, description);
    } catch (err: any) {
      setError(err.message);
    }
  };

  const run = async () => {
    setError(null);
    setBusy("Compiling your intent into checks, simulating, diagnosing… (up to a minute)");
    try {
      const r = await api.debug(netlist, description);
      onResult(r, netlist, description);
      setMix(0);
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(null);
      onAiUsed();
    }
  };

  return (
    <div className="panel-body">
      <section>
        <h3>Debug a circuit</h3>
        <p className="lede">
          Describe what the circuit should do. The AI turns that into checks, simulates, finds the faulty part and proposes a
          fix that is verified in simulation.
        </p>
        <label className="field">
          <span>Start from an example (try breaking it)</span>
          <select defaultValue="" onChange={(e) => loadExample(e.target.value)}>
            <option value="">Choose an example…</option>
            {examples.map((e) => <option key={e.id} value={e.id}>{e.title}</option>)}
          </select>
        </label>
        <label className="field">
          <span>SPICE netlist</span>
          <textarea className="code" rows={9} value={netlist} onChange={(e) => setNetlist(e.target.value)} spellCheck={false}
            placeholder={"* my circuit\nV1 in 0 DC 9\nR1 in out 12k\nR2 out 0 6.8k\n.end"} />
        </label>
        <label className="field">
          <span>What should it do?</span>
          <textarea rows={3} value={description} onChange={(e) => setDescription(e.target.value)}
            placeholder="Divide a 9 V battery down to about 3.3 V" />
        </label>
        <div className="row">
          <button className="btn ghost" onClick={preview} disabled={!netlist.trim()}>Show in 3D (free)</button>
          <button className="btn primary" onClick={run} disabled={!aiReady || !netlist.trim() || !description.trim() || !!busy}>
            Debug it
          </button>
        </div>
        <div className="dim small">{aiReady ? `Uses AI · ${aiLeft ?? "?"} debug runs left today` : "AI is unavailable right now."}</div>
        {busy && <div className="busy"><span className="spinner" /> {busy}</div>}
        <ErrorNote error={error} />
      </section>

      {result && (
        <>
          <section>
            <div className={`verdict ${result.faulty ? "bad" : "ok"}`}>
              {result.faulty ? "Fault found" : "Circuit does what you described"}
            </div>
            {result.designNotes && <p className="dim small">{result.designNotes}</p>}
            <h4>Checks</h4>
            <ul className="checks">
              {result.checks.map((c, i) => (
                <li key={i} className={c.passed ? "ok" : "bad"}>{c.passed ? "✓" : "✗"} {c.message}</li>
              ))}
            </ul>
            {result.explanation && <p>{result.explanation}</p>}
            {result.suspects.length > 0 && (
              <p><b>Most likely culprit{result.suspects.length > 1 ? "s" : ""}:</b> {result.suspects.join(", ")} <span className="dim">(glowing red)</span></p>
            )}
          </section>
          {result.fix.length > 0 && (
            <section>
              <h4>
                Proposed fix{" "}
                <span className={`badge ${result.fixVerified ? "ok" : "warn"}`}>
                  {result.fixVerified ? "verified in simulation" : "not verified"}
                </span>
              </h4>
              <ul>{result.fix.map((f) => <li key={f}>{f}</li>)}</ul>
              {result.fixedScene && (
                <label className="field">
                  <span>Before ↔ after (watch the voltage landscape change)</span>
                  <input type="range" min={0} max={1} step={0.01} value={mix} onChange={(e) => setMix(parseFloat(e.target.value))} />
                  <div className="row small dim"><span>broken</span><span style={{ marginLeft: "auto" }}>fixed</span></div>
                </label>
              )}
              {result.fixedChecks && (
                <ul className="checks">
                  {result.fixedChecks.map((c, i) => (
                    <li key={i} className={c.passed ? "ok" : "bad"}>{c.passed ? "✓" : "✗"} after fix: {c.message}</li>
                  ))}
                </ul>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}
