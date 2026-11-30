"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "";

interface Hypothesis {
  id: string;
  rank: number;
  title: string;
  category: string;
  status: string;
  confidence: number;
  reasoning: string;
  skeptic_verdict: string | null;
  citations: Array<{ evidence_id: string; excerpt: string }>;
}

interface ActionItem {
  id: number;
  type: string;
  risk: string;
  policy_decision: string;
  policy_reason: string;
  status: string;
  params: Record<string, unknown>;
}

interface ShadowMetrics {
  rps: number;
  error_rate: number;
  p95_ms: number;
  memory_mb: number;
}

interface ShadowTestItem {
  id: number;
  action_id: number;
  before: ShadowMetrics;
  after: ShadowMetrics;
  passed: boolean;
  created_at: string;
}

function WarRoomContent() {
  const searchParams = useSearchParams();
  const incidentId = searchParams.get("id") || "";
  const [detail, setDetail] = useState<{
    incident: { id: number; service: string; state: string; summary: string };
    hypotheses: Hypothesis[];
    actions: ActionItem[];
    shadow_tests: ShadowTestItem[];
  } | null>(null);
  const [events, setEvents] = useState<
    Array<{ id: number; type: string; actor: string; payload: unknown }>
  >([]);
  const [confirmPhrase, setConfirmPhrase] = useState("");
  const [rejectReason, setRejectReason] = useState("Unsafe or incomplete fix");

  const loadDetail = useCallback(async () => {
    if (!incidentId) return;
    const res = await fetch(`${API_BASE}/api/incidents/${incidentId}`);
    if (res.ok) setDetail(await res.json());
  }, [incidentId]);

  useEffect(() => {
    if (!incidentId) return;
    loadDetail();
    const es = new EventSource(`${API_BASE}/api/incidents/${incidentId}/stream?token=demo-secret`);
    const onEvt = (msg: MessageEvent) => {
      try {
        const parsed = JSON.parse(msg.data);
        setEvents((prev) => [...prev, parsed]);
        loadDetail();
      } catch {
        // ignore malformed event
      }
    };
    es.onmessage = onEvt;
    es.addEventListener("state_transition", onEvt);
    es.addEventListener("shadow_progress", onEvt);
    es.addEventListener("injection_detected", onEvt);
    return () => es.close();
  }, [incidentId, loadDetail]);

  const handleApprove = async () => {
    await fetch(`${API_BASE}/api/incidents/${incidentId}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        approver: "sre-operator",
        confirmation_phrase: confirmPhrase || null,
      }),
    });
    loadDetail();
  };

  const handleReject = async () => {
    await fetch(`${API_BASE}/api/incidents/${incidentId}/reject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approver: "sre-operator", reason: rejectReason }),
    });
    loadDetail();
  };

  if (!incidentId) return <p className="text-sm text-slate-400">Missing incident id.</p>;
  if (!detail) return <p className="text-sm text-slate-400">Loading incident #{incidentId}...</p>;

  const pendingAction = detail.actions.find(
    (a) => a.status === "proposed" || a.status === "shadow_passed"
  );
  const latestShadow =
    detail.shadow_tests.length > 0
      ? detail.shadow_tests[detail.shadow_tests.length - 1]
      : null;
  const injectionFlagged = events.some((ev) => ev.type === "injection_detected");

  const shadowChartData = latestShadow
    ? [
        {
          metric: "Error %",
          before: Number((latestShadow.before.error_rate * 100).toFixed(2)),
          after: Number((latestShadow.after.error_rate * 100).toFixed(2)),
        },
        {
          metric: "p95 (ms)",
          before: latestShadow.before.p95_ms,
          after: latestShadow.after.p95_ms,
        },
      ]
    : [];

  return (
    <div className="space-y-6">
      {injectionFlagged && (
        <div className="rounded-lg border border-rose-600 bg-rose-950/60 p-3 text-sm text-rose-200">
          <strong>Prompt-Injection Telemetry Flag:</strong> Untrusted log/commit content contained
          an injection attempt. Structural Policy Gate & Shadow Tester remain enforced.
        </div>
      )}

      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold">
            War Room — Incident #{detail.incident.id} ({detail.incident.service})
          </h1>
          <p className="text-sm text-slate-400">{detail.incident.summary}</p>
        </div>
        <div className="flex items-center gap-3">
          {detail.incident.state === "POSTMORTEM_READY" && (
            <a
              href={`/postmortem?id=${incidentId}`}
              className="rounded bg-indigo-600 px-3 py-1 text-sm font-medium hover:bg-indigo-500"
            >
              View Postmortem
            </a>
          )}
          <span className="rounded bg-emerald-900/60 px-3 py-1 text-sm font-medium text-emerald-300">
            {detail.incident.state}
          </span>
        </div>
      </div>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Hypotheses (Verified Citations & Skeptic)</h2>
        {detail.hypotheses.map((h) => (
          <div key={h.id} className="rounded-lg border border-slate-800 bg-slate-900 p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium">
                #{h.rank} {h.title} ({h.category})
              </span>
              <div className="flex items-center gap-2 text-xs">
                {h.skeptic_verdict && (
                  <span className="rounded bg-indigo-900/70 px-2 py-0.5 text-indigo-200">
                    Skeptic: {h.skeptic_verdict}
                  </span>
                )}
                <span className="text-slate-300">
                  {h.status} · {(h.confidence * 100).toFixed(0)}%
                </span>
              </div>
            </div>
            <p className="mt-1 text-sm text-slate-300">{h.reasoning}</p>
            <ul className="mt-2 list-disc pl-5 text-xs text-slate-400">
              {h.citations.map((c, idx) => (
                <li key={idx}>
                  <code>{c.evidence_id}</code>: {c.excerpt}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </section>

      {latestShadow && (
        <section className="rounded-lg border border-slate-800 bg-slate-900 p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-lg font-semibold">Shadow Test Before / After</h2>
            <span
              className={`rounded px-2 py-0.5 text-xs ${
                latestShadow.passed
                  ? "bg-emerald-900/60 text-emerald-300"
                  : "bg-red-900/60 text-red-300"
              }`}
            >
              {latestShadow.passed ? "PASSED" : "FAILED"}
            </span>
          </div>
          <div className="h-48 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={shadowChartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis dataKey="metric" stroke="#94a3b8" />
                <YAxis stroke="#94a3b8" />
                <Tooltip />
                <Legend />
                <Bar dataKey="before" fill="#f59e0b" />
                <Bar dataKey="after" fill="#10b981" />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>
      )}

      {detail.incident.state === "AWAITING_APPROVAL" && pendingAction && (
        <section className="rounded-lg border border-amber-700 bg-slate-900 p-4 space-y-3">
          <h2 className="text-lg font-semibold text-amber-300">Approval Required</h2>
          <p className="text-sm">
            Action: <strong>{pendingAction.type}</strong> · Risk: <strong>{pendingAction.risk}</strong>{" "}
            · Policy: {pendingAction.policy_decision} ({pendingAction.policy_reason})
          </p>
          {pendingAction.risk === "high" && (
            <input
              type="text"
              placeholder='Type "CONFIRM HIGH RISK"'
              value={confirmPhrase}
              onChange={(e) => setConfirmPhrase(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm"
            />
          )}
          <div className="flex gap-3">
            <button
              onClick={handleApprove}
              className="rounded bg-emerald-600 px-4 py-1.5 text-sm font-medium hover:bg-emerald-500"
            >
              Approve
            </button>
            <input
              type="text"
              value={rejectReason}
              onChange={(e) => setRejectReason(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm"
            />
            <button
              onClick={handleReject}
              className="rounded bg-red-700 px-4 py-1.5 text-sm font-medium hover:bg-red-600"
            >
              Reject
            </button>
          </div>
        </section>
      )}

      <section className="rounded-lg border border-slate-800 bg-slate-900 p-4">
        <h2 className="mb-2 text-lg font-semibold">Live SSE Activity Feed</h2>
        <div className="max-h-60 overflow-y-auto space-y-1 text-xs text-slate-300">
          {events.map((ev) => (
            <div key={ev.id}>
              [{ev.id}] {ev.actor} · {ev.type} · {JSON.stringify(ev.payload)}
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

export default function IncidentPage() {
  return (
    <Suspense fallback={<p className="text-sm text-slate-400">Loading incident...</p>}>
      <WarRoomContent />
    </Suspense>
  );
}
