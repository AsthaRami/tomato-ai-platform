"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Bot,
  FlaskConical,
  ListOrdered,
  Moon,
  RefreshCw,
  Sun,
  Users,
} from "lucide-react";
import {
  API_BASE_URL,
  fetchEvalRuns,
  fetchMetrics,
  fetchMockOrders,
  fetchPrompts,
  fetchShadowMode,
  fetchTeams,
} from "@/lib/api";
import type {
  AdminMetrics,
  EvalRunRecord,
  MockOrderRecord,
  PromptRecord,
  ShadowModeState,
  TeamRecord,
} from "@/lib/types";
import { AgentChatTab } from "./AgentChatTab";
import { OverviewTab } from "./OverviewTab";
import { PromptsEvalsTab } from "./PromptsEvalsTab";
import { TeamsTab } from "./TeamsTab";
import { TracesTab } from "./TracesTab";

type TabId = "overview" | "teams" | "prompts" | "traces" | "agent";

const NAV_ITEMS: { id: TabId; label: string; icon: typeof Activity }[] = [
  { id: "overview", label: "Overview", icon: Activity },
  { id: "teams", label: "Teams & Policies", icon: Users },
  { id: "prompts", label: "Prompts & Evals", icon: FlaskConical },
  { id: "traces", label: "Traces Explorer", icon: ListOrdered },
  { id: "agent", label: "Refund Agent Demo", icon: Bot },
];

