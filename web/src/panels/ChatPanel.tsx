import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { Markdown } from "./Markdown";
import type { LoadedCircuit } from "./ExplainPanel";

interface Msg { role: "user" | "assistant"; content: string }

const STARTERS = ["Walk me through the method", "Which part dissipates the most power?", "What if the first source doubled?"];

export function ChatPanel({ circuit, aiLeft, aiReady, onAiUsed }: {
  circuit: LoadedCircuit | null; aiLeft: number | null; aiReady: boolean; onAiUsed: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"tutor" | "direct">("tutor");
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);

  // a new circuit starts a new conversation
  useEffect(() => { setMsgs([]); }, [circuit?.netlist]);
  // braces matter: Chrome now returns a Promise from scrollIntoView, and React would
  // treat a returned value as the effect cleanup and crash calling it
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs, busy]);

  if (!circuit) return null;

  const send = async (text: string) => {
    const q = text.trim();
    if (!q || busy) return;
    const history = msgs;
    setMsgs([...history, { role: "user", content: q }]);
    setInput("");
    setBusy(true);
    try {
      const r = await api.chat({
        netlist: circuit.netlist, question: q, history, layout: circuit.layout, labels: circuit.labels,
        context: circuit.context, mode,
      });
      setMsgs((m) => [...m, { role: "assistant", content: r.answer }]);
    } catch (err: any) {
      setMsgs((m) => [...m, { role: "assistant", content: `⚠ ${err.message}` }]);
    } finally {
      setBusy(false);
      onAiUsed();
    }
  };

  if (!open) {
    return (
      <button className="chat-fab" onClick={() => setOpen(true)}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a8 8 0 0 1-11.6 7.1L3 21l1.9-6.4A8 8 0 1 1 21 12z" /></svg>
        Ask about this circuit
      </button>
    );
  }
  return (
    <div className="chat">
      <div className="chat-head">
        <b>Ask about this circuit</b>
        <div className="seg">
          <button className={mode === "tutor" ? "on" : ""} onClick={() => setMode("tutor")} title="Explains the method and gives hints first">Tutor</button>
          <button className={mode === "direct" ? "on" : ""} onClick={() => setMode("direct")} title="Answers straight away">Direct</button>
        </div>
        <button className="icon" onClick={() => setOpen(false)} aria-label="Close">✕</button>
      </div>
      <div className="chat-log">
        {msgs.length === 0 && (
          <div className="chat-empty">
            <p className="dim small">The assistant sees the simulated voltages and currents and can re-simulate what-if changes.</p>
            {STARTERS.map((s) => <button key={s} className="starter" onClick={() => send(s)} disabled={!aiReady}>{s}</button>)}
          </div>
        )}
        {msgs.map((m, i) => (
          <div key={i} className={`msg ${m.role}`}>{m.role === "assistant" ? <Markdown text={m.content} /> : m.content}</div>
        ))}
        {busy && <div className="msg assistant"><span className="spinner" /> thinking…</div>}
        <div ref={bottom} />
      </div>
      <form className="chat-input" onSubmit={(e) => { e.preventDefault(); send(input); }}>
        <input value={input} onChange={(e) => setInput(e.target.value)} disabled={!aiReady || busy}
          placeholder={aiReady ? "e.g. Why is V3 lower than V2?" : "AI is unavailable right now"} maxLength={1500} />
        <button className="btn primary" disabled={!aiReady || busy || !input.trim()}>Send</button>
      </form>
      <div className="chat-foot dim small">{aiReady ? `${aiLeft ?? "?"} questions left today` : ""}</div>
    </div>
  );
}
