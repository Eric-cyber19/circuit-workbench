import { useEffect, useState } from "react";
import { api } from "../api";

const LABELS: Record<string, string> = {
  rules: "Rules only (no AI)",
  llm_only: "AI only (no simulator)",
  llm_sim: "AI + simulation + verify",
  llm_spec_search: "AI spec + repair search",
  search: "Oracle search (upper bound)",
};
const ORDER = Object.keys(LABELS);

export function ResultsPanel() {
  const [rows, setRows] = useState<any[] | null>(null);
  useEffect(() => {
    api.results().then((r) => setRows(r.sort((a, b) => ORDER.indexOf(a.diagnoser) - ORDER.indexOf(b.diagnoser)))).catch(() => setRows([]));
  }, []);
  const pct = (r: any) => (r ? `${(100 * r.rate).toFixed(1)}%` : "–");
  return (
    <div className="panel-body">
      <section>
        <h3>Benchmark</h3>
        <p className="lede">
          315 cases from 15 circuits: 242 with a student-style fault injected (wrong value, unit typo, reversed part,
          swapped op-amp inputs, open pin, short, miswire) and 73 working circuits. Methods see only the netlist and a
          plain-English description; a hidden spec grades them.
        </p>
        {rows === null ? <div className="busy"><span className="spinner" /> loading…</div> : (
          <table className="bench">
            <thead>
              <tr><th>Method</th><th>Detect</th><th>False alarm</th><th>Fix passes</th></tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.diagnoser}>
                  <td>{LABELS[r.diagnoser] ?? r.diagnoser}</td>
                  <td className="num">{pct(r.summary.overall.detection)}</td>
                  <td className="num">{pct(r.summary.overall.false_alarm)}</td>
                  <td className="num">{pct(r.summary.overall.fix_pass)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <h4>What we learned</h4>
        <ul className="findings">
          <li>A frontier LLM (Claude Opus 5) solves single-fault textbook circuits ~99% of the time just by reading them.</li>
          <li>Simulation catches what reading misses: swapped op-amp inputs were missed by the LLM alone in 2 of 4 cases, and caught 4 of 4 with the simulator.</li>
          <li>The weak link is the LLM-written spec on dynamic circuits (the oscillator), where it caused both false alarms and rejected good fixes.</li>
          <li>Reading intent beats brute force at naming the faulty part: 96–98% vs 85% for repair search with the true spec.</li>
        </ul>
      </section>
    </div>
  );
}
