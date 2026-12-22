"use client";

import { useEffect, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  FlaskConical,
  Loader2,
  Plus,
  Rocket,
  Sparkles,
  Trophy,
} from "lucide-react";
import { createPrompt, promotePrompt, triggerEvalRun } from "@/lib/api";
import type { EvalRunRecord, PromptRecord, ShadowModeState } from "@/lib/types";
import { ShadowModeCard } from "./ShadowModeCard";

interface PromptsEvalsTabProps {
  prompts: PromptRecord[];
  evalRuns: EvalRunRecord[];
  shadowState?: ShadowModeState | null;
  onShadowStateChange?: (next: ShadowModeState) => void;
  onRefresh: () => void;
}

export function PromptsEvalsTab({
  prompts,
  evalRuns,
  shadowState,
  onShadowStateChange,
  onRefresh,
}: PromptsEvalsTabProps) {
  const [showNewPrompt, setShowNewPrompt] = useState(false);
  const [name, setName] = useState("refund-resolution");
  const [version, setVersion] = useState("v3");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [userTemplate, setUserTemplate] = useState(
    "Order ID: {{order_id}}\nCustomer Message: {{customer_message}}"
  );
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [promotingId, setPromotingId] = useState<string | null>(null);
  const [runningEval, setRunningEval] = useState(false);
  const [expandedRunId, setExpandedRunId] = useState<string | null>(null);

  const hasActiveRun = evalRuns.some((r) => r.status === "pending" || r.status === "running");

  useEffect(() => {
    if (!hasActiveRun) return;
    const timer = setInterval(() => onRefresh(), 2500);
    return () => clearInterval(timer);
  }, [hasActiveRun, onRefresh]);

  async function handleCreatePrompt(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await createPrompt({
        name: name.trim(),
        version: version.trim(),
        system_prompt: systemPrompt.trim(),
        user_template: userTemplate.trim(),
        notes: notes.trim() || undefined,
      });
      setShowNewPrompt(false);
      setSystemPrompt("");
      setNotes("");
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create prompt");
    }
  }

  async function handlePromote(promptId: string) {
    setPromotingId(promptId);
    setError(null);
    try {
      await promotePrompt(promptId);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to promote prompt");
    } finally {
      setPromotingId(null);
    }
  }

  async function handleRunEval() {
    setRunningEval(true);
    setError(null);
    try {
      const res = await triggerEvalRun({ models: ["gemini", "groq"] });
      setExpandedRunId(res.eval_run.id);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to trigger eval run");
    } finally {
      setRunningEval(false);
    }
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
            Prompt Registry & Evaluation Runner (M6)
          </h2>
          <p className="text-sm text-slate-500 dark:text-slate-400">
            Promote prompt versions live with zero redeploy and benchmark v1 vs v2 across Gemini & Groq
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button className="btn-secondary" onClick={() => setShowNewPrompt((v) => !v)}>
            <Plus className="h-4 w-4" />
            New Version
          </button>
          <button
            className="btn-primary"
            onClick={handleRunEval}
            disabled={runningEval || hasActiveRun}
          >
            {runningEval || hasActiveRun ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <FlaskConical className="h-4 w-4" />
            )}
            {hasActiveRun ? "Eval Running..." : "Run v1 vs v2 Eval"}
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          {error}
        </div>
      )}

      {/* Live A/B Shadow Mode Control Card */}
      <ShadowModeCard
        externalState={shadowState}
        onStateChange={onShadowStateChange}
      />

      {/* New Prompt Form */}
      {showNewPrompt && (
        <form onSubmit={handleCreatePrompt} className="card space-y-4 p-5">
          <h3 className="text-sm font-semibold">Create Versioned Prompt</h3>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-500">Name</label>
              <input
                className="input-field font-mono"
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-500">Version</label>
              <input
                className="input-field font-mono"
                value={version}
                onChange={(e) => setVersion(e.target.value)}
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-500">Notes</label>
              <input
                className="input-field"
                placeholder="What changed?"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-500">System Prompt</label>
            <textarea
              rows={4}
              className="input-field font-mono text-xs"
              placeholder="Write system instructions..."
              value={systemPrompt}
              onChange={(e) => setSystemPrompt(e.target.value)}
              required
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-500">
              User Template (supports {"{{variable}}"} placeholders)
            </label>
            <input
              className="input-field font-mono text-xs"
              value={userTemplate}
              onChange={(e) => setUserTemplate(e.target.value)}
            />
          </div>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-secondary" onClick={() => setShowNewPrompt(false)}>
              Cancel
            </button>
            <button type="submit" className="btn-primary">
              Save Prompt Version
            </button>
          </div>
        </form>
      )}

      {/* Prompt Registry Cards */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {prompts.map((p) => (
          <div
            key={p.id}
            className={`card p-5 transition ${
              p.is_active
                ? "border-emerald-300 ring-1 ring-emerald-500/20 dark:border-emerald-500/50"
                : ""
            }`}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-tomato-500" />
                  <h3 className="font-mono text-sm font-semibold text-slate-900 dark:text-white">
                    {p.name}
                  </h3>
                  <span className="badge border border-slate-200 bg-slate-100 font-mono text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200">
                    {p.version}
                  </span>
                  {p.is_active && (
                    <span className="badge bg-emerald-500/15 text-emerald-600 dark:text-emerald-300">
                      <CheckCircle2 className="h-3 w-3" />
                      LIVE
                    </span>
                  )}
                </div>
                {p.notes && (
                  <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{p.notes}</p>
                )}
              </div>
              {!p.is_active && (
                <button
                  className="btn-secondary py-1.5 text-xs"
                  onClick={() => handlePromote(p.id)}
                  disabled={promotingId === p.id}
                >
                  <Rocket className="h-3.5 w-3.5 text-tomato-500" />
                  {promotingId === p.id ? "Promoting..." : "Promote"}
                </button>
              )}
            </div>

            <pre className="mt-3 max-h-40 overflow-y-auto whitespace-pre-wrap rounded-xl border border-slate-200/70 bg-slate-50 p-3 font-mono text-[11px] leading-relaxed text-slate-700 dark:border-slate-800 dark:bg-slate-950/60 dark:text-slate-300">
              {p.system_prompt}
            </pre>

            {p.user_template && (
              <p className="mt-2 truncate font-mono text-[11px] text-slate-400">
                Template: {p.user_template}
              </p>
            )}
          </div>
        ))}
      </div>

      {/* Evaluation Runs Matrix */}
      <div className="space-y-4">
        <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
          Evaluation Comparison Runs
        </h3>

        {evalRuns.length === 0 ? (
          <div className="card p-8 text-center text-sm text-slate-500">
            No eval runs yet. Click <strong>Run v1 vs v2 Eval</strong> to benchmark accuracy,
            latency, and ₹ cost across Gemini & Groq.
          </div>
        ) : (
          evalRuns.map((run) => {
            const matrix = run.summary_metrics?.matrix || [];
            const winner = run.summary_metrics?.winner;
            const isExpanded = expandedRunId === run.id;

            return (
              <div key={run.id} className="card overflow-hidden">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-5 py-4 dark:border-slate-800">
                  <div>
                    <div className="flex items-center gap-2">
                      <h4 className="text-sm font-semibold text-slate-900 dark:text-white">
                        {run.name}
                      </h4>
                      <span
                        className={`badge ${
                          run.status === "completed"
                            ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-300"
                            : run.status === "failed"
                            ? "bg-rose-500/15 text-rose-600 dark:text-rose-300"
                            : "bg-amber-500/15 text-amber-600 dark:text-amber-300"
                        }`}
                      >
                        {run.status === "running" && <Loader2 className="h-3 w-3 animate-spin" />}
                        {run.status}
                      </span>
                    </div>
                    <p className="mt-0.5 text-xs text-slate-500">
                      Dataset: {run.dataset_name} · {run.total_cases} cases · Models:{" "}
                      {run.models_compared.join(", ")}
                    </p>
                  </div>
                  <div className="flex items-center gap-3">
                    {winner && (
                      <span className="badge border border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-300">
                        <Trophy className="h-3 w-3" />
                        Winner: {winner.prompt_version} / {winner.model} ({winner.accuracy_pct}%)
                      </span>
                    )}
                    {run.case_results.length > 0 && (
                      <button
                        className="btn-secondary py-1 text-xs"
                        onClick={() => setExpandedRunId(isExpanded ? null : run.id)}
                      >
                        {isExpanded ? (
                          <>
                            <ChevronUp className="h-3.5 w-3.5" /> Hide Cases
                          </>
                        ) : (
                          <>
                            <ChevronDown className="h-3.5 w-3.5" /> View Cases
                          </>
                        )}
                      </button>
                    )}
                  </div>
                </div>

                {matrix.length > 0 && (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead className="bg-slate-50 text-xs uppercase tracking-wider text-slate-500 dark:bg-slate-900/50 dark:text-slate-400">
                        <tr>
                          <th className="px-5 py-3">Prompt Version</th>
                          <th className="px-5 py-3">Provider / Model</th>
                          <th className="px-5 py-3 text-right">Accuracy</th>
                          <th className="px-5 py-3 text-right">Passed</th>
                          <th className="px-5 py-3 text-right">Avg Latency</th>
                          <th className="px-5 py-3 text-right">Total Cost (₹)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 dark:divide-slate-800/70">
                        {matrix.map((m) => (
                          <tr
                            key={`${m.prompt_version}-${m.model}`}
                            className="hover:bg-slate-50/70 dark:hover:bg-slate-800/30"
                          >
                            <td className="px-5 py-3 font-mono font-semibold">{m.prompt_version}</td>
                            <td className="px-5 py-3 font-mono text-xs">{m.model}</td>
                            <td className="px-5 py-3 text-right font-mono font-semibold text-emerald-600 dark:text-emerald-400">
                              {m.accuracy_pct.toFixed(1)}%
                            </td>
                            <td className="px-5 py-3 text-right font-mono">
                              {m.cases_passed}/{m.cases_total}
                            </td>
                            <td className="px-5 py-3 text-right font-mono">
                              {m.avg_latency_ms.toFixed(0)}ms
                            </td>
                            <td className="px-5 py-3 text-right font-mono">
                              ₹{m.total_cost_inr.toFixed(6)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {run.summary_metrics?.error && (
                  <p className="px-5 py-3 text-xs text-rose-500">{run.summary_metrics.error}</p>
                )}

                {isExpanded && run.case_results.length > 0 && (
                  <div className="border-t border-slate-100 bg-slate-50/60 p-4 dark:border-slate-800 dark:bg-slate-950/40">
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                      {run.case_results.map((cr, idx) => (
                        <div
                          key={`${cr.case_id}-${cr.prompt_version}-${cr.model}-${idx}`}
                          className="rounded-xl border border-slate-200 bg-white p-3 text-xs dark:border-slate-800 dark:bg-slate-900"
                        >
                          <div className="flex items-center justify-between font-mono">
                            <span className="font-semibold">
                              {cr.case_id} · {cr.prompt_version} · {cr.model}
                            </span>
                            <span
                              className={
                                cr.score >= 0.7 ? "text-emerald-600 dark:text-emerald-400" : "text-rose-500"
                              }
                            >
                              {(cr.score * 100).toFixed(0)}% · {cr.latency_ms.toFixed(0)}ms
                            </span>
                          </div>
                          {cr.response_snippet && (
                            <p className="mt-1.5 line-clamp-3 text-slate-600 dark:text-slate-300">
                              {cr.response_snippet}
                            </p>
                          )}
                          {cr.error && <p className="mt-1 text-rose-500">{cr.error}</p>}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
