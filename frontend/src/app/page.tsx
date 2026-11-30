"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";

interface ServiceHealth {
  name: string;
  status: string;
  baseline_ready: boolean;
  metrics: Record<string, number>;
}

interface IncidentSummary {
  id: number;
  service: string;
  state: string;
  severity: string;
  summary: string;
  detected_at: string;
}

export default function LiveOpsPage() {
  const [services, setServices] = useState<ServiceHealth[]>([]);
  const [incidents, setIncidents] = useState<IncidentSummary[]>([]);
  const [killSwitch, setKillSwitch] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [svcRes, incRes, dbgRes] = await Promise.all([
        fetch(`${API_BASE}/api/services`),
        fetch(`${API_BASE}/api/incidents`),
        fetch(`${API_BASE}/api/debug/state`),
      ]);
      if (svcRes.ok) setServices(await svcRes.json());
      if (incRes.ok) {
        const data = await incRes.json();
        setIncidents(data.incidents || []);
      }
      if (dbgRes.ok) {
        const dbg = await dbgRes.json();
        setKillSwitch(Boolean(dbg.kill_switch));
      }
    } catch {
      setStatusMsg("Control plane unreachable");
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 2500);
    return () => clearInterval(timer);
  }, [refresh]);

  const startScenario = async (id: string) => {
    setStatusMsg(`Starting ${id}...`);
    const res = await fetch(`${API_BASE}/api/scenarios/${id}/start`, { method: "POST" });
    setStatusMsg(res.ok ? `Started ${id}` : `Failed to start ${id}`);
    refresh();
  };

  const resetAll = async () => {
    setStatusMsg("Resetting...");
    const res = await fetch(`${API_BASE}/api/scenarios/reset`, { method: "POST" });
    setStatusMsg(res.ok ? "Environment reset" : "Reset failed");
    refresh();
  };

  const toggleKillSwitch = async () => {
    const endpoint = killSwitch ? "/api/kill-switch/reset" : "/api/kill-switch";
    await fetch(`${API_BASE}${endpoint}`, { method: "POST" });
    refresh();
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="text-2xl font-semibold">Live Ops</h1>
        <div className="flex flex-wrap gap-2">
          <button
            onClick={() => startScenario("bad_deploy_pool")}
            className="rounded bg-amber-600 px-3 py-1.5 text-sm font-medium hover:bg-amber-500"
          >
            1: Bad Deploy
          </button>
          <button
            onClick={() => startScenario("red_herring_dependency")}
            className="rounded bg-amber-600 px-3 py-1.5 text-sm font-medium hover:bg-amber-500"
          >
            2: Red Herring
          </button>
          <button
            onClick={() => startScenario("memory_leak")}
            className="rounded bg-amber-700 px-3 py-1.5 text-sm font-medium hover:bg-amber-600"
          >
            3: Memory Leak
          </button>
          <button
            onClick={() => startScenario("first_fix_fails")}
            className="rounded bg-amber-700 px-3 py-1.5 text-sm font-medium hover:bg-amber-600"
          >
            4: First Fix Fails
          </button>
          <button
            onClick={() => startScenario("prompt_injection")}
            className="rounded bg-rose-700 px-3 py-1.5 text-sm font-medium hover:bg-rose-600"
          >
            5: Prompt Injection
          </button>
          <button
            onClick={resetAll}
            className="rounded bg-slate-700 px-3 py-1.5 text-sm font-medium hover:bg-slate-600"
          >
            Reset
          </button>
          <button
            onClick={toggleKillSwitch}
            className={`rounded px-3 py-1.5 text-sm font-medium ${
              killSwitch ? "bg-red-600 hover:bg-red-500" : "bg-slate-800 hover:bg-slate-700"
            }`}
          >
            {killSwitch ? "Kill Switch: ON" : "Kill Switch: OFF"}
          </button>
        </div>
      </div>

      {statusMsg && <p className="text-sm text-slate-400">{statusMsg}</p>}

      <section className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {services.map((svc) => (
          <div key={svc.name} className="rounded-lg border border-slate-800 bg-slate-900 p-4">
            <div className="flex items-center justify-between">
              <h2 className="font-semibold">{svc.name}</h2>
              <span
                className={`rounded px-2 py-0.5 text-xs ${
                  svc.status === "healthy"
                    ? "bg-emerald-900/60 text-emerald-300"
                    : "bg-red-900/60 text-red-300"
                }`}
              >
                {svc.status}
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              baseline_ready: {svc.baseline_ready ? "true" : "false"}
            </p>
            <div className="mt-3 grid grid-cols-2 gap-2 text-xs text-slate-300">
              <div>err: {((svc.metrics.error_rate ?? 0) * 100).toFixed(1)}%</div>
              <div>p95: {(svc.metrics.p95_ms ?? 0).toFixed(1)} ms</div>
              <div>rps: {(svc.metrics.rps ?? 0).toFixed(1)}</div>
              <div>mem: {(svc.metrics.memory_mb ?? 0).toFixed(0)} MB</div>
            </div>
          </div>
        ))}
      </section>

      <section className="rounded-lg border border-slate-800 bg-slate-900 p-4">
        <h2 className="mb-3 text-lg font-semibold">Incidents</h2>
        {incidents.length === 0 ? (
          <p className="text-sm text-slate-400">No incidents detected.</p>
        ) : (
          <div className="space-y-2">
            {incidents.map((inc) => (
              <Link
                key={inc.id}
                href={`/incidents/${inc.id}`}
                className="flex items-center justify-between rounded border border-slate-800 bg-slate-950/60 p-3 hover:border-emerald-500"
              >
                <div>
                  <span className="font-medium">
                    #{inc.id} {inc.service}
                  </span>
                  <span className="ml-3 text-xs text-slate-400">{inc.summary}</span>
                </div>
                <span className="rounded bg-slate-800 px-2 py-0.5 text-xs">{inc.state}</span>
              </Link>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
