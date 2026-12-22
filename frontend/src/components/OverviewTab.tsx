"use client";

import { useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Database,
  IndianRupee,
  Layers,
  Loader2,
  Power,
  RotateCcw,
  ShieldAlert,
  TrendingDown,
  Zap,
} from "lucide-react";
import { setProviderOutage } from "@/lib/api";
import type { AdminMetrics, CircuitBreakerStatus } from "@/lib/types";

interface OverviewTabProps {
  metrics: AdminMetrics | null;
  loading: boolean;
  onRefresh: () => void | Promise<void>;
}

function CircuitBadge({
  provider,
  status,
  toggling,
  onToggle,
}: {
  provider: string;
  status: CircuitBreakerStatus;
  toggling: boolean;
  onToggle: (provider: string, enabled: boolean) => void;
}) {
  const isOpen = status.state === "OPEN";
  const styles =
    status.state === "CLOSED"
      ? "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300"
      : status.state === "HALF_OPEN"
      ? "border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300"
      : "border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300";

  const Icon =
    status.state === "CLOSED"
      ? CheckCircle2
      : status.state === "HALF_OPEN"
      ? AlertTriangle
      : ShieldAlert;

  return (
    <div className="flex flex-col justify-between gap-3 rounded-xl border border-slate-200/80 bg-slate-50/70 p-4 dark:border-slate-800 dark:bg-slate-900/60">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-sm font-semibold capitalize text-slate-900 dark:text-slate-100">
            {provider}
          </span>
          {status.simulated_outage && (
            <span className="rounded-full bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-rose-600 dark:text-rose-300">
              SIMULATED
            </span>
          )}
        </div>
        <span className={`badge border ${styles}`}>
          <Icon className="h-3.5 w-3.5" />
          {status.state}
        </span>
      </div>
      <div className="grid grid-cols-2 gap-2 text-xs text-slate-500 dark:text-slate-400">
        <div>
          Failures ({status.window_seconds}s):{" "}
          <span className="font-mono font-semibold text-slate-800 dark:text-slate-200">
            {status.failures_in_window}/{status.failure_threshold}
          </span>
        </div>
        <div>
          Total Trips:{" "}
          <span className="font-mono font-semibold text-slate-800 dark:text-slate-200">
            {status.total_trips}
          </span>
        </div>
        {status.simulated_outage ? (
          <div className="col-span-2 text-rose-600 dark:text-rose-400">
            Manual outage active — traffic fails over automatically
          </div>
        ) : (
          status.cooldown_remaining_s > 0 && (
            <div className="col-span-2 text-rose-600 dark:text-rose-400">
              Cooldown remaining: <span className="font-mono">{status.cooldown_remaining_s}s</span>
            </div>
          )
        )}
      </div>
      {status.last_error && (
        <p className="truncate text-[11px] text-rose-500/90" title={status.last_error}>
          Last error: {status.last_error}
        </p>
      )}
      <div className="border-t border-slate-200/70 pt-2.5 dark:border-slate-800">
        <button
          type="button"
          disabled={toggling}
          onClick={() => onToggle(provider, !isOpen)}
          className={`inline-flex w-full items-center justify-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${
            isOpen
              ? "border-emerald-300 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 dark:border-emerald-500/40 dark:bg-emerald-500/10 dark:text-emerald-300 dark:hover:bg-emerald-500/20"
              : "border-rose-300 bg-white text-rose-600 hover:bg-rose-50 dark:border-rose-500/40 dark:bg-slate-900 dark:text-rose-400 dark:hover:bg-rose-500/10"
          }`}
        >
          {toggling ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : isOpen ? (
            <RotateCcw className="h-3.5 w-3.5" />
          ) : (
            <Power className="h-3.5 w-3.5" />
          )}
          {toggling
            ? isOpen
              ? "Restoring..."
              : "Triggering..."
            : isOpen
            ? "Restore Provider"
            : "Simulate Outage"}
        </button>
      </div>
    </div>
  );
}

