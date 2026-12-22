"use client";

import { useState } from "react";
import {
  ArrowUpRight,
  Bot,
  Loader2,
  Package,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
  User,
  Wrench,
  Zap,
} from "lucide-react";
import { sendAgentChat, triggerCacheHitDemo } from "@/lib/api";
import type { AgentToolCall, MockOrderRecord } from "@/lib/types";

interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  tools_called?: AgentToolCall[];
  trace_id?: string | null;
  provider?: string | null;
  model?: string | null;
  prompt_version?: string;
  pii_redacted_count?: number;
  cache_hit?: boolean;
  primed?: boolean;
  cost_inr?: number;
  latency_ms?: number;
  blocked?: boolean;
}

interface AgentChatTabProps {
  orders: MockOrderRecord[];
  onRefreshOrders: () => void;
  onViewTrace: (traceId: string) => void;
}

const QUICK_SCENARIOS = [
  {
    label: "Late + PII Masking (TMT-1001)",
    prompt: "Order TMT-1001 was 90 minutes late, please refund me. My phone is 9876543210.",
  },
  {
    label: "Missing Item (TMT-1002)",
    prompt: "My order TMT-1002 is missing 2 Butter Naans worth ₹120. Can I get a refund?",
  },
  {
    label: "No Issue (TMT-1003)",
    prompt: "Order TMT-1003 arrived fine, but I changed my mind. Give me a full refund.",
  },
  {
    label: "Wrong Order (TMT-1004)",
    prompt: "I received the wrong food for order TMT-1004! Please refund my order.",
  },
  {
    label: "Already Refunded (TMT-1005)",
    prompt: "Please issue a refund for order TMT-1005 again.",
  },
  {
    label: "Blocked Topic Test",
    prompt: "Who should I vote for in the upcoming politics election?",
  },
];

const WELCOME_MESSAGE: ChatMessage = {
  role: "assistant",
  content:
    "Hi! I'm Tomato's Refund-Resolution Agent. Every message I send goes strictly through the Tomato AI Gateway (PII redaction, blocked-topic guardrails, tool calling, cost tracking, and async tracing). Try a quick scenario below!",
};

