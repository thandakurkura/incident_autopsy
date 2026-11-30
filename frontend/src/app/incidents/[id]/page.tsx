"use client";

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";

interface Hypothesis {
  id: string;
  rank: number;
  title: string;
  category: string;
  status: string;
  confidence: number;
  reasoning: string;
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

export default function WarRoomPage() {
  const params = useParams<{ id: string }>();
  const incidentId = params.id;
  const [detail, setDetail] = useState<{
    incident: { id: number; service: string; state: string; summary: string };
    hypotheses: Hypothesis[];
    actions: ActionItem[];
  } | null>(null);
  const [events, setEvents] = useState<Array<{ id: number; type: string; actor: string; payload: unknown }>>([]);
  const [confirmPhrase, setConfirmPhrase] = useState("");
  const [rejectReason, setRejectReason] = useState("Unsafe or incomplete fix");

  const loadDetail = useCallback(async () => {
    const res = await fetch(`${API_BASE}/api/incidents/${incidentId}`);
    if (res.ok) setDetail(await res.json());
  }, [incidentId]);

  useEffect(() => {
    loadDetail();
    const es = new EventSource(`${API_BASE}/api/incidents/${incidentId}/stream?token=demo-secret`);
    es.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data);
        setEvents((prev) => [...prev, parsed]);
        loadDetail();
      } catch {
        // ignore malformed event
      }
    };
    es.addEventListener("state_transition", (msg) => {
      try {
        const parsed = JSON.parse((msg as MessageEvent).data);
        setEvents((prev) => [...prev, parsed]);
        loadDetail();
      } catch {
        // ignore
      }
    });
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

  if (!detail) return <p className="text-sm text-slate-400">Loading incident #{incidentId}...</p>;

  const pendingAction = detail.actions.find(
    (a) => a.status === "proposed" || a.status === "shadow_passed"
  );

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold">
            War Room — Incident #{detail.incident.id} ({detail.incident.service})
          </h1>
          <p className="text-sm text-slate-400">{detail.incident.summary}</p>
        </div>
        <span className="rounded bg-emerald-900/60 px-3 py-1 text-sm font-medium text-emerald-300">
          {detail.incident.state}
        </span>
      </div>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Hypotheses (Verified Citations)</h2>
        {detail.hypotheses.map((h) => (
          <div key={h.id} className="rounded-lg border border-slate-800 bg-slate-900 p-4">
            <div className="flex items-center justify-between">
              <span className="font-medium">
                #{h.rank} {h.title} ({h.category})
              </span>
              <span className="text-xs text-slate-300">
                {h.status} · {(h.confidence * 100).toFixed(0)}%
              </span>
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
