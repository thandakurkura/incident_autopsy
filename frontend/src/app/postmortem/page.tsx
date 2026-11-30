"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "";

function PostmortemContent() {
  const searchParams = useSearchParams();
  const incidentId = searchParams.get("id") || "";
  const [markdown, setMarkdown] = useState<string>("");
  const [status, setStatus] = useState<string>("Loading postmortem...");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!incidentId) {
      setStatus("Missing incident id.");
      return;
    }
    fetch(`${API_BASE}/api/incidents/${incidentId}/postmortem`)
      .then(async (res) => {
        if (!res.ok) {
          setStatus("Postmortem not ready yet.");
          return;
        }
        const data = await res.json();
        setMarkdown(data.markdown || "");
        setStatus("");
      })
      .catch(() => setStatus("Failed to load postmortem."));
  }, [incidentId]);

  const copyMarkdown = async () => {
    if (!markdown) return;
    await navigator.clipboard.writeText(markdown);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const downloadMarkdown = () => {
    if (!markdown) return;
    const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `postmortem-incident-${incidentId}.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-semibold">Postmortem — Incident #{incidentId}</h1>
        <div className="flex gap-2">
          <button
            onClick={copyMarkdown}
            disabled={!markdown}
            className="rounded bg-slate-700 px-3 py-1.5 text-sm font-medium hover:bg-slate-600 disabled:opacity-50"
          >
            {copied ? "Copied!" : "Copy Markdown"}
          </button>
          <button
            onClick={downloadMarkdown}
            disabled={!markdown}
            className="rounded bg-emerald-600 px-3 py-1.5 text-sm font-medium hover:bg-emerald-500 disabled:opacity-50"
          >
            Download .md
          </button>
        </div>
      </div>

      {status && <p className="text-sm text-slate-400">{status}</p>}

      {markdown && (
        <article className="prose prose-invert max-w-none rounded-lg border border-slate-800 bg-slate-900 p-6">
          <ReactMarkdown>{markdown}</ReactMarkdown>
        </article>
      )}
    </div>
  );
}

export default function PostmortemPage() {
  return (
    <Suspense fallback={<p className="text-sm text-slate-400">Loading postmortem...</p>}>
      <PostmortemContent />
    </Suspense>
  );
}
