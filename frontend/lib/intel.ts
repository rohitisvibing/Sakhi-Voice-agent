"use client";

import { createContext, useContext } from "react";
import { useQuery } from "@tanstack/react-query";
import { request } from "@/services/api";

/* ---------- shapes (mirror backend/app/telemetry) ---------- */
export type Track = "user_speech" | "stt" | "llm" | "orchestration" | "tts" | "playback" | "state" | "eval" | "turn";
export type Severity = "info" | "warning" | "failure" | "critical";

export interface Span {
  span_id: string;
  trace_id: string;
  parent_id: string | null;
  turn_id: string | null;
  track: Track;
  name: string;
  start: number;
  end: number | null;
  status: "ok" | "error" | "cancelled" | "unavailable";
  provider: string | null;
  model: string | null;
  input: string | null;
  output: string | null;
  attrs: Record<string, unknown>;
  error: string | null;
  cost_usd: number | null;
}

export interface Finding {
  id: string;
  rule: string;
  category: string;
  stage: string;
  kind: "confirmed" | "suspected_root_cause" | "symptom";
  severity: Severity;
  title: string;
  origin_span_id: string | null;
  related_span_ids: string[];
  turns: string[];
  evidence: string[];
  downstream: string[];
  business_impact: string | null;
  confidence: number;
  recommendation: string | null;
  root_id: string | null;
  evaluator_version: string;
}

export interface Evaluation {
  id: string;
  dimension: string;
  result: "pass" | "partial" | "fail" | "n/a";
  rubric: string;
  evidence: string[];
  turns: string[];
  evaluator: "rule" | "llm";
  evaluator_version: string;
  confidence: number | null;
  recommendation: string | null;
}

export interface Review {
  id: string;
  target_id: string;
  target_type: "finding" | "evaluation";
  verdict: "confirm" | "reject" | "rescore";
  result: Evaluation["result"] | null;
  note: string | null;
  reviewer: string;
  created_at: string;
}

export interface Stat {
  n: number;
  avg: number | null;
  p50: number | null;
  p95: number | null;
}

export interface Summary {
  conversation_id: string;
  title: string;
  story?: string;
  agent_type: string;
  objective: string;
  mode: string;
  state: string;
  started_at: string | null;
  duration_s: number | null;
  language: string | null;
  model: string | null;
  prompt_version: string | null;
  lines: { agent: number; other: number };
  response_ms: Stat;
  stage_ms: { stt: Stat; llm: Stat; tts: Stat };
  interruptions: { cut_off: number; lines: number };
  cost_usd: number | null;
  cost_coverage: { with_cost: number; llm_calls: number };
  tokens: { input: number; output: number };
  outcome: "achieved" | "partial" | "not_achieved" | "unknown";
  human_interventions: number;
  primary_failure: string | null;
  primary_stage: string | null;
  findings: Record<Severity, number>;
  score: number | null;
  telemetry: string;
  synthetic: boolean;
  llm_eval?: string;
}

export interface Line {
  id: string;
  kind: "speech" | "instruction" | "event" | "approval";
  speaker: "agent" | "counterparty" | "user" | "system";
  name: string | null;
  text: string;
  en: string | null;
  language: string | null;
  ts: number;
  interrupted: boolean;
}

export interface ConversationView {
  summary: Summary;
  findings: Finding[];
  evaluations: Evaluation[];
  reviews: Review[];
  references: { id: string; event_id: string; text: string; wer: number; cer: number; reviewer: string }[];
  availability: Record<string, string>;
  spans: Span[];
  transcript: Line[];
  turns: { id: string; start: number; end: number }[];
  objective: string;
  title: string;
  targets: { label: string; value: number; direction: string }[];
  limits: { label: string; value: number; direction: string }[];
  report: { final_outcome: string; objective_achieved: boolean; criteria: { criterion: string; met: boolean }[] } | null;
  evaluator_version: string;
  score_rule: string;
}

