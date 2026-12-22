"use client";

import { useCallback, useEffect, useState } from "react";
import { GitCompare, Loader2, Power, RefreshCw, Trophy } from "lucide-react";
import { fetchShadowMode, updateShadowMode } from "@/lib/api";
import type { ShadowModeState } from "@/lib/types";

interface ShadowModeCardProps {
  externalState?: ShadowModeState | null;
  onStateChange?: (next: ShadowModeState) => void;
}

export function ShadowModeCard({ externalState, onStateChange }: ShadowModeCardProps) {
  const [state, setState] = useState<ShadowModeState | null>(externalState ?? null);
  const [saving, setSaving] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Sync whenever the header Refresh button re-fetches Shadow Mode state
  useEffect(() => {
    if (externalState) {
      setState(externalState);
    }
  }, [externalState]);

  const loadShadow = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchShadowMode();
      setState(data);
      onStateChange?.(data);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load Shadow Mode state");
    } finally {
      setLoading(false);
    }
  }, [onStateChange]);

  useEffect(() => {
    loadShadow();
  }, [loadShadow]);

  // Poll every 4s while Shadow Mode is active so new live A/B rows pop in automatically
  useEffect(() => {
    if (!state?.enabled) return;
    const timer = setInterval(loadShadow, 4000);
    return () => clearInterval(timer);
  }, [state?.enabled, loadShadow]);

  async function handleToggle(nextEnabled: boolean) {
    setSaving(true);
    setError(null);
    try {
      const updated = await updateShadowMode({
        enabled: nextEnabled,
        shadow_provider: state?.shadow_provider || "groq",
      });
      setState(updated);
      onStateChange?.(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to toggle Shadow Mode");
    } finally {
      setSaving(false);
    }
  }

  async function handleProviderChange(provider: "groq" | "gemini") {
    setSaving(true);
    setError(null);
    try {
      const updated = await updateShadowMode({
        enabled: state?.enabled ?? false,
        shadow_provider: provider,
      });
      setState(updated);
      onStateChange?.(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update shadow provider");
    } finally {
      setSaving(false);
    }
  }

  const enabled = state?.enabled ?? false;
  const shadowProvider = state?.shadow_provider ?? "groq";
  const records = state?.records ?? [];

  return (
    <div
      className={`card overflow-hidden transition ${
        enabled ? "border-indigo-300 ring-1 ring-indigo-500/20 dark:border-indigo-500/40" : ""
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200/80 px-5 py-4 dark:border-slate-800">
        <div className="flex items-start gap-3">
          <div
            className={`mt-0.5 rounded-xl p-2 ${
              enabled
                ? "bg-indigo-500/15 text-indigo-600 dark:text-indigo-400"
                : "bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400"
            }`}
          >
            <GitCompare className="h-4 w-4" />
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                Shadow Mode / Live A/B Traffic Comparison
              </h3>
              <span
                className={`badge ${
                  enabled
                    ? "bg-indigo-500/15 text-indigo-700 dark:text-indigo-300"
                    : "bg-slate-200/80 text-slate-600 dark:bg-slate-800 dark:text-slate-400"
                }`}
              >
                {enabled ? "ACTIVE" : "OFF"}
              </span>
              {state && state.in_flight > 0 && (
                <span className="badge bg-amber-500/15 font-mono text-amber-700 dark:text-amber-300">
                  <Loader2 className="h-3 w-3 animate-spin" />
                  {state.in_flight} in flight
                </span>
              )}
            </div>
            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
              Returns the primary response immediately (zero extra latency) and mirrors the redacted
              prompt asynchronously to the shadow provider.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1.5 rounded-xl border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-900">
            <span className="text-slate-500 dark:text-slate-400">Shadow:</span>
            <select
              className="bg-transparent font-mono font-semibold text-slate-900 focus:outline-none dark:text-slate-100"
              value={shadowProvider}
              disabled={saving}
              onChange={(e) => handleProviderChange(e.target.value as "groq" | "gemini")}
            >
              <option value="groq">groq</option>
              <option value="gemini">gemini</option>
            </select>
          </div>

          <button
            type="button"
            onClick={loadShadow}
            className="btn-secondary p-2"
            title="Refresh shadow runs"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>

          <button
            type="button"
            disabled={saving}
            onClick={() => handleToggle(!enabled)}
            className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-medium shadow-sm transition disabled:opacity-50 ${
              enabled
                ? "border border-rose-300 bg-rose-50 text-rose-700 hover:bg-rose-100 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-300"
                : "bg-indigo-600 text-white hover:bg-indigo-700"
            }`}
          >
            {saving ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Power className="h-3.5 w-3.5" />
            )}
            {enabled ? "Disable Shadow Mode" : "Enable Shadow Mode"}
          </button>
        </div>
      </div>

      {error && (
        <div className="border-b border-rose-200 bg-rose-50 px-5 py-2 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          {error}
        </div>
      )}

      {/* Win-rate Summary Bar */}
      {state && (
        <div className="flex flex-wrap items-center gap-4 border-b border-slate-100 bg-slate-50/70 px-5 py-2.5 text-xs dark:border-slate-800/80 dark:bg-slate-900/40">
          <span className="text-slate-500 dark:text-slate-400">
            Total Runs:{" "}
            <strong className="font-mono text-slate-900 dark:text-slate-100">
              {state.total_comparisons}
            </strong>
          </span>
          <span className="text-slate-500 dark:text-slate-400">
            Primary Faster:{" "}
            <strong className="font-mono text-blue-600 dark:text-blue-400">
              {state.primary_wins}
            </strong>
          </span>
          <span className="text-slate-500 dark:text-slate-400">
            Shadow Faster:{" "}
            <strong className="font-mono text-emerald-600 dark:text-emerald-400">
              {state.shadow_wins}
            </strong>
          </span>
        </div>
      )}

      {/* Side-by-Side Comparison Table */}
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="bg-slate-50 uppercase tracking-wider text-slate-500 dark:bg-slate-900/50 dark:text-slate-400">
            <tr>
              <th className="px-5 py-2.5">Request ID</th>
              <th className="px-5 py-2.5">Primary (Latency / ₹)</th>
              <th className="px-5 py-2.5">Shadow (Latency / ₹)</th>
              <th className="px-5 py-2.5 text-right">Winner</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 dark:divide-slate-800/70">
            {records.length === 0 ? (
              <tr>
                <td colSpan={4} className="px-5 py-8 text-center text-slate-400">
                  {enabled
                    ? `Shadow Mode is live (mirroring to ${shadowProvider}). Send requests where primary ≠ ${shadowProvider} to see real-time A/B results.`
                    : "Enable Shadow Mode above to compare live traffic against a secondary provider with zero user latency."}
                </td>
              </tr>
            ) : (
              records.slice(0, 15).map((rec) => {
                const shadowWon = rec.winner === "Shadow Faster";
                return (
                  <tr
                    key={`${rec.request_id}-${rec.created_at}`}
                    className="hover:bg-slate-50/70 dark:hover:bg-slate-800/30"
                  >
                    <td className="whitespace-nowrap px-5 py-3 font-mono text-[11px] text-slate-700 dark:text-slate-300">
                      {rec.request_id.slice(0, 18)}
                    </td>
                    <td className="px-5 py-3">
                      <span className="font-mono font-semibold capitalize text-slate-900 dark:text-slate-100">
                        {rec.primary_provider}
                      </span>
                      <span className="ml-2 font-mono text-slate-500">
                        {rec.primary_latency_ms.toFixed(0)}ms · ₹{rec.primary_cost_inr.toFixed(6)}
                      </span>
                    </td>
                    <td className="px-5 py-3">
                      <span className="font-mono font-semibold capitalize text-slate-900 dark:text-slate-100">
                        {rec.shadow_provider}
                      </span>
                      {rec.shadow_status === "error" ? (
                        <span
                          className="ml-2 text-rose-500"
                          title={rec.shadow_error || "Shadow error"}
                        >
                          error ({rec.shadow_latency_ms.toFixed(0)}ms)
                        </span>
                      ) : (
                        <span className="ml-2 font-mono text-slate-500">
                          {rec.shadow_latency_ms.toFixed(0)}ms · ₹{rec.shadow_cost_inr.toFixed(6)}
                        </span>
                      )}
                    </td>
                    <td className="px-5 py-3 text-right">
                      <span
                        className={`badge ${
                          shadowWon
                            ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                            : "bg-blue-500/15 text-blue-700 dark:text-blue-300"
                        }`}
                      >
                        <Trophy className="h-3 w-3" />
                        {rec.winner}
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
  );
}
