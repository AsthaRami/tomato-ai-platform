export type RoutingStrategy = "cheapest" | "fastest" | "best_quality";

export interface CircuitBreakerStatus {
  state: "CLOSED" | "OPEN" | "HALF_OPEN";
  simulated_outage?: boolean;
  failures_in_window: number;
  failure_threshold: number;
  window_seconds: number;
  cooldown_seconds: number;
  cooldown_remaining_s: number;
  total_trips: number;
  last_error: string | null;
}

export interface SpendByTeamItem {
  team_id: string;
  team_name: string;
  slug: string;
  spent_inr: number;
  budget_inr: number;
  utilization_pct: number;
  routing_policy: RoutingStrategy;
  requests: number;
}

export interface AdminMetrics {
  service: string;
  version: string;
  total_requests: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  error_rate: number;
  error_count: number;
  cache_hit_rate: number;
  total_spend_inr: number;
  total_budget_inr: number;
  savings_from_cache_inr?: number;
  savings_from_routing_inr?: number;
  total_saved_inr?: number;
  savings_percent?: number;
  baseline_model?: string;
  baseline_total_inr?: number;
  spend_by_team: SpendByTeamItem[];
  requests_by_provider: Record<string, number>;
  providers_configured: Record<string, boolean>;
  circuit_breakers: Record<string, CircuitBreakerStatus>;
  semantic_cache: {
    enabled: boolean;
    backend: string;
    embedding_backend_last: string;
    similarity_threshold: number;
    ttl_seconds: number;
    hits: number;
    misses: number;
    bypassed: number;
    stores: number;
    hit_rate: number;
    memory_entries: number;
    teams_cached: number;
  };
  redis: { status: string; mode: string; error?: string };
  trace_queue_depth: number;
  trace_worker: {
    running?: boolean;
    persisted_count?: number;
    failed_count?: number;
  };
  totals: {
    teams: number;
    spent_inr: number;
    budget_inr: number;
    persisted_traces: number;
  };
}

export interface TeamApiKeyMeta {
  id: string;
  label: string;
  key_prefix: string;
  is_active: boolean;
  last_used_at: string | null;
  created_at: string | null;
}

export interface TeamRecord {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  rpm_limit: number;
  budget_inr: number;
  spent_inr: number;
  remaining_inr: number;
  blocked_topics: string[];
  routing_policy: RoutingStrategy;
  routing_strategy: RoutingStrategy;
  is_active: boolean;
  is_eval_team: boolean;
  request_count: number;
  api_keys: TeamApiKeyMeta[];
  key_count: number;
  created_at: string | null;
  updated_at: string | null;
}

export interface TraceRecord {
  id: string;
  request_id: string;
  team_id: string | null;
  team_name: string;
  api_key_prefix: string | null;
  model_requested: string;
  provider: string | null;
  model_used: string | null;
  routing_strategy: string | null;
  tokens_in: number;
  tokens_out: number;
  total_tokens: number;
  cost_inr: number;
  latency_ms: number;
  cache_hit: boolean;
  fallback_used: boolean;
  fallback_from: string | null;
  chaos_header: string | null;
  is_streaming: boolean;
  has_tools: boolean;
  pii_redacted_count: number;
  guardrail_blocked: boolean;
  guardrail_reason: string | null;
  prompt_version: string | null;
  status_code: number;
  error_message: string | null;
  redacted_prompt_preview: unknown;
  response_preview: unknown;
  created_at: string | null;
}

export interface PromptRecord {
  id: string;
  name: string;
  version: string;
  system_prompt: string;
  template: string;
  user_template: string | null;
  default_model: string | null;
  temperature: number | null;
  notes: string | null;
  is_active: boolean;
  created_at: string | null;
}

export interface EvalMatrixEntry {
  prompt_id: string;
  prompt_name: string;
  prompt_version: string;
  model: string;
  accuracy_pct: number;
  avg_latency_ms: number;
  total_cost_inr: number;
  cases_passed: number;
  cases_total: number;
  errors: number;
}

export interface EvalCaseResult {
  case_id: string;
  criteria?: string;
  prompt_version: string;
  model: string;
  provider?: string;
  trace_id?: string;
  score: number;
  matched_keywords?: string[];
  missing_keywords?: string[];
  latency_ms: number;
  cost_inr: number;
  response_snippet?: string;
  error?: string;
}

export interface EvalRunRecord {
  id: string;
  name: string;
  status: "pending" | "running" | "completed" | "failed";
  prompt_v1_id: string | null;
  prompt_v2_id: string | null;
  models_compared: string[];
  dataset_name: string;
  total_cases: number;
  summary_metrics: {
    matrix?: EvalMatrixEntry[];
    winner?: EvalMatrixEntry;
    error?: string;
  };
  case_results: EvalCaseResult[];
  created_at: string | null;
  completed_at: string | null;
}

export interface MockOrderRecord {
  id: string;
  order_number: string;
  customer_name: string;
  restaurant_name: string;
  items: { name: string; qty: number; price_inr: number }[];
  total_amount_inr: number;
  status: string;
  payment_method: string;
  refund_eligible: boolean;
  refund_status: string;
  refund_amount_inr: number;
  refund_reason: string | null;
  notes: string | null;
  ordered_at: string | null;
}

export interface AgentToolCall {
  name: string;
  arguments: Record<string, unknown>;
  result: Record<string, unknown>;
}

export interface AgentChatResponse {
  reply: string;
  tools_called: AgentToolCall[];
  trace_id: string | null;
  trace_ids: string[];
  provider: string | null;
  model: string | null;
  prompt_version: string;
  pii_redacted_count: number;
  fallback_used: boolean;
  cache_hit?: boolean;
  cache_status?: string;
  primed?: boolean;
  cost_inr: number;
  latency_ms: number;
  status_code: number;
  blocked: boolean;
}

export interface ShadowComparisonRecord {
  request_id: string;
  primary_provider: string;
  primary_model: string;
  primary_latency_ms: number;
  primary_cost_inr: number;
  shadow_provider: string;
  shadow_model: string;
  shadow_latency_ms: number;
  shadow_cost_inr: number;
  shadow_tokens_in: number;
  shadow_tokens_out: number;
  shadow_status: "ok" | "error";
  shadow_error: string | null;
  winner: "Primary Faster" | "Shadow Faster";
  created_at: string;
}

export interface ShadowModeState {
  enabled: boolean;
  shadow_provider: "groq" | "gemini";
  total_comparisons: number;
  primary_wins: number;
  shadow_wins: number;
  in_flight: number;
  records: ShadowComparisonRecord[];
}