export function OverviewTab({ metrics, loading, onRefresh }: OverviewTabProps) {
  const [togglingProvider, setTogglingProvider] = useState<string | null>(null);
  const [toggleError, setToggleError] = useState<string | null>(null);

  async function handleToggleOutage(provider: string, enabled: boolean) {
    setTogglingProvider(provider);
    setToggleError(null);
    try {
      await setProviderOutage(provider, enabled);
      await onRefresh();
    } catch (err) {
      setToggleError(
        `Failed to update ${provider} outage state: ${
          err instanceof Error ? err.message : "Unknown error"
        }`
      );
    } finally {
      setTogglingProvider(null);
    }
  }
  if (loading && !metrics) {
    return (
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-5">
        {[...Array(5)].map((_, i) => (
          <div key={i} className="card h-28 animate-pulse p-5" />
        ))}
      </div>
    );
  }

  if (!metrics) {
    return (
      <div className="card p-8 text-center text-sm text-slate-500">
        Waiting for backend telemetry. Ensure FastAPI is running on the configured API URL.
      </div>
    );
  }

  const kpis = [
    {
      label: "Total Requests",
      value: metrics.total_requests.toLocaleString(),
      sub: `${metrics.totals.persisted_traces} persisted traces`,
      icon: Activity,
      accent: "text-blue-500 bg-blue-500/10",
    },
    {
      label: "P50 / P95 Latency",
      value: `${metrics.p50_latency_ms.toFixed(0)}ms`,
      sub: `P95: ${metrics.p95_latency_ms.toFixed(0)}ms`,
      icon: Clock,
      accent: "text-indigo-500 bg-indigo-500/10",
    },
    {
      label: "Error Rate",
      value: `${(metrics.error_rate * 100).toFixed(1)}%`,
      sub: `${metrics.error_count} failed / blocked`,
      icon: AlertTriangle,
      accent:
        metrics.error_rate > 0.05
          ? "text-rose-500 bg-rose-500/10"
          : "text-emerald-500 bg-emerald-500/10",
    },
    {
      label: "Cache Hit Rate",
      value: `${(metrics.cache_hit_rate * 100).toFixed(1)}%`,
      sub: `${metrics.semantic_cache.hits} hits · ${metrics.semantic_cache.backend}`,
      icon: Zap,
      accent: "text-amber-500 bg-amber-500/10",
    },
    {
      label: "Total Spend",
      value: `₹${metrics.total_spend_inr.toFixed(4)}`,
      sub: `of ₹${metrics.total_budget_inr.toFixed(0)} allocated`,
      icon: IndianRupee,
      accent: "text-tomato-500 bg-tomato-500/10",
    },
  ];

  const totalProviderReqs = Object.values(metrics.requests_by_provider || {}).reduce(
    (a, b) => a + b,
    0
  );

  const savingsCache = metrics.savings_from_cache_inr ?? 0;
  const savingsRouting = metrics.savings_from_routing_inr ?? 0;
  const totalSaved = metrics.total_saved_inr ?? 0;
  const savingsPercent = metrics.savings_percent ?? 0;

  return (
    <div className="space-y-6">
      {/* KPI Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {kpis.map((kpi) => {
          const Icon = kpi.icon;
          return (
            <div key={kpi.label} className="card p-5 transition hover:border-slate-300 dark:hover:border-slate-700">
              <div className="flex items-start justify-between">
                <div>
                  <p className="text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                    {kpi.label}
                  </p>
                  <p className="mt-2 font-mono text-2xl font-bold tracking-tight text-slate-900 dark:text-white">
                    {kpi.value}
                  </p>
                </div>
                <div className={`rounded-xl p-2 ${kpi.accent}`}>
                  <Icon className="h-4 w-4" />
                </div>
              </div>
              <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">{kpi.sub}</p>
            </div>
          );
        })}

        {/* Total Money Saved (₹) KPI Card */}
        <div className="card border-emerald-300/70 bg-emerald-50/40 p-5 transition hover:border-emerald-400 dark:border-emerald-500/30 dark:bg-emerald-500/[0.06] dark:hover:border-emerald-500/50">
          <div className="flex items-start justify-between gap-2">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-xs font-medium uppercase tracking-wider text-emerald-700 dark:text-emerald-400">
                  Total Money Saved
                </p>
                <span className="badge border border-emerald-300/80 bg-emerald-500/15 font-mono text-[10px] font-semibold text-emerald-700 dark:border-emerald-500/40 dark:text-emerald-300">
                  Saved ~{savingsPercent.toFixed(0)}%
                </span>
              </div>
              <p className="mt-2 font-mono text-2xl font-bold tracking-tight text-emerald-700 dark:text-emerald-300">
                ₹{totalSaved.toFixed(4)}
              </p>
            </div>
            <div className="rounded-xl bg-emerald-500/15 p-2 text-emerald-600 dark:text-emerald-400">
              <TrendingDown className="h-4 w-4" />
            </div>
          </div>
          <p className="mt-2 font-mono text-[11px] text-emerald-700/80 dark:text-emerald-300/80">
            Cache: ₹{savingsCache.toFixed(4)} • Smart Routing: ₹{savingsRouting.toFixed(4)}
          </p>
        </div>
      </div>

      {/* Circuit Breakers + Pipeline Health */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="card p-5 lg:col-span-2">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
                Provider Circuit Breakers (M2)
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Opens after 5 consecutive failures in 30s · 20s cooldown · 1 HALF_OPEN probe
              </p>
            </div>
            <span className="badge border border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300">
              Store: {metrics.redis.mode}
            </span>
          </div>
          {toggleError && (
            <div className="mb-3 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
              {toggleError}
            </div>
          )}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            {Object.entries(metrics.circuit_breakers || {}).map(([provider, cb]) => (
              <CircuitBadge
                key={provider}
                provider={provider}
                status={cb}
                toggling={togglingProvider === provider}
                onToggle={handleToggleOutage}
              />
            ))}
          </div>
        </div>

        <div className="card p-5">
          <h2 className="mb-4 flex items-center gap-2 text-sm font-semibold text-slate-900 dark:text-white">
            <Layers className="h-4 w-4 text-tomato-500" />
            Traffic & Pipeline Health
          </h2>
          <div className="space-y-4 text-xs">
            <div className="flex items-center justify-between">
              <span className="text-slate-500 dark:text-slate-400">Trace Queue Depth</span>
              <span className="font-mono font-semibold text-slate-900 dark:text-slate-100">
                {metrics.trace_queue_depth} pending
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-500 dark:text-slate-400">Async Worker</span>
              <span
                className={`badge ${
                  metrics.trace_worker?.running
                    ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
                    : "bg-slate-500/10 text-slate-500"
                }`}
              >
                {metrics.trace_worker?.running ? "Running" : "Stopped"} ·{" "}
                {metrics.trace_worker?.persisted_count ?? 0} saved
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-500 dark:text-slate-400">Semantic Cache</span>
              <span className="font-mono font-medium text-slate-900 dark:text-slate-100">
                {metrics.semantic_cache.backend} · θ={metrics.semantic_cache.similarity_threshold}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-500 dark:text-slate-400">Embedding Backend</span>
              <span className="font-mono text-slate-700 dark:text-slate-300">
                {metrics.semantic_cache.embedding_backend_last}
              </span>
            </div>
            <div className="border-t border-slate-200 pt-3 dark:border-slate-800">
              <p className="mb-2 flex items-center gap-1.5 font-medium text-slate-700 dark:text-slate-300">
                <Database className="h-3.5 w-3.5" />
                Requests by Provider
              </p>
              {Object.keys(metrics.requests_by_provider || {}).length === 0 ? (
                <p className="text-slate-400">No requests recorded yet.</p>
              ) : (
                <div className="space-y-2">
                  {Object.entries(metrics.requests_by_provider).map(([prov, count]) => {
                    const pct = totalProviderReqs > 0 ? (count / totalProviderReqs) * 100 : 0;
                    return (
                      <div key={prov}>
                        <div className="mb-1 flex justify-between font-mono text-[11px]">
                          <span className="capitalize">{prov}</span>
                          <span>
                            {count} ({pct.toFixed(0)}%)
                          </span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                          <div
                            className={`h-full rounded-full ${
                              prov === "gemini" ? "bg-blue-500" : "bg-orange-500"
                            }`}
                            style={{ width: `${Math.max(4, pct)}%` }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Spend Breakdown by Team */}
      <div className="card overflow-hidden">
        <div className="border-b border-slate-200 px-5 py-4 dark:border-slate-800">
          <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
            Spend & Budget Utilization by Team
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Real-time ₹ INR accounting enforced atomically on every gateway completion
          </p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 text-xs uppercase tracking-wider text-slate-500 dark:bg-slate-900/50 dark:text-slate-400">
              <tr>
                <th className="px-5 py-3">Team</th>
                <th className="px-5 py-3">Routing Policy</th>
                <th className="px-5 py-3 text-right">Requests</th>
                <th className="px-5 py-3 text-right">Spend (₹)</th>
                <th className="px-5 py-3 text-right">Budget (₹)</th>
                <th className="px-5 py-3 w-48">Utilization</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800/70">
              {metrics.spend_by_team.map((team) => (
                <tr
                  key={team.team_id}
                  className="hover:bg-slate-50/80 dark:hover:bg-slate-800/30"
                >
                  <td className="px-5 py-3 font-medium text-slate-900 dark:text-slate-100">
                    {team.team_name}
                    <span className="ml-2 font-mono text-[11px] text-slate-400">{team.slug}</span>
                  </td>
                  <td className="px-5 py-3">
                    <span className="badge border border-slate-200 bg-slate-100 text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300">
                      {team.routing_policy}
                    </span>
                  </td>
                  <td className="px-5 py-3 text-right font-mono">{team.requests}</td>
                  <td className="px-5 py-3 text-right font-mono font-medium">
                    ₹{team.spent_inr.toFixed(6)}
                  </td>
                  <td className="px-5 py-3 text-right font-mono text-slate-500">
                    ₹{team.budget_inr.toFixed(2)}
                  </td>
                  <td className="px-5 py-3">
                    <div className="flex items-center gap-2">
                      <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                        <div
                          className={`h-full rounded-full ${
                            team.utilization_pct >= 90
                              ? "bg-rose-500"
                              : team.utilization_pct >= 60
                              ? "bg-amber-500"
                              : "bg-tomato-500"
                          }`}
                          style={{ width: `${Math.min(100, Math.max(team.spent_inr > 0 ? 2 : 0, team.utilization_pct))}%` }}
                        />
                      </div>
                      <span className="w-12 text-right font-mono text-xs text-slate-500">
                        {team.utilization_pct.toFixed(1)}%
                      </span>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
