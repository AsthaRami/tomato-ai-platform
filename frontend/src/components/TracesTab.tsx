"use client";

import { useEffect, useState } from "react";
import {
  AlertCircle,
  Download,
  GitFork,
  Search,
  ShieldCheck,
  ShieldOff,
  Wrench,
  X,
  Zap,
} from "lucide-react";
import { fetchTraces } from "@/lib/api";
import type { TeamRecord, TraceRecord } from "@/lib/types";

interface TracesTabProps {
  teams: TeamRecord[];
  highlightedTraceId: string | null;
  onClearHighlight: () => void;
  refreshToken: number;
}

export function TracesTab({
  teams,
  highlightedTraceId,
  onClearHighlight,
  refreshToken,
}: TracesTabProps) {
  const [traces, setTraces] = useState<TraceRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [teamFilter, setTeamFilter] = useState("");
  const [providerFilter, setProviderFilter] = useState("");
  const [searchId, setSearchId] = useState("");
  const [selected, setSelected] = useState<TraceRecord | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (highlightedTraceId) {
      setSearchId(highlightedTraceId);
    }
  }, [highlightedTraceId]);

  useEffect(() => {
    let active = true;
    async function load() {
      // Only show initial loading message when table is currently empty (prevents flicker on live polling)
      setLoading((prev) => (traces.length === 0 ? true : prev));
      try {
        const res = await fetchTraces({
          limit: 50,
          team_id: teamFilter || undefined,
          provider: providerFilter || undefined,
          request_id: searchId.trim() || undefined,
        });
        if (!active) return;
        setTraces(res.items);
        setTotal(res.total);
        if (highlightedTraceId) {
          const match = res.items.find((t) => t.request_id === highlightedTraceId);
          if (match) setSelected(match);
        }
      } catch {
        // leave current list on transient fetch error
      } finally {
        if (active) setLoading(false);
      }
    }
    load();
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [teamFilter, providerFilter, searchId, highlightedTraceId, refreshToken]);

  function handleExportCsv() {
    if (traces.length === 0) return;
    const headers = [
      "request_id",
      "created_at",
      "team_name",
      "provider",
      "model_used",
      "model_requested",
      "tokens_in",
      "tokens_out",
      "total_tokens",
      "cost_inr",
      "latency_ms",
      "cache_hit",
      "fallback_used",
      "fallback_from",
      "pii_redacted_count",
      "guardrail_blocked",
      "has_tools",
      "prompt_version",
      "status_code",
      "error_message",
    ];
    const escapeCell = (val: unknown) => {
      const str = val === null || val === undefined ? "" : String(val);
      return `"${str.replace(/"/g, '""')}"`;
    };
    const rows = traces.map((tr) =>
      [
        tr.request_id,
        tr.created_at,
        tr.team_name,
        tr.provider,
        tr.model_used,
        tr.model_requested,
        tr.tokens_in,
        tr.tokens_out,
        tr.total_tokens,
        tr.cost_inr,
        tr.latency_ms,
        tr.cache_hit,
        tr.fallback_used,
        tr.fallback_from,
        tr.pii_redacted_count,
        tr.guardrail_blocked,
        tr.has_tools,
        tr.prompt_version,
        tr.status_code,
        tr.error_message,
      ]
        .map(escapeCell)
        .join(",")
    );
    const csv = [headers.join(","), ...rows].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    const stamp = new Date().toISOString().slice(0, 10);
    link.href = url;
    link.setAttribute("download", `tomato-traces-${stamp}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
            Async Traces Explorer (M7)
          </h2>
          <p className="text-sm text-slate-500 dark:text-slate-400">
            {total.toLocaleString()} persisted traces · PII masked before storage
          </p>
        </div>

        {/* Filters & Export */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-400" />
            <input
              className="input-field w-48 py-1.5 pl-8 font-mono text-xs"
              placeholder="Filter request_id..."
              value={searchId}
              onChange={(e) => {
                setSearchId(e.target.value);
                if (highlightedTraceId && e.target.value !== highlightedTraceId) {
                  onClearHighlight();
                }
              }}
            />
          </div>
          <select
            className="input-field w-40 py-1.5 text-xs"
            value={teamFilter}
            onChange={(e) => setTeamFilter(e.target.value)}
          >
            <option value="">All Teams</option>
            {teams.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
          <select
            className="input-field w-32 py-1.5 text-xs"
            value={providerFilter}
            onChange={(e) => setProviderFilter(e.target.value)}
          >
            <option value="">All Providers</option>
            <option value="gemini">gemini</option>
            <option value="groq">groq</option>
          </select>
          {(searchId || teamFilter || providerFilter) && (
            <button
              className="btn-secondary py-1.5 text-xs"
              onClick={() => {
                setSearchId("");
                setTeamFilter("");
                setProviderFilter("");
                onClearHighlight();
              }}
            >
              Clear
            </button>
          )}
          <button
            type="button"
            className="btn-secondary py-1.5 text-xs"
            disabled={traces.length === 0}
            onClick={handleExportCsv}
            title="Download currently displayed traces as CSV"
          >
            <Download className="h-3.5 w-3.5" />
            Export CSV
          </button>
        </div>
      </div>

      {/* Table */}
      <div className="card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 uppercase tracking-wider text-slate-500 dark:bg-slate-900/60 dark:text-slate-400">
              <tr>
                <th className="px-4 py-3">Time</th>
                <th className="px-4 py-3">Request / Team</th>
                <th className="px-4 py-3">Provider / Model</th>
                <th className="px-4 py-3 text-right">Tokens</th>
                <th className="px-4 py-3 text-right">Cost (₹)</th>
                <th className="px-4 py-3 text-right">Latency</th>
                <th className="px-4 py-3">Signals</th>
                <th className="px-4 py-3 text-right">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800/70">
              {traces.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-10 text-center text-sm text-slate-400">
                    {loading
                      ? "Loading traces..."
                      : "No traces yet. Send a request via /v1/chat/completions or try the Refund Agent Demo tab!"}
                  </td>
                </tr>
              ) : (
                traces.map((tr) => {
                  const isHighlighted = tr.request_id === highlightedTraceId;
                  return (
                    <tr
                      key={tr.id}
                      onClick={() => setSelected(tr)}
                      className={`cursor-pointer transition hover:bg-slate-50 dark:hover:bg-slate-800/40 ${
                        isHighlighted ? "bg-tomato-50/70 dark:bg-tomato-500/10" : ""
                      }`}
                    >
                      <td className="whitespace-nowrap px-4 py-3 font-mono text-[11px] text-slate-500">
                        {tr.created_at
                          ? new Date(tr.created_at).toLocaleTimeString([], {
                              hour: "2-digit",
                              minute: "2-digit",
                              second: "2-digit",
                            })
                          : "—"}
                      </td>
                      <td className="px-4 py-3">
                        <p className="font-mono text-[11px] font-medium text-slate-900 dark:text-slate-100">
                          {tr.request_id.slice(0, 18)}
                        </p>
                        <p className="text-[11px] text-slate-400">{tr.team_name}</p>
                      </td>
                      <td className="px-4 py-3">
                        <p className="font-mono font-medium capitalize text-slate-800 dark:text-slate-200">
                          {tr.provider || "—"}
                        </p>
                        <p className="font-mono text-[11px] text-slate-400">
                          {tr.model_used || tr.model_requested}
                        </p>
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-right font-mono text-slate-600 dark:text-slate-300">
                        {tr.tokens_in} / {tr.tokens_out}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-right font-mono font-medium">
                        ₹{tr.cost_inr.toFixed(6)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-right font-mono">
                        {tr.latency_ms.toFixed(0)}ms
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap gap-1">
                          {tr.cache_hit && (
                            <span className="badge bg-amber-500/15 text-amber-700 dark:text-amber-300">
                              <Zap className="h-3 w-3" />
                              HIT
                            </span>
                          )}
                          {tr.fallback_used && (
                            <span className="badge bg-purple-500/15 text-purple-700 dark:text-purple-300">
                              <GitFork className="h-3 w-3" />
                              fallback
                            </span>
                          )}
                          {tr.has_tools && (
                            <span className="badge bg-blue-500/15 text-blue-700 dark:text-blue-300">
                              <Wrench className="h-3 w-3" />
                              tools
                            </span>
                          )}
                          {tr.pii_redacted_count > 0 && (
                            <span className="badge bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
                              <ShieldCheck className="h-3 w-3" />
                              {tr.pii_redacted_count} PII
                            </span>
                          )}
                          {tr.guardrail_blocked && (
                            <span className="badge bg-rose-500/15 text-rose-700 dark:text-rose-300">
                              <ShieldOff className="h-3 w-3" />
                              blocked
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-4 py-3 text-right">
                        <span
                          className={`badge font-mono ${
                            tr.status_code < 400
                              ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
                              : "bg-rose-500/15 text-rose-600 dark:text-rose-300"
                          }`}
                        >
                          {tr.status_code}
                        </span>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Trace Detail Modal / Drawer */}
      {selected && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-black/40 backdrop-blur-[2px]"
          onClick={() => setSelected(null)}
        >
          <div
            className="h-full w-full max-w-xl overflow-y-auto border-l border-slate-200 bg-white p-6 shadow-2xl dark:border-slate-800 dark:bg-[#11151C]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-4 border-b border-slate-200 pb-4 dark:border-slate-800">
              <div>
                <p className="font-mono text-xs text-tomato-500">TRACE DETAIL</p>
                <h3 className="mt-1 break-all font-mono text-sm font-semibold">
                  {selected.request_id}
                </h3>
              </div>
              <button
                onClick={() => setSelected(null)}
                className="rounded-lg p-1.5 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="mt-4 grid grid-cols-2 gap-3 text-xs">
              {[
                ["Team", selected.team_name],
                ["Key Prefix", selected.api_key_prefix || "—"],
                ["Provider", selected.provider || "—"],
                ["Model Used", selected.model_used || selected.model_requested],
                ["Routing Strategy", selected.routing_strategy || "—"],
                ["Prompt Version", selected.prompt_version || "—"],
                ["Tokens (In / Out)", `${selected.tokens_in} / ${selected.tokens_out}`],
                ["Cost (INR)", `₹${selected.cost_inr.toFixed(6)}`],
                ["Latency", `${selected.latency_ms.toFixed(1)} ms`],
                ["PII Redacted", String(selected.pii_redacted_count)],
                ["Cache Hit", selected.cache_hit ? "YES" : "NO"],
                ["Fallback Used", selected.fallback_used ? `YES (from ${selected.fallback_from})` : "NO"],
              ].map(([k, v]) => (
                <div
                  key={k}
                  className="rounded-xl border border-slate-100 bg-slate-50 p-2.5 dark:border-slate-800 dark:bg-slate-900/60"
                >
                  <p className="text-[11px] text-slate-400">{k}</p>
                  <p className="mt-0.5 font-mono font-medium text-slate-900 dark:text-slate-100">
                    {v}
                  </p>
                </div>
              ))}
            </div>

            {selected.error_message && (
              <div className="mt-4 flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                <span>{selected.error_message}</span>
              </div>
            )}

            <div className="mt-5 space-y-4">
              <div>
                <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500">
                  Redacted Prompt Preview (PII Masked)
                </h4>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-[11px] dark:border-slate-800 dark:bg-slate-950">
                  {selected.redacted_prompt_preview
                    ? JSON.stringify(selected.redacted_prompt_preview, null, 2)
                    : "—"}
                </pre>
              </div>
              <div>
                <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500">
                  Response Preview
                </h4>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-[11px] dark:border-slate-800 dark:bg-slate-950">
                  {selected.response_preview
                    ? typeof selected.response_preview === "string"
                      ? selected.response_preview
                      : JSON.stringify(selected.response_preview, null, 2)
                    : "—"}
                </pre>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
