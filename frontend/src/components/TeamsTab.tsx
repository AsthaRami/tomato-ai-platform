"use client";

import { useState } from "react";
import { Check, Copy, KeyRound, Plus, Save, Shield, Users, X } from "lucide-react";
import { createTeam, createTeamKey, updateTeam } from "@/lib/api";
import type { RoutingStrategy, TeamRecord } from "@/lib/types";

interface TeamsTabProps {
  teams: TeamRecord[];
  onRefresh: () => void;
}

export function TeamsTab({ teams, onRefresh }: TeamsTabProps) {
  const [showCreate, setShowCreate] = useState(false);
  const [name, setName] = useState("");
  const [rpm, setRpm] = useState(60);
  const [budget, setBudget] = useState(500);
  const [strategy, setStrategy] = useState<RoutingStrategy>("fastest");
  const [topics, setTopics] = useState("politics, gambling");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [revealedKey, setRevealedKey] = useState<{ teamName: string; key: string } | null>(null);
  const [copied, setCopied] = useState(false);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState<{
    rpm_limit: number;
    budget_inr: number;
    routing_policy: RoutingStrategy;
    blocked_topics: string;
  }>({
    rpm_limit: 60,
    budget_inr: 500,
    routing_policy: "fastest",
    blocked_topics: "",
  });

  async function handleCreateTeam(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const res = await createTeam({
        name: name.trim(),
        rpm_limit: Number(rpm),
        budget_inr: Number(budget),
        routing_policy: strategy,
        blocked_topics: topics
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
      });
      setRevealedKey({ teamName: res.team.name, key: res.api_key });
      setName("");
      setShowCreate(false);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create team");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleGenerateKey(team: TeamRecord) {
    setError(null);
    try {
      const res = await createTeamKey(team.id, `key-${Date.now().toString().slice(-4)}`);
      setRevealedKey({ teamName: team.name, key: res.api_key });
      setCopied(false);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate key");
    }
  }

  function startEdit(team: TeamRecord) {
    setEditingId(team.id);
    setEditDraft({
      rpm_limit: team.rpm_limit,
      budget_inr: team.budget_inr,
      routing_policy: team.routing_policy,
      blocked_topics: team.blocked_topics.join(", "),
    });
  }

  async function saveEdit(teamId: string) {
    setError(null);
    try {
      await updateTeam(teamId, {
        rpm_limit: Number(editDraft.rpm_limit),
        budget_inr: Number(editDraft.budget_inr),
        routing_policy: editDraft.routing_policy,
        blocked_topics: editDraft.blocked_topics
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
      });
      setEditingId(null);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update team");
    }
  }

  function copyKey(key: string) {
    navigator.clipboard.writeText(key);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
            Teams, Budgets & Routing Policies
          </h2>
          <p className="text-sm text-slate-500 dark:text-slate-400">
            Manage per-team API keys, RPM quotas, ₹ INR budgets, routing strategy, and blocked topics
          </p>
        </div>
        <button className="btn-primary" onClick={() => setShowCreate((v) => !v)}>
          <Plus className="h-4 w-4" />
          New Team
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300">
          {error}
        </div>
      )}

      {/* One-time API Key Reveal Banner */}
      {revealedKey && (
        <div className="rounded-2xl border border-emerald-300 bg-emerald-50 p-4 dark:border-emerald-500/40 dark:bg-emerald-500/10">
          <div className="flex items-start justify-between gap-4">
            <div className="space-y-1">
              <p className="text-sm font-semibold text-emerald-900 dark:text-emerald-200">
                New API Key generated for {revealedKey.teamName}
              </p>
              <p className="text-xs text-emerald-700 dark:text-emerald-300/80">
                Copy it now — for security, only the SHA-256 hash is stored in the database.
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <code className="rounded-lg border border-emerald-200 bg-white px-3 py-1.5 font-mono text-xs text-slate-900 dark:border-emerald-500/30 dark:bg-slate-950 dark:text-emerald-200">
                  {revealedKey.key}
                </code>
                <button
                  className="btn-secondary py-1.5 text-xs"
                  onClick={() => copyKey(revealedKey.key)}
                >
                  {copied ? <Check className="h-3.5 w-3.5 text-emerald-500" /> : <Copy className="h-3.5 w-3.5" />}
                  {copied ? "Copied" : "Copy"}
                </button>
              </div>
            </div>
            <button
              onClick={() => setRevealedKey(null)}
              className="rounded-lg p-1 text-emerald-700 hover:bg-emerald-200/50 dark:text-emerald-300"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
      )}

      {/* Create Team Form */}
      {showCreate && (
        <form onSubmit={handleCreateTeam} className="card space-y-4 p-5">
          <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
            Create Product Team
          </h3>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-500">Team Name</label>
              <input
                className="input-field"
                placeholder="e.g. Notifications Service"
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-500">RPM Limit</label>
              <input
                type="number"
                min={1}
                className="input-field font-mono"
                value={rpm}
                onChange={(e) => setRpm(Number(e.target.value))}
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-500">Budget (₹ INR)</label>
              <input
                type="number"
                min={1}
                step="0.5"
                className="input-field font-mono"
                value={budget}
                onChange={(e) => setBudget(Number(e.target.value))}
                required
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-500">Routing Policy</label>
              <select
                className="input-field"
                value={strategy}
                onChange={(e) => setStrategy(e.target.value as RoutingStrategy)}
              >
                <option value="cheapest">cheapest</option>
                <option value="fastest">fastest</option>
                <option value="best_quality">best_quality</option>
              </select>
            </div>
            <div className="md:col-span-2 lg:col-span-4">
              <label className="mb-1 block text-xs font-medium text-slate-500">
                Blocked Topics (comma-separated)
              </label>
              <input
                className="input-field"
                placeholder="politics, competitor pricing, gambling"
                value={topics}
                onChange={(e) => setTopics(e.target.value)}
              />
            </div>
          </div>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-secondary" onClick={() => setShowCreate(false)}>
              Cancel
            </button>
            <button type="submit" className="btn-primary" disabled={submitting}>
              {submitting ? "Creating..." : "Create Team & Generate Key"}
            </button>
          </div>
        </form>
      )}

      {/* Teams Grid */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {teams.map((team) => {
          const isEditing = editingId === team.id;
          return (
            <div key={team.id} className="card flex flex-col justify-between gap-4 p-5">
              <div>
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <Users className="h-4 w-4 text-tomato-500" />
                      <h3 className="text-base font-semibold text-slate-900 dark:text-white">
                        {team.name}
                      </h3>
                      {team.is_eval_team && (
                        <span className="badge bg-purple-500/10 text-purple-600 dark:text-purple-400">
                          eval
                        </span>
                      )}
                    </div>
                    <p className="mt-0.5 font-mono text-xs text-slate-400">{team.slug}</p>
                  </div>
                  <button
                    className="btn-secondary py-1.5 text-xs"
                    onClick={() => handleGenerateKey(team)}
                  >
                    <KeyRound className="h-3.5 w-3.5" />
                    New Key
                  </button>
                </div>

                {!isEditing ? (
                  <div className="mt-4 grid grid-cols-3 gap-3 rounded-xl border border-slate-100 bg-slate-50/70 p-3 text-xs dark:border-slate-800 dark:bg-slate-900/50">
                    <div>
                      <span className="text-slate-400">RPM Limit</span>
                      <p className="mt-0.5 font-mono text-sm font-semibold">{team.rpm_limit}</p>
                    </div>
                    <div>
                      <span className="text-slate-400">Budget / Spent</span>
                      <p className="mt-0.5 font-mono text-sm font-semibold">
                        ₹{team.spent_inr.toFixed(3)}{" "}
                        <span className="text-xs font-normal text-slate-400">
                          / ₹{team.budget_inr.toFixed(0)}
                        </span>
                      </p>
                    </div>
                    <div>
                      <span className="text-slate-400">Policy</span>
                      <p className="mt-0.5 font-mono text-sm font-semibold text-tomato-500">
                        {team.routing_policy}
                      </p>
                    </div>
                  </div>
                ) : (
                  <div className="mt-4 grid grid-cols-1 gap-3 rounded-xl border border-tomato-500/30 bg-slate-50/70 p-3 sm:grid-cols-3 dark:bg-slate-900/60">
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-500">RPM</label>
                      <input
                        type="number"
                        className="input-field py-1.5 font-mono text-xs"
                        value={editDraft.rpm_limit}
                        onChange={(e) =>
                          setEditDraft((d) => ({ ...d, rpm_limit: Number(e.target.value) }))
                        }
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-500">Budget (₹)</label>
                      <input
                        type="number"
                        className="input-field py-1.5 font-mono text-xs"
                        value={editDraft.budget_inr}
                        onChange={(e) =>
                          setEditDraft((d) => ({ ...d, budget_inr: Number(e.target.value) }))
                        }
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-500">Routing</label>
                      <select
                        className="input-field py-1.5 text-xs"
                        value={editDraft.routing_policy}
                        onChange={(e) =>
                          setEditDraft((d) => ({
                            ...d,
                            routing_policy: e.target.value as RoutingStrategy,
                          }))
                        }
                      >
                        <option value="cheapest">cheapest</option>
                        <option value="fastest">fastest</option>
                        <option value="best_quality">best_quality</option>
                      </select>
                    </div>
                    <div className="sm:col-span-3">
                      <label className="mb-1 block text-[11px] text-slate-500">
                        Blocked Topics (comma-separated)
                      </label>
                      <input
                        className="input-field py-1.5 text-xs"
                        value={editDraft.blocked_topics}
                        onChange={(e) =>
                          setEditDraft((d) => ({ ...d, blocked_topics: e.target.value }))
                        }
                      />
                    </div>
                  </div>
                )}

                <div className="mt-3 flex flex-wrap items-center gap-1.5">
                  <Shield className="mr-1 h-3.5 w-3.5 text-slate-400" />
                  {team.blocked_topics.length === 0 ? (
                    <span className="text-xs text-slate-400">No blocked topics</span>
                  ) : (
                    team.blocked_topics.map((topic) => (
                      <span
                        key={topic}
                        className="badge border border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300"
                      >
                        {topic}
                      </span>
                    ))
                  )}
                </div>
              </div>

              <div className="flex items-center justify-between border-t border-slate-100 pt-3 text-xs dark:border-slate-800">
                <span className="text-slate-500">
                  {team.request_count} requests · {team.key_count} active key(s)
                </span>
                {!isEditing ? (
                  <button
                    className="font-medium text-tomato-500 hover:underline"
                    onClick={() => startEdit(team)}
                  >
                    Edit Policy
                  </button>
                ) : (
                  <div className="flex gap-2">
                    <button
                      className="text-slate-500 hover:underline"
                      onClick={() => setEditingId(null)}
                    >
                      Cancel
                    </button>
                    <button
                      className="inline-flex items-center gap-1 font-medium text-emerald-600 hover:underline dark:text-emerald-400"
                      onClick={() => saveEdit(team.id)}
                    >
                      <Save className="h-3.5 w-3.5" />
                      Save
                    </button>
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