export function DashboardShell() {
  const [activeTab, setActiveTab] = useState<TabId>("overview");
  const [darkMode, setDarkMode] = useState(true);
  const [metrics, setMetrics] = useState<AdminMetrics | null>(null);
  const [teams, setTeams] = useState<TeamRecord[]>([]);
  const [prompts, setPrompts] = useState<PromptRecord[]>([]);
  const [evalRuns, setEvalRuns] = useState<EvalRunRecord[]>([]);
  const [orders, setOrders] = useState<MockOrderRecord[]>([]);
  const [shadowState, setShadowState] = useState<ShadowModeState | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);
  const [highlightedTraceId, setHighlightedTraceId] = useState<string | null>(null);

  useEffect(() => {
    const root = document.documentElement;
    if (darkMode) root.classList.add("dark");
    else root.classList.remove("dark");
  }, [darkMode]);

  const loadAll = useCallback(async (silent = false) => {
    const started = Date.now();
    if (!silent) setRefreshing(true);
    setError(null);
    try {
      const [m, t, p, e, o, s] = await Promise.all([
        fetchMetrics(),
        fetchTeams(),
        fetchPrompts(),
        fetchEvalRuns(),
        fetchMockOrders(),
        fetchShadowMode().catch(() => null),
      ]);
      setMetrics(m);
      setTeams(t.items);
      setPrompts(p.items);
      setEvalRuns(e.items);
      setOrders(o.items);
      if (s) setShadowState(s);
      setLastUpdated(
        new Date().toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        })
      );
      setRefreshToken((n) => n + 1);
    } catch (err) {
      setError(
        `Cannot reach gateway API (${API_BASE_URL}): ${
          err instanceof Error ? err.message : "Network error"
        }`
      );
    } finally {
      // Ensure a crisp visible spin when manually triggered even on fast responses
      if (!silent) {
        const elapsed = Date.now() - started;
        if (elapsed < 350) {
          await new Promise((r) => setTimeout(r, 350 - elapsed));
        }
      }
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    loadAll(false);
  }, [loadAll]);

  // Crisp 5s live auto-refresh while the tab is visible
  useEffect(() => {
    if (!autoRefresh) return;
    const interval = setInterval(() => {
      if (typeof document === "undefined" || document.visibilityState === "visible") {
        loadAll(true);
      }
    }, 5000);
    return () => clearInterval(interval);
  }, [autoRefresh, loadAll]);

  function handleViewTrace(traceId: string) {
    setHighlightedTraceId(traceId);
    setActiveTab("traces");
  }

  return (
    <div className="min-h-screen">
      {/* Top Navbar */}
      <header className="sticky top-0 z-30 border-b border-slate-200/80 bg-white/80 backdrop-blur-md dark:border-slate-800/80 dark:bg-[#0B0D12]/80">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-tomato-500 text-lg font-bold text-white shadow-sm">
              T
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-sm font-bold tracking-tight text-slate-900 dark:text-white sm:text-base">
                  Tomato AI Platform
                </h1>
                <span className="hidden rounded-full bg-tomato-500/10 px-2 py-0.5 font-mono text-[10px] font-semibold text-tomato-500 sm:inline">
                  LLM GATEWAY
                </span>
              </div>
              <p className="hidden text-[11px] text-slate-500 dark:text-slate-400 sm:block">
                OpenAI-compatible Control Plane · Gemini & Groq · M1–M8
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {/* Live Health & Auto-Refresh Pill */}
            <button
              type="button"
              onClick={() => setAutoRefresh((v) => !v)}
              title="Toggle 5s live auto-refresh"
              className="hidden items-center gap-2 rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs transition hover:border-slate-300 dark:border-slate-800 dark:bg-slate-900 dark:hover:border-slate-700 md:flex"
            >
              <span
                className={`h-2 w-2 rounded-full ${
                  metrics && !error
                    ? autoRefresh
                      ? "animate-pulse bg-emerald-500"
                      : "bg-emerald-500"
                    : "bg-rose-500"
                }`}
              />
              <span className="font-mono text-[11px] text-slate-600 dark:text-slate-300">
                {metrics
                  ? `${autoRefresh ? "LIVE" : "PAUSED"} · ${metrics.redis.mode} · ${metrics.total_requests} reqs`
                  : "offline"}
              </span>
              {lastUpdated && (
                <span className="border-l border-slate-200 pl-2 font-mono text-[10px] text-slate-400 dark:border-slate-700">
                  {lastUpdated}
                </span>
              )}
            </button>

            <button
              onClick={() => loadAll(false)}
              disabled={refreshing}
              className={`btn-secondary p-2 transition ${
                refreshing ? "border-tomato-500/50 text-tomato-500" : ""
              }`}
              title="Refresh metrics, traces, teams, prompts & shadow mode"
              aria-label="Refresh dashboard"
            >
              <RefreshCw className={`h-4 w-4 ${refreshing ? "animate-spin" : ""}`} />
            </button>

            <button
              onClick={() => setDarkMode((d) => !d)}
              className="btn-secondary p-2"
              title="Toggle theme"
            >
              {darkMode ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
          </div>
        </div>

        {/* Tab Strip */}
        <div className="mx-auto max-w-7xl overflow-x-auto px-4 sm:px-6">
          <nav className="flex gap-1">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const isActive = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => setActiveTab(item.id)}
                  className={`flex shrink-0 items-center gap-2 border-b-2 px-3.5 py-2.5 text-sm font-medium transition ${
                    isActive
                      ? "border-tomato-500 text-tomato-600 dark:text-tomato-400"
                      : "border-transparent text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  {item.label}
                </button>
              );
            })}
          </nav>
        </div>
      </header>

      {/* Main Content */}
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {error && (
          <div className="mb-6 rounded-2xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
            {error}
          </div>
        )}

        {activeTab === "overview" && (
          <OverviewTab metrics={metrics} loading={loading} onRefresh={loadAll} />
        )}
        {activeTab === "teams" && <TeamsTab teams={teams} onRefresh={loadAll} />}
        {activeTab === "prompts" && (
          <PromptsEvalsTab
            prompts={prompts}
            evalRuns={evalRuns}
            shadowState={shadowState}
            onShadowStateChange={setShadowState}
            onRefresh={loadAll}
          />
        )}
        {activeTab === "traces" && (
          <TracesTab
            teams={teams}
            highlightedTraceId={highlightedTraceId}
            onClearHighlight={() => setHighlightedTraceId(null)}
            refreshToken={refreshToken}
          />
        )}
        {activeTab === "agent" && (
          <AgentChatTab
            orders={orders}
            onRefreshOrders={loadAll}
            onViewTrace={handleViewTrace}
          />
        )}
      </main>
    </div>
  );
}
