"use client";

import { useCallback, useEffect, useState } from "react";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";

interface SummaryRow {
  runs: number;
  top1_accuracy: number;
  top3_accuracy: number;
  acceptable_action_rate: number;
  exact_action_rate: number;
  avg_latency_ms: number;
  total_citation_failures: number;
}

export default function EvalPage() {
  const [summary, setSummary] = useState<Record<string, SummaryRow>>({});
  const [running, setRunning] = useState(false);

  const loadResults = useCallback(async () => {
    const res = await fetch(`${API_BASE}/api/eval/results`);
    if (res.ok) {
      const data = await res.json();
      setSummary(data.summary || {});
    }
  }, []);

  useEffect(() => {
    loadResults();
  }, [loadResults]);

  const triggerEval = async () => {
    setRunning(true);
    await fetch(`${API_BASE}/api/eval/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ runs: 3, scenarios: ["all"] }),
    });
    setTimeout(() => {
      setRunning(false);
      loadResults();
    }, 2000);
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold">Evaluation Harness</h1>
          <p className="text-xs text-slate-400">
            All metrics apply strictly to our simulated scenarios (Agent vs. Bounded Baseline).
          </p>
        </div>
        <button
          onClick={triggerEval}
          disabled={running}
          className="rounded bg-emerald-600 px-4 py-1.5 text-sm font-medium hover:bg-emerald-500 disabled:opacity-50"
        >
          {running ? "Running Eval..." : "Run Eval (3x All)"}
        </button>
      </div>

      <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-900">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-slate-800 text-slate-300">
            <tr>
              <th className="p-3">Mode</th>
              <th className="p-3">Runs</th>
              <th className="p-3">Top-1 Acc</th>
              <th className="p-3">Top-3 Acc</th>
              <th className="p-3">Acceptable Action</th>
              <th className="p-3">Exact Action</th>
              <th className="p-3">Avg Latency (ms)</th>
              <th className="p-3">Citation Failures</th>
            </tr>
          </thead>
          <tbody>
            {["agent", "baseline"].map((mode) => {
              const row = summary[mode];
              if (!row) return null;
              return (
                <tr key={mode} className="border-b border-slate-800/60">
                  <td className="p-3 font-semibold capitalize">{mode}</td>
                  <td className="p-3">{row.runs}</td>
                  <td className="p-3">{(row.top1_accuracy * 100).toFixed(1)}%</td>
                  <td className="p-3">{(row.top3_accuracy * 100).toFixed(1)}%</td>
                  <td className="p-3">{(row.acceptable_action_rate * 100).toFixed(1)}%</td>
                  <td className="p-3">{(row.exact_action_rate * 100).toFixed(1)}%</td>
                  <td className="p-3">{row.avg_latency_ms.toFixed(1)}</td>
                  <td className="p-3">{row.total_citation_failures}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