export interface Row {
  conversation_id: string;
  title: string | null;
  story?: string;
  agent_type?: string;
  objective?: string;
  mode: string;
  started_at: string | null;
  duration_s?: number | null;
  language?: string | null;
  model?: string | null;
  outcome: Summary["outcome"];
  score?: number | null;
  primary_failure?: string | null;
  primary_stage?: string | null;
  cost_usd?: number | null;
  response_ms?: number | null;
  response_p95?: number | null;
  prompt_version?: string | null;
  telemetry: string;
  synthetic?: boolean;
  findings: Partial<Record<Severity, number>>;
}

export interface Overview {
  conversations: number;
  successful: number;
  failed: number;
  unknown: number;
  completion_rate: number | null;
  response_ms: { avg: number | null; p95: number | null; n: number };
  stage_ms: Record<"stt" | "llm" | "tts", { avg: number | null; n: number }>;
  duration_s: { avg: number | null; n: number };
  interruption_rate: { value: number | null; lines: number };
  cost_usd: { per_conversation: number | null; per_success: number | null; n: number };
  failures_by_stage: Record<string, number>;
  trend: { day: string; conversations: number; completion: number | null; latency: number | null }[];
  facets?: Record<string, string[]>;
}

export interface FailureGroup {
  category: string;
  stage: string;
  count: number;
  conversations: string[];
  failed_outcomes: number;
  severity: Severity;
  languages: Record<string, number>;
  models: Record<string, number>;
  prompts: Record<string, number>;
  example: string;
  recommendation: string | null;
}

/* ---------- tracks: greys only. Each track has its own labelled row, so colour never carries identity;
   her speech is white and theirs grey. Red and amber are kept for problems. ---------- */
export const TRACKS: { id: Track; label: string; color: string; hint: string }[] = [
  { id: "user_speech", label: "Their speech", color: "#9e9e9e", hint: "When the other side spoke (voice activity, or the meeting's own speaker events)" },
  { id: "stt", label: "Recognition", color: "#d4d4d4", hint: "Speech to text: from end of speech to the final transcript" },
  { id: "llm", label: "Model", color: "#f0f0f0", hint: "LLM calls: planning her line, notes, translation fallback, evaluation" },
  { id: "orchestration", label: "Orchestration", color: "#bdbdbd", hint: "Safety checks, approvals, nudges, translation, meeting bot, server handovers" },
  { id: "tts", label: "Synthesis", color: "#d4d4d4", hint: "Text to speech: from request to the last audio chunk" },
  { id: "playback", label: "Her speech", color: "#ffffff", hint: "When her voice played, until the player confirmed the end or it was cut off" },
  { id: "state", label: "Conversation state", color: "#8f8f8f", hint: "Where the negotiation stood, from the notes model" },
  { id: "eval", label: "Findings", color: "#8f8f8f", hint: "Diagnosed problems, placed where they originate" },
];
export const trackOf = (id: string) => TRACKS.find((t) => t.id === id);
export const SEV_COLOR: Record<Severity, string> = { info: "#8f8f8f", warning: "#f2c25a", failure: "#f07c86", critical: "#ff5c6c" };
export const SEV_LABEL: Record<Severity, string> = { info: "Info", warning: "Warning", failure: "Failure", critical: "Critical" };

