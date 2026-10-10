import { useCallback, useEffect, useRef, useState } from "react";
import type { ExampleSummary, Explained, Scene } from "../api";
import { api } from "../api";
import { ErrorNote, ResultsTable } from "./common";

export interface LoadedCircuit {
  scene: Scene;
  netlist: string;
  layout: object | null;
  labels: object | null;
  context: string;
  image: string | null;
  explained: Explained | null;
}

interface Props {
  examples: ExampleSummary[];
  loaded: LoadedCircuit | null;
  onLoad: (c: LoadedCircuit) => void;
  aiLeft: number | null;
  aiReady: boolean;
  onAiUsed: () => void;
}

export function ExplainPanel({ examples, loaded, onLoad, aiLeft, aiReady, onAiUsed }: Props) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => { setDraft(loaded?.netlist ?? ""); }, [loaded?.netlist]);

  const fromExplained = (e: Explained, image: string | null): LoadedCircuit => ({
    scene: e.scene, netlist: e.netlist, layout: e.layout, labels: e.labels,
    context: [e.summary, e.question].filter(Boolean).join(" Question: "),
    image, explained: e,
  });

  const readImage = useCallback(async (file: File) => {
    if (!file.type.startsWith("image/")) return setError("Please choose an image file.");
    setError(null);
    setBusy("Reading the circuit… this takes about 30 seconds.");
    const preview = URL.createObjectURL(file);
    try {
      const e = await api.extract(file, file.name || "screenshot.png");
      onLoad(fromExplained(e, preview));
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(null);
      onAiUsed();
    }
  }, [onLoad, onAiUsed]);

  // paste a screenshot straight from the clipboard
  useEffect(() => {
    const onPaste = (ev: ClipboardEvent) => {
      const item = Array.from(ev.clipboardData?.items ?? []).find((i) => i.type.startsWith("image/"));
      const file = item?.getAsFile();
      if (file) readImage(file);
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [readImage]);

  const loadExample = async (id: string) => {
    setError(null);
    setBusy("Loading example…");
    try {
      const e = await api.example(id);
      onLoad(fromExplained(e, e.image ?? null));
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  };

  const resimulate = async () => {
    if (!loaded) return;
    setError(null);
    try {
      const scene = await api.simulate(draft, loaded.layout, loaded.labels);
      onLoad({ ...loaded, scene, netlist: draft });
    } catch (err: any) {
      setError(err.message);
    }
  };

  const ex = loaded?.explained;
  return (
    <div className="panel-body">
      <section>
        <h3>Explain a circuit</h3>
        <p className="lede">
          Upload a screenshot of a DC circuit problem. It is read, solved with SPICE and rebuilt in 3D, so you can hover any
          part and ask questions about it.
        </p>
        <div
          className={`dropzone${!aiReady ? " disabled" : ""}`}
          onClick={() => aiReady && fileInput.current?.click()}
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            const f = e.dataTransfer.files[0];
            if (f && aiReady) readImage(f);
          }}
        >
          <div className="dz-icon">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 16V4M6 10l6-6 6 6M4 20h16" /></svg>
          </div>
          <div><b>Drop a screenshot</b>, paste with Ctrl+V, or click to upload</div>
          <div className="dim small">
            {aiReady ? `Uses AI · ${aiLeft ?? "?"} reads left today` : "AI is unavailable right now. Try the examples below."}
          </div>
          <input ref={fileInput} type="file" accept="image/*" hidden onChange={(e) => e.target.files?.[0] && readImage(e.target.files[0])} />
        </div>
        {busy && <div className="busy"><span className="spinner" /> {busy}</div>}
        <ErrorNote error={error} />
      </section>

      <section>
        <h4>Examples</h4>
        <div className="example-list">
          {examples.map((e) => (
            <button key={e.id} className="example" onClick={() => loadExample(e.id)}>
              <b>{e.title}</b>
            </button>
          ))}
        </div>
      </section>

      {loaded && ex && (
        <>
          <section>
            <h4>What I read</h4>
            {loaded.image && (
              <a href={loaded.image} target="_blank" rel="noreferrer">
                <img className="source-img" src={loaded.image} alt="original circuit" />
              </a>
            )}
            <p>{ex.summary}</p>
            {ex.question && <p className="question"><b>Question:</b> {ex.question}</p>}
            {ex.answerCheck && ex.answerCheck.length > 0 && (
              <div className="answer-check">
                {ex.answerCheck.map((a) => (
                  <div key={a.quantity} className={a.match ? "ok" : "bad"}>
                    {a.match ? "✓" : "✗"} {a.quantity}: image says {a.given}, simulation gives{" "}
                    {a.simulated === null ? "–" : Number(a.simulated.toPrecision(4))}
                  </div>
                ))}
                <div className="dim small">
                  {ex.answerCheck.every((a) => a.match)
                    ? "The answers printed in the image match the simulation, so the circuit was read correctly."
                    : "Mismatch: a part may have been misread. Check the netlist below."}
                </div>
              </div>
            )}
            {ex.answerKey && <p className="dim small"><b>Answer key:</b> {ex.answerKey}</p>}
            {ex.notes && ex.notes !== "none" && <p className="dim small"><b>Notes:</b> {ex.notes}</p>}
            {(ex.warnings ?? []).map((w) => <p key={w} className="warn small">{w}</p>)}
          </section>
          <section>
            <ResultsTable scene={loaded.scene} />
          </section>
          <section>
            <details>
              <summary>Netlist (edit to fix a misread part, then re-simulate)</summary>
              <textarea className="code" rows={10} value={draft} onChange={(e) => setDraft(e.target.value)} spellCheck={false} />
              <button className="btn" onClick={resimulate} disabled={draft === loaded.netlist}>Re-simulate (free)</button>
            </details>
          </section>
        </>
      )}
    </div>
  );
}
