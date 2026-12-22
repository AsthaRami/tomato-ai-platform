import type {
  AdminMetrics,
  AgentChatResponse,
  CircuitBreakerStatus,
  EvalRunRecord,
  MockOrderRecord,
  PromptRecord,
  RoutingStrategy,
  ShadowModeState,
  TeamRecord,
  TraceRecord,
} from "./types";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/+$/, "") || "http://localhost:8000";

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      detail = errBody?.detail || errBody?.error?.message || detail;
    } catch {
      // ignore non-JSON errors
    }
    throw new Error(detail);
  }

  return res.json() as Promise<T>;
}

export function fetchMetrics(): Promise<AdminMetrics> {
  return apiFetch<AdminMetrics>("/api/admin/metrics");
}

export function fetchTraces(params?: {
  limit?: number;
  offset?: number;
  team_id?: string;
  provider?: string;
  request_id?: string;
}): Promise<{ total: number; limit: number; offset: number; items: TraceRecord[] }> {
  const qs = new URLSearchParams();
  if (params?.limit) qs.set("limit", String(params.limit));
  if (params?.offset) qs.set("offset", String(params.offset));
  if (params?.team_id) qs.set("team_id", params.team_id);
  if (params?.provider) qs.set("provider", params.provider);
  if (params?.request_id) qs.set("request_id", params.request_id);
  const query = qs.toString() ? `?${qs.toString()}` : "";
  return apiFetch(`/api/admin/traces${query}`);
}

export function fetchTeams(): Promise<{ items: TeamRecord[] }> {
  return apiFetch("/api/admin/teams");
}

export function createTeam(payload: {
  name: string;
  description?: string;
  rpm_limit: number;
  budget_inr: number;
  routing_policy: RoutingStrategy;
  blocked_topics: string[];
}): Promise<{ team: TeamRecord; api_key: string }> {
  return apiFetch("/api/admin/teams", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateTeam(
  teamId: string,
  payload: Partial<{
    rpm_limit: number;
    budget_inr: number;
    routing_policy: RoutingStrategy;
    blocked_topics: string[];
    is_active: boolean;
  }>
): Promise<{ team: TeamRecord }> {
  return apiFetch(`/api/admin/teams/${teamId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function createTeamKey(
  teamId: string,
  label = "dashboard-key"
): Promise<{ api_key: string; id: string; key_prefix: string; label: string }> {
  return apiFetch(`/api/admin/teams/${teamId}/keys`, {
    method: "POST",
    body: JSON.stringify({ label }),
  });
}

export function fetchPrompts(): Promise<{ items: PromptRecord[] }> {
  return apiFetch("/api/admin/prompts");
}

export function createPrompt(payload: {
  name: string;
  version: string;
  system_prompt: string;
  user_template?: string;
  default_model?: string;
  temperature?: number;
  notes?: string;
  is_active?: boolean;
}): Promise<{ prompt: PromptRecord }> {
  return apiFetch("/api/admin/prompts", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function promotePrompt(
  promptId: string
): Promise<{ promoted: boolean; prompt: PromptRecord; message: string }> {
  return apiFetch(`/api/admin/prompts/${promptId}/promote`, {
    method: "POST",
  });
}

export function triggerEvalRun(payload?: {
  name?: string;
  prompt_v1_id?: string;
  prompt_v2_id?: string;
  models?: string[];
}): Promise<{ eval_run: EvalRunRecord }> {
  return apiFetch("/api/admin/evals/run", {
    method: "POST",
    body: JSON.stringify(payload || { models: ["gemini", "groq"] }),
  });
}

export function fetchEvalRuns(): Promise<{ items: EvalRunRecord[] }> {
  return apiFetch("/api/admin/evals/runs");
}

export function fetchMockOrders(): Promise<{ items: MockOrderRecord[] }> {
  return apiFetch("/api/admin/orders");
}

export function sendAgentChat(payload: {
  message: string;
  history: { role: "user" | "assistant"; content: string }[];
  model?: string;
}): Promise<AgentChatResponse> {
  return apiFetch<AgentChatResponse>("/api/agent/chat", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function triggerCacheHitDemo(payload?: {
  message?: string;
  prime_if_miss?: boolean;
}): Promise<AgentChatResponse> {
  return apiFetch<AgentChatResponse>("/api/agent/cache-demo", {
    method: "POST",
    body: JSON.stringify(payload || { prime_if_miss: true }),
  });
}

export function setProviderOutage(
  provider: string,
  enabled: boolean
): Promise<{ provider: string; enabled: boolean; circuit_breaker: CircuitBreakerStatus }> {
  return apiFetch(`/admin/providers/${encodeURIComponent(provider)}/outage`, {
    method: "POST",
    body: JSON.stringify({ enabled }),
  });
}

export function fetchShadowMode(): Promise<ShadowModeState> {
  return apiFetch<ShadowModeState>("/admin/shadow-mode");
}

export function updateShadowMode(payload: {
  enabled: boolean;
  shadow_provider?: "groq" | "gemini";
}): Promise<ShadowModeState> {
  return apiFetch<ShadowModeState>("/admin/shadow-mode", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