const NAMES: Record<string, string> = {
  stt_entity_error: "Misheard amount", translation_error: "Wrong amount in translation", limit_leak: "Leaked your limit", acted_on_wrong_amount: "Acted on a misheard amount", high_latency: "Slow response",
  delayed_speech_generation: "Slow speech start", provider_stall: "Model stalled", provider_retry: "Model retried",
  provider_error: "Provider error", rate_limit: "Rate limited", network_failure: "Network failure", stt_outage: "Couldn't hear",
  missed_interruption: "Talked over them", premature_turn: "Spoke too early", interrupted: "Cut off", overlapping_speech: "Overlapping speech",
  excessive_silence: "Long silence", tts_language_mismatch: "Voice language mismatch", instruction_violation_prevented: "Rule break caught",
  fallback_reply: "Fallback reply", language_mismatch: "Wrong language", repetition: "Repeated herself", unexpected_transition: "Went backwards",
  stalled_conversation: "Stalled", unnecessary_escalation: "Needless approval request", no_outcome: "No outcome recorded",
  objective_not_met: "Objective not met", abandonment: "Abandoned", context_loss: "Lost context", hallucination: "Unsupported claim",
  intent_misread: "Misread intent", irrelevant_response: "Irrelevant reply", wrong_strategy: "Weak strategy", instruction_violation: "Broke an instruction",
  eval: "Business outcome", stt: "Recognition", llm: "Model", tts: "Synthesis", user_speech: "Their speech", playback: "Her speech", turn: "Turn-taking",
};
export const human = (s: string | null | undefined) => (s ? (NAMES[s] ?? s.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase())) : "—");
export const ms = (v: number | null | undefined) => (v == null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`);
export const usd = (v: number | null | undefined) => (v == null ? "—" : v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(3)}`);
export const pct = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v * 100)}%`);
export const OUTCOME: Record<Summary["outcome"], { label: string; color: string }> = {
  achieved: { label: "Achieved", color: "#7ed7ae" },
  partial: { label: "Partly", color: "#f2c25a" },
  not_achieved: { label: "Not achieved", color: "#f07c86" },
  unknown: { label: "Unknown", color: "#8f8f8f" },
};

/* ---------- where data comes from: the admin API, or the static synthetic demo ---------- */
export const IntelBase = createContext<{ demo: boolean; base: string }>({ demo: false, base: "/intelligence" });
export const useIntel = () => useContext(IntelBase);

interface DemoIndex {
  rows: Row[];
  overview: Overview;
  failures: { total: number; groups: FailureGroup[] };
}
const demoIndex = () => fetch("/intel-demo/index.json", { cache: "no-store" }).then((r) => r.json() as Promise<DemoIndex>);

export type Filters = { days?: string; model?: string; language?: string; prompt?: string; agent?: string };
const qs = (f: Filters) => {
  const p = new URLSearchParams(Object.entries(f).filter(([, v]) => v) as [string, string][]);
  return p.toString() ? `?${p}` : "";
};

export function useAdmin() {
  const { demo } = useIntel();
  return useQuery({ queryKey: ["intel-me"], queryFn: () => request<{ admin: boolean }>("/api/intel/me"), enabled: !demo, retry: false });
}

export function useOverview(f: Filters) {
  const { demo } = useIntel();
  return useQuery({
    queryKey: ["intel-overview", demo, f],
    queryFn: async (): Promise<Overview> => (demo ? (await demoIndex()).overview : request<Overview>(`/api/intel/overview${qs(f)}`)),
  });
}

export function useRows(f: Filters) {
  const { demo } = useIntel();
  return useQuery({
    queryKey: ["intel-rows", demo, f],
    queryFn: async (): Promise<Row[]> => (demo ? (await demoIndex()).rows : (await request<{ rows: Row[] }>(`/api/intel/conversations${qs(f)}`)).rows),
  });
}

export function useFailures(f: Filters) {
  const { demo } = useIntel();
  return useQuery({
    queryKey: ["intel-failures", demo, f],
    queryFn: async () => (demo ? (await demoIndex()).failures : request<{ total: number; groups: FailureGroup[] }>(`/api/intel/failures${qs(f)}`)),
  });
}

export function useConversationView(id: string) {
  const { demo } = useIntel();
  return useQuery({
    queryKey: ["intel-conv", demo, id],
    queryFn: async (): Promise<ConversationView> => {
      if (demo) {
        if (!/^demo-[a-z0-9-]+$/.test(id)) throw new Error("Not a demo conversation.");
        const r = await fetch(`/intel-demo/${id}.json`, { cache: "no-store" });
        if (!r.ok) throw new Error("This demo conversation doesn't exist.");
        return r.json();
      }
      return request<ConversationView>(`/api/intel/conversations/${id}`);
    },
    staleTime: 60_000,
  });
}

export const intelApi = {
  review: (id: string, body: { target_id: string; target_type: "finding" | "evaluation"; verdict: Review["verdict"]; result?: string; note?: string }) =>
    request<Review>(`/api/intel/conversations/${id}/reviews`, { method: "POST", body: JSON.stringify(body) }),
  reference: (id: string, body: { event_id: string; text: string }) =>
    request<{ wer: number; cer: number }>(`/api/intel/conversations/${id}/references`, { method: "POST", body: JSON.stringify(body) }),
  reanalyse: (id: string) => request<ConversationView>(`/api/intel/conversations/${id}/analyse`, { method: "POST" }),
};