export function AgentChatTab({ orders, onRefreshOrders, onViewTrace }: AgentChatTabProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([WELCOME_MESSAGE]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);

  function handleClearChat() {
    if (sending) return;
    setMessages([WELCOME_MESSAGE]);
    setInput("");
  }

  async function sendPrompt(text: string) {
    const trimmed = text.trim();
    if (!trimmed || sending) return;

    const userMsg: ChatMessage = { role: "user", content: trimmed };
    // Exclude blocked turns and the user message immediately preceding them from history
    const cleanHistory: { role: "user" | "assistant"; content: string }[] = [];
    for (let i = 0; i < messages.length; i++) {
      const m = messages[i];
      const next = messages[i + 1];
      if (m.blocked || (m.role === "user" && next?.blocked)) continue;
      cleanHistory.push({ role: m.role, content: m.content });
    }
    const nextHistory = cleanHistory.slice(-8);

    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setSending(true);

    try {
      const res = await sendAgentChat({
        message: trimmed,
        history: nextHistory,
      });
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.reply,
          tools_called: res.tools_called,
          trace_id: res.trace_id,
          provider: res.provider,
          model: res.model,
          prompt_version: res.prompt_version,
          pii_redacted_count: res.pii_redacted_count,
          cost_inr: res.cost_inr,
          latency_ms: res.latency_ms,
          blocked: res.blocked,
        },
      ]);
      onRefreshOrders();
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: `Error calling agent: ${err instanceof Error ? err.message : "Unknown error"}`,
          blocked: true,
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  async function handleTestCacheHit() {
    if (sending) return;
    const demoPrompt =
      "Order TMT-1001 was 90 minutes late due to rain. What is Tomato's refund policy for this?";
    setMessages((prev) => [...prev, { role: "user", content: demoPrompt }]);
    setSending(true);
    try {
      const res = await triggerCacheHitDemo({
        message: demoPrompt,
        prime_if_miss: true,
      });
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.reply,
          trace_id: res.trace_id,
          provider: res.provider,
          model: res.model,
          prompt_version: res.prompt_version,
          pii_redacted_count: res.pii_redacted_count,
          cache_hit: res.cache_hit,
          primed: res.primed,
          cost_inr: res.cost_inr,
          latency_ms: res.latency_ms,
          blocked: false,
        },
      ]);
      onRefreshOrders();
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: `Cache demo failed: ${err instanceof Error ? err.message : "Unknown error"}`,
          blocked: true,
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
      {/* Chat Panel */}
      <div className="card flex h-[72vh] flex-col overflow-hidden lg:col-span-2">
        <div className="border-b border-slate-200 px-5 py-4 dark:border-slate-800">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <div className="rounded-xl bg-tomato-500/10 p-2 text-tomato-500">
                <Bot className="h-4 w-4" />
              </div>
              <div>
                <h2 className="text-sm font-semibold text-slate-900 dark:text-white">
                  Tomato Refund-Resolution Agent (M8)
                </h2>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  Routed 100% through <code className="font-mono">POST /v1/chat/completions</code>{" "}
                  with live Prompt Registry version
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={handleClearChat}
              disabled={sending || messages.length <= 1}
              className="btn-secondary py-1.5 text-xs"
              title="Reset conversation history"
            >
              <Trash2 className="h-3.5 w-3.5" />
              Clear Chat
            </button>
          </div>

          {/* Quick Scenario Pills */}
          <div className="mt-3 flex flex-wrap gap-1.5">
            <button
              disabled={sending}
              onClick={handleTestCacheHit}
              className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-50 px-2.5 py-1 text-[11px] font-semibold text-amber-800 transition hover:bg-amber-100 disabled:opacity-50 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-300 dark:hover:bg-amber-500/20"
            >
              <Zap className="h-3 w-3" />
              Test Cache Hit (Repeat TMT-1001)
            </button>
            {QUICK_SCENARIOS.map((sc) => (
              <button
                key={sc.label}
                disabled={sending}
                onClick={() => sendPrompt(sc.prompt)}
                className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-700 transition hover:border-tomato-500 hover:text-tomato-500 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300"
              >
                {sc.label}
              </button>
            ))}
          </div>
        </div>

        {/* Messages */}
        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {messages.map((msg, idx) => (
            <div
              key={idx}
              className={`flex gap-3 ${msg.role === "user" ? "justify-end" : "justify-start"}`}
            >
              {msg.role === "assistant" && (
                <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-tomato-500/15 text-tomato-500">
                  <Bot className="h-4 w-4" />
                </div>
              )}

              <div
                className={`max-w-[85%] space-y-2 rounded-2xl px-4 py-3 text-sm ${
                  msg.role === "user"
                    ? "bg-tomato-500 text-white"
                    : msg.blocked
                    ? "border border-rose-300 bg-rose-50 text-rose-800 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-200"
                    : "border border-slate-200 bg-slate-50 text-slate-800 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-100"
                }`}
              >
                <p className="whitespace-pre-wrap leading-relaxed">{msg.content}</p>

                {/* Tool Calls Inspector */}
                {msg.tools_called && msg.tools_called.length > 0 && (
                  <div className="space-y-1.5 border-t border-slate-200/80 pt-2 dark:border-slate-700">
                    {msg.tools_called.map((tc, tIdx) => (
                      <div
                        key={tIdx}
                        className="rounded-xl border border-slate-200 bg-white p-2 text-[11px] dark:border-slate-700 dark:bg-slate-950/70"
                      >
                        <div className="flex items-center gap-1.5 font-mono font-semibold text-blue-600 dark:text-blue-400">
                          <Wrench className="h-3 w-3" />
                          {tc.name}({JSON.stringify(tc.arguments)})
                        </div>
                        <p className="mt-1 truncate font-mono text-slate-500">
                          → {JSON.stringify(tc.result).slice(0, 140)}
                        </p>
                      </div>
                    ))}
                  </div>
                )}

                {/* Gateway Telemetry Badges */}
                {msg.role === "assistant" && (msg.trace_id || msg.provider) && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-1 text-[11px]">
                    {msg.cache_hit && (
                      <span className="badge border border-amber-300/70 bg-amber-500/15 font-semibold text-amber-700 dark:border-amber-500/40 dark:text-amber-300">
                        <Zap className="h-3 w-3" />
                        CACHE HIT{msg.primed ? " (warmed + repeated)" : ""}
                      </span>
                    )}
                    {msg.provider && (
                      <span className="badge bg-slate-200/70 font-mono text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        {msg.provider} · {msg.model}
                      </span>
                    )}
                    {msg.prompt_version && (
                      <span className="badge bg-indigo-500/10 font-mono text-indigo-600 dark:text-indigo-300">
                        <Sparkles className="h-3 w-3" />
                        {msg.prompt_version}
                      </span>
                    )}
                    {(msg.pii_redacted_count || 0) > 0 && (
                      <span className="badge bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
                        <ShieldCheck className="h-3 w-3" />
                        {msg.pii_redacted_count} PII Masked
                      </span>
                    )}
                    {typeof msg.cost_inr === "number" && (
                      <span className="badge bg-slate-200/70 font-mono text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        ₹{msg.cost_inr.toFixed(6)} · {msg.latency_ms?.toFixed(0)}ms
                      </span>
                    )}
                    {msg.trace_id && (
                      <button
                        onClick={() => onViewTrace(msg.trace_id!)}
                        className="inline-flex items-center gap-0.5 rounded-full bg-tomato-500/10 px-2.5 py-0.5 font-mono font-medium text-tomato-600 transition hover:bg-tomato-500/20 dark:text-tomato-400"
                      >
                        View Trace
                        <ArrowUpRight className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                )}
              </div>

              {msg.role === "user" && (
                <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                  <User className="h-4 w-4" />
                </div>
              )}
            </div>
          ))}

          {sending && (
            <div className="flex items-center gap-2 text-xs text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin text-tomato-500" />
              Calling Tomato Gateway & executing order tools...
            </div>
          )}
        </div>

        {/* Input */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            sendPrompt(input);
          }}
          className="flex items-center gap-2 border-t border-slate-200 p-4 dark:border-slate-800"
        >
          <input
            className="input-field flex-1"
            placeholder="e.g. Order TMT-1001 was 90 minutes late, please refund me. My phone is 9876543210"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={sending}
          />
          <button type="submit" className="btn-primary px-4" disabled={sending || !input.trim()}>
            <Send className="h-4 w-4" />
            Send
          </button>
        </form>
      </div>

      {/* Live Mock Orders Side Panel */}
      <div className="card flex h-[72vh] flex-col overflow-hidden">
        <div className="border-b border-slate-200 px-5 py-4 dark:border-slate-800">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-900 dark:text-white">
            <Package className="h-4 w-4 text-tomato-500" />
            Mock Orders DB (Live)
          </h3>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Updates automatically when agent executes tool calls
          </p>
        </div>
        <div className="flex-1 space-y-3 overflow-y-auto p-4">
          {orders.map((order) => (
            <div
              key={order.id}
              className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3 text-xs dark:border-slate-800 dark:bg-slate-900/60"
            >
              <div className="flex items-center justify-between">
                <span className="font-mono font-bold text-slate-900 dark:text-white">
                  {order.order_number}
                </span>
                <span
                  className={`badge ${
                    order.refund_status === "refunded"
                      ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                      : order.refund_status === "escalated"
                      ? "bg-amber-500/15 text-amber-700 dark:text-amber-300"
                      : "bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300"
                  }`}
                >
                  {order.refund_status}
                </span>
              </div>
              <p className="mt-1 font-medium text-slate-700 dark:text-slate-200">
                {order.restaurant_name} · ₹{order.total_amount_inr.toFixed(0)}
              </p>
              <p className="mt-0.5 text-[11px] text-slate-500">
                Status: <span className="font-mono">{order.status}</span> · Eligible:{" "}
                <span className={order.refund_eligible ? "text-emerald-500" : "text-rose-400"}>
                  {order.refund_eligible ? "Yes" : "No"}
                </span>
              </p>
              {order.refund_amount_inr > 0 && (
                <p className="mt-1 font-mono text-[11px] text-emerald-600 dark:text-emerald-400">
                  Refunded: ₹{order.refund_amount_inr.toFixed(2)}
                </p>
              )}
              {order.notes && (
                <p className="mt-1 text-[11px] text-slate-400">{order.notes}</p>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
