"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, CircleSlash, Info, RotateCw, X } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import {
  human,
  intelApi,
  ms,
  OUTCOME,
  SEV_COLOR,
  SEV_LABEL,
  TRACKS,
  trackOf,
  usd,
  useConversationView,
  useIntel,
  type ConversationView,
  type Evaluation,
  type Finding,
  type Line,
  type Span,
  type Track,
} from "@/lib/intel";
import { cn } from "@/lib/utils";
import { Empty } from "./Shell";
import { Timeline, type Focus } from "./Timeline";

const KIND: Record<Finding["kind"], string> = { confirmed: "Confirmed", suspected_root_cause: "Suspected root cause", symptom: "Downstream symptom" };
const RESULT: Record<Evaluation["result"], { label: string; color: string }> = {
  pass: { label: "Pass", color: "#1d7a4c" },
  partial: { label: "Partial", color: "#9a6200" },
  fail: { label: "Fail", color: "#c0283a" },
  "n/a": { label: "n/a", color: "#8f8f8f" },
};

export function Debugger({ id }: { id: string }) {
  const q = useConversationView(id);
  const { base } = useIntel();
  if (q.isPending) return <Empty title="Loading the conversation…" body="Analysing it if this is the first time it's opened. That can take a few seconds." />;
  if (q.isError) return <Empty title="Couldn't open this conversation" body={(q.error as Error).message}><Link href={`${base}/conversations`} className="text-ink underline decoration-ink-3 underline-offset-4 hover:decoration-ink">Back to conversations</Link></Empty>;
  return <Workspace id={id} view={q.data} />;
}

function Workspace({ id, view }: { id: string; view: ConversationView }) {
  const { base } = useIntel();
  // Open on the primary problem, so the first view already answers "what went wrong".
  const [first] = useState(() => primaryOf(view));
  const [spanId, setSpanId] = useState<string | null>(first?.origin_span_id ?? null);
  const [findingId, setFindingId] = useState<string | null>(first?.id ?? null);
  const [focus, setFocus] = useState<Focus | null>(() => {
    const s = first?.origin_span_id ? view.spans.find((x) => x.span_id === first.origin_span_id) : null;
    if (!s) return null;
    const turn = view.turns.find((t) => t.id === s.turn_id);
    const a = Math.min(s.start, turn?.start ?? s.start);
    return { start: a, end: Math.max(s.end ?? s.start, turn?.end ?? s.start, a + 1500), key: 0 };
  });
  const [hidden, setHidden] = useState<Set<Track>>(new Set());
  const [sevFilter, setSevFilter] = useState<"all" | "problems">("problems");
  const spanById = useMemo(() => new Map(view.spans.map((s) => [s.span_id, s])), [view.spans]);
  const t0 = useMemo(() => Math.min(...view.spans.map((s) => s.start)), [view.spans]);

  const focusSpan = useCallback(
    (s: Span | undefined) => {
      if (!s) return;
      const turn = view.turns.find((t) => t.id === s.turn_id);
      const a = Math.min(s.start, turn?.start ?? s.start);
      const b = Math.max(s.end ?? s.start, turn?.end ?? s.start);
      setFocus({ start: a, end: Math.max(b, a + 1500), key: Date.now() });
    },
    [view.turns],
  );
  const selectFinding = useCallback(
    (fid: string) => {
      setFindingId(fid);
      const f = view.findings.find((x) => x.id === fid);
      if (f?.origin_span_id) {
        setSpanId(f.origin_span_id);
        focusSpan(spanById.get(f.origin_span_id));
      }
    },
    [view.findings, spanById, focusSpan],
  );
  const selectLine = (l: Line) => {
    const s = view.spans.find((x) => x.attrs.line === l.id && x.track !== "turn") ?? view.spans.find((x) => x.turn_id === l.id && x.track === "stt") ?? view.spans.find((x) => x.track === "stt" && x.output === l.text);
    if (s) {
      setSpanId(s.span_id);
      setFindingId(null);
      focusSpan(s);
    } else {
      setFocus({ start: l.ts - 4000, end: l.ts + 4000, key: Date.now() });
    }
  };

  const selectedLine = spanId ? (spanById.get(spanId)?.attrs.line as string | undefined) : undefined;
  return (
    <div className="flex h-dvh min-h-0 flex-col">
      <Header id={id} view={view} base={base} />
      <div className="flex min-h-0 flex-1">
        <TranscriptPane view={view} selectedLine={selectedLine} onLine={selectLine} t0={t0} />
        <main className="min-w-0 flex-1 overflow-y-auto px-5 py-4">
          <TrackFilter hidden={hidden} setHidden={setHidden} availability={view.availability} />
          <Timeline view={view} selected={spanId} onSelect={(s) => { setSpanId(s); setFindingId(null); }} findingId={findingId} onFinding={selectFinding} focus={focus} hidden={hidden} />
          <TurnChips view={view} onTurn={(t) => setFocus({ start: t.start, end: t.end, key: Date.now() })} />
          <RootCauses view={view} findingId={findingId} onFinding={selectFinding} sevFilter={sevFilter} setSevFilter={setSevFilter} />
          <Evaluations id={id} view={view} />
        </main>
        <Inspector id={id} view={view} span={spanId ? spanById.get(spanId) ?? null : null} finding={view.findings.find((f) => f.id === findingId) ?? null} onFinding={selectFinding} onSpan={(sid) => { setSpanId(sid); focusSpan(spanById.get(sid)); }} t0={t0} />
      </div>
    </div>
  );
}

function primaryOf(view: ConversationView): Finding | undefined {
  const roots = view.findings.filter((f) => f.kind !== "symptom" && f.severity !== "info" && f.stage !== "eval");
  return [...roots].sort((a, b) => sevRank(b) - sevRank(a))[0];
}

const sevRank = (f: Finding) => ({ info: 0, warning: 1, failure: 2, critical: 3 })[f.severity] + (f.kind === "confirmed" ? 0.5 : 0);

function Header({ id, view, base }: { id: string; view: ConversationView; base: string }) {
  const s = view.summary;
  const o = OUTCOME[s.outcome];
  const primary = view.findings.find((f) => f.category === s.primary_failure && f.kind !== "symptom");
  return (
    <header className="border-b border-line px-5 pt-4 pb-3">
      <div className="flex items-center gap-2 text-meta text-ink-3">
        <Link href={`${base}/conversations`} className="inline-flex items-center gap-1 hover:text-ink-2">
          <ArrowLeft className="size-3.5" aria-hidden /> Conversations
        </Link>
        <span aria-hidden>/</span>
        <span className="truncate tabular">{id}</span>
        {s.synthetic && <span className="rounded bg-warning/15 px-1.5 py-0.5 text-[11px] text-warning">Synthetic</span>}
      </div>
      <div className="mt-1.5 flex flex-wrap items-baseline gap-x-6 gap-y-2">
        <h1 className="text-title font-medium text-ink">{s.story ?? view.title}</h1>
        <p className="text-body text-ink-2">{view.objective}</p>
      </div>
      <dl className="mt-3 flex flex-wrap gap-x-6 gap-y-2 text-meta">
        <Fact label="Outcome">
          <span className="inline-flex items-center gap-1.5">
            <span className="size-2 rounded-full" style={{ background: o.color }} aria-hidden />
            {o.label}
          </span>
        </Fact>
        <Fact label="Score" tip={view.score_rule}>
          {s.score ?? "—"}
        </Fact>
        <Fact label="Primary failure">
          {primary ? (
            <span style={{ color: SEV_COLOR[primary.severity] }}>{human(primary.category)}</span>
          ) : (
            <span className="text-ink-2">None</span>
          )}
        </Fact>
        <Fact label="Response p50 / p95">
          {ms(s.response_ms.p50)} / {ms(s.response_ms.p95)}
        </Fact>
        <Fact label="Duration">{s.duration_s == null ? "—" : `${Math.round(s.duration_s)} s`}</Fact>
        <Fact label="Language">{s.language ?? "—"}</Fact>
        <Fact label="Model">{s.model ?? "—"}</Fact>
        <Fact label="Cost" tip="Model cost reported by OpenRouter for this conversation's calls. Speech costs aren't reported per request.">
          {usd(s.cost_usd)} <span className="text-ink-3">({s.tokens.input.toLocaleString()} in / {s.tokens.output.toLocaleString()} out tokens)</span>
        </Fact>
        <Fact label="You stepped in">{s.human_interventions}×</Fact>
      </dl>
    </header>
  );
}

function Fact({ label, tip, children }: { label: string; tip?: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="flex items-center gap-1 text-[11px] text-ink-3">
        {label}
        {tip && (
          <Tooltip>
            <TooltipTrigger aria-label={`About ${label}`} className="rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
              <Info className="size-3" aria-hidden />
            </TooltipTrigger>
            <TooltipContent className="max-w-xs text-meta">{tip}</TooltipContent>
          </Tooltip>
        )}
      </dt>
      <dd className="mt-0.5 text-ink tabular">{children}</dd>
    </div>
  );
}

function TrackFilter({ hidden, setHidden, availability }: { hidden: Set<Track>; setHidden: (s: Set<Track>) => void; availability: Record<string, string> }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-1.5" role="group" aria-label="Show tracks">
      {TRACKS.map((t) => {
        const on = !hidden.has(t.id);
        return (
          <Tooltip key={t.id}>
            <TooltipTrigger
              aria-pressed={on}
              onClick={() => {
                const n = new Set(hidden);
                if (on) n.add(t.id);
                else n.delete(t.id);
                setHidden(n);
              }}
              className={cn("inline-flex h-7 items-center gap-1.5 rounded-full px-2.5 text-[11px] ring-1 ring-line transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora", on ? "text-ink" : "text-ink-3 opacity-60")}
            >
              <span className="size-2 rounded-sm" style={{ background: t.color }} aria-hidden />
              {t.label}
              {availability[t.id] && availability[t.id] !== "measured" && <span className="text-ink-3">({availability[t.id].split(" (")[0]})</span>}
            </TooltipTrigger>
            <TooltipContent className="max-w-xs text-meta">{t.hint}</TooltipContent>
          </Tooltip>
        );
      })}
    </div>
  );
}

function TurnChips({ view, onTurn }: { view: ConversationView; onTurn: (t: { start: number; end: number }) => void }) {
  if (view.turns.length < 2) return null;
  return (
    <div className="mt-3 flex flex-wrap items-center gap-1.5 text-[11px]">
      <span className="text-ink-3">Zoom to exchange</span>
      {view.turns.map((t, i) => (
        <button key={t.id} type="button" onClick={() => onTurn(t)} className="h-6 rounded-md px-2 text-ink-2 ring-1 ring-line hover:bg-elevated hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora tabular">
          {t.id === "opening" ? "Opening" : `#${i}`}
        </button>
      ))}
    </div>
  );
}

function TranscriptPane({ view, selectedLine, onLine, t0 }: { view: ConversationView; selectedLine?: string; onLine: (l: Line) => void; t0: number }) {
  const flagged = useMemo(() => {
    const m = new Map<string, Finding>();
    // A finding marks the line it's about: the last one it names (her reply, or their misheard line).
    for (const f of view.findings) {
      const t = f.turns.at(-1);
      if (t && (!m.has(t) || sevRank(f) > sevRank(m.get(t)!))) m.set(t, f);
    }
    return m;
  }, [view.findings]);
  const refs = new Map(view.references.map((r) => [r.event_id, r]));
  const lines = view.transcript.filter((l) => l.kind !== "event" || l.text.length < 120);
  const sel = useRef<HTMLLIElement>(null);
  useEffect(() => sel.current?.scrollIntoView({ block: "nearest", behavior: "smooth" }), [selectedLine]);
  return (
    <aside aria-label="Transcript" className="hidden w-80 shrink-0 overflow-y-auto border-r border-line xl:block">
      <p className="sticky top-0 z-10 border-b border-line bg-bg/80 backdrop-blur-sm px-4 py-2 text-meta text-ink-3">Transcript. Click a line to find it on the timeline.</p>
      <ol className="px-2 py-2">
        {lines.map((l) => {
          const f = flagged.get(l.id);
          const ref = refs.get(l.id);
          const who = l.speaker === "agent" ? "Sakhi" : l.speaker === "user" ? (l.kind === "speech" ? (l.name ?? "Principal") : "You") : l.speaker === "system" ? "" : (l.name ?? "Them");
          const on = selectedLine === l.id;
          if (l.kind === "event") return <li key={l.id} className="px-2 py-1 text-center text-[11px] text-ink-3">{l.text}</li>;
          return (
            <li key={l.id} ref={on ? sel : undefined}>
              <button type="button" onClick={() => onLine(l)} className={cn("w-full rounded-md px-2 py-1.5 text-left transition-colors hover:bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora", on && "bg-elevated")}>
                <span className="flex items-center gap-1.5 text-[11px] text-ink-3">
                  <span className="size-1.5 rounded-full" style={{ background: l.speaker === "agent" ? trackOf("playback")!.color : l.speaker === "counterparty" ? trackOf("user_speech")!.color : "#8f8f8f" }} aria-hidden />
                  {who}
                  {l.kind === "instruction" && <span>nudge</span>}
                  {l.kind === "approval" && <span>decision</span>}
                  <span className="tabular">{Math.max(0, (l.ts - t0) / 1000).toFixed(1)} s</span>
                  {l.interrupted && <span>cut off</span>}
                  {f && (
                    <span className="ml-auto rounded px-1 text-[10px]" style={{ color: SEV_COLOR[f.severity], background: `${SEV_COLOR[f.severity]}1f` }}>
                      {human(f.category)}
                    </span>
                  )}
                </span>
                <span className={cn("mt-0.5 block text-meta", l.kind === "speech" ? "text-ink" : "text-ink-2")}>{l.text}</span>
                {l.en && <span className="mt-0.5 block text-[11px] text-ink-3">{l.en}</span>}
                {ref && (
                  <span className="mt-1 block rounded bg-success/10 px-1.5 py-1 text-[11px] text-success">
                    Verified: {ref.text} (WER {Math.round(ref.wer * 100)}%, CER {Math.round(ref.cer * 100)}%)
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ol>
    </aside>
  );
}

function FindingBadge({ f }: { f: Finding }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5 text-[11px]">
      <span className="rounded px-1.5 py-0.5" style={{ color: SEV_COLOR[f.severity], background: `${SEV_COLOR[f.severity]}1f` }}>
        {SEV_LABEL[f.severity]}
      </span>
      <span className="rounded px-1.5 py-0.5 text-ink-2 ring-1 ring-line">
        {KIND[f.kind]}
        {f.kind !== "confirmed" && `, ${Math.round(f.confidence * 100)}% confidence`}
      </span>
      <span className="text-ink-3">
        {f.stage === "eval" ? "Business outcome" : (trackOf(f.stage)?.label ?? human(f.stage))}, found by {f.rule === "llm-evaluator" ? "the LLM evaluator" : "a rule"}
      </span>
    </span>
  );
}

function RootCauses({ view, findingId, onFinding, sevFilter, setSevFilter }: { view: ConversationView; findingId: string | null; onFinding: (id: string) => void; sevFilter: "all" | "problems"; setSevFilter: (v: "all" | "problems") => void }) {
  const roots = view.findings
    .filter((f) => f.kind !== "symptom")
    .filter((f) => sevFilter === "all" || f.severity !== "info")
    .sort((a, b) => (a.stage === "eval" ? 1 : 0) - (b.stage === "eval" ? 1 : 0) || sevRank(b) - sevRank(a));
  return (
    <section aria-labelledby="rca" className="mt-8">
      <div className="flex items-center justify-between">
        <h2 id="rca" className="text-body font-medium text-ink">
          What went wrong
        </h2>
        <label className="flex items-center gap-1.5 text-meta text-ink-3">
          Show
          <select value={sevFilter} onChange={(e) => setSevFilter(e.target.value as "all" | "problems")} className="h-7 rounded-md bg-surface px-2 text-meta text-ink ring-1 ring-line focus:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
            <option value="problems">Problems</option>
            <option value="all">Everything, incl. info</option>
          </select>
        </label>
      </div>
      <p className="mt-0.5 text-meta text-ink-3">Root causes first, each followed by what it&apos;s believed to have caused. &ldquo;Suspected&rdquo; means inferred, not proven.</p>
      {roots.length === 0 ? (
        <p className="mt-4 text-meta text-ink-2">Nothing was diagnosed in this conversation.</p>
      ) : (
        <ol className="mt-3 space-y-2">
          {roots.map((f) => {
            const symptoms = view.findings.filter((s) => s.root_id === f.id);
            const on = findingId === f.id || symptoms.some((s) => s.id === findingId);
            return (
              <li key={f.id}>
                <div className={cn("rounded-lg ring-1 ring-line transition-colors", on && "ring-2")} style={on ? { boxShadow: `0 0 0 1px ${SEV_COLOR[f.severity]}` } : undefined}>
                  <button type="button" onClick={() => onFinding(f.id)} className="w-full rounded-lg px-4 py-3 text-left hover:bg-elevated/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
                    <FindingBadge f={f} />
                    <p className="mt-1.5 text-body text-ink">{f.title}</p>
                    {f.evidence[0] && <p className="mt-0.5 text-meta text-ink-2">{f.evidence[0]}</p>}
                  </button>
                  {(symptoms.length > 0 || f.business_impact || f.recommendation) && (
                    <div className="space-y-2 border-t border-line px-4 py-3 text-meta">
                      {symptoms.map((s) => (
                        <button key={s.id} type="button" onClick={() => onFinding(s.id)} className="flex w-full items-start gap-2 text-left text-ink-2 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
                          <span>
                            <span className="text-ink-3">Then: </span>
                            {s.title}
                            {s.evidence[0] && <span className="block text-ink-3">{s.evidence[0]}</span>}
                          </span>
                        </button>
                      ))}
                      {f.business_impact && (
                        <p className="text-ink-2">
                          <span className="text-ink-3">Impact: </span>
                          {f.business_impact}
                        </p>
                      )}
                      {f.recommendation && (
                        <p className="text-ink">
                          <span className="text-ink-3">Fix: </span>
                          {f.recommendation}
                        </p>
                      )}
                    </div>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

function Evaluations({ id, view }: { id: string; view: ConversationView }) {
  const { demo } = useIntel();
  const reviews = new Map(view.reviews.filter((r) => r.target_type === "evaluation").map((r) => [r.target_id, r]));
  const rows = [...view.evaluations].sort((a, b) => (a.evaluator === b.evaluator ? 0 : a.evaluator === "rule" ? -1 : 1));
  return (
    <section aria-labelledby="evals" className="mt-10 pb-16">
      <h2 id="evals" className="text-body font-medium text-ink">
        Evaluations
      </h2>
      <p className="mt-0.5 text-meta text-ink-3">
        Each dimension uses the written rubric shown on hover. Rule results are measured; LLM results are a model&apos;s judgement of the transcript ({view.summary.llm_eval ?? "off"}).
      </p>
      <table className="mt-3 w-full border-collapse text-meta">
        <thead>
          <tr className="border-b border-line text-left text-ink-3">
            <th scope="col" className="py-2 pr-3 font-normal">Dimension</th>
            <th scope="col" className="py-2 pr-3 font-normal">Result</th>
            <th scope="col" className="py-2 pr-3 font-normal">By</th>
            <th scope="col" className="py-2 pr-3 font-normal">Evidence and improvement</th>
            {!demo && <th scope="col" className="py-2 font-normal">Review</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((e) => {
            const r = reviews.get(e.id);
            const shown = r?.verdict === "rescore" && r.result ? r.result : e.result;
            return (
              <tr key={e.id} className="border-b border-line/60 align-top">
                <td className="py-2 pr-3 text-ink">
                  <Tooltip>
                    <TooltipTrigger className="text-left underline decoration-line decoration-dotted underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">{human(e.dimension)}</TooltipTrigger>
                    <TooltipContent className="max-w-sm text-meta">{e.rubric}</TooltipContent>
                  </Tooltip>
                </td>
                <td className="py-2 pr-3 whitespace-nowrap">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="size-2 rounded-full" style={{ background: RESULT[shown].color }} aria-hidden />
                    {RESULT[shown].label}
                    {r && <span className="text-[11px] text-ink-3">({r.verdict === "rescore" ? `was ${RESULT[e.result].label}` : r.verdict === "confirm" ? "confirmed" : "rejected"})</span>}
                  </span>
                </td>
                <td className="py-2 pr-3 whitespace-nowrap text-ink-3">
                  {e.evaluator === "llm" ? "LLM" : "Rule"}
                  <span className="block text-[10px]">{e.evaluator_version}</span>
                </td>
                <td className="py-2 pr-3 text-ink-2">
                  {e.evidence.slice(0, 2).map((x, i) => (
                    <span key={i} className="block">
                      {x}
                    </span>
                  ))}
                  {e.recommendation && <span className="mt-0.5 block text-ink">{e.recommendation}</span>}
                </td>
                {!demo && (
                  <td className="py-2">
                    <ReviewButtons id={id} targetId={e.id} type="evaluation" />
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

function ReviewButtons({ id, targetId, type }: { id: string; targetId: string; type: "finding" | "evaluation" }) {
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: (v: { verdict: "confirm" | "reject" | "rescore"; result?: string }) => intelApi.review(id, { target_id: targetId, target_type: type, ...v }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["intel-conv"] }),
  });
  const btn = "grid size-7 place-items-center rounded-md text-ink-2 ring-1 ring-line hover:bg-elevated hover:text-ink disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora";
  return (
    <span className="inline-flex items-center gap-1">
      <button type="button" className={btn} disabled={m.isPending} onClick={() => m.mutate({ verdict: "confirm" })} aria-label="Confirm">
        <Check className="size-3.5" aria-hidden />
      </button>
      <button type="button" className={btn} disabled={m.isPending} onClick={() => m.mutate({ verdict: "reject" })} aria-label="Reject">
        <X className="size-3.5" aria-hidden />
      </button>
      {type === "evaluation" && (
        <select aria-label="Correct the result" disabled={m.isPending} defaultValue="" onChange={(e) => e.target.value && m.mutate({ verdict: "rescore", result: e.target.value })} className="h-7 rounded-md bg-surface px-1 text-[11px] text-ink ring-1 ring-line focus:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
          <option value="">Rescore</option>
          <option value="pass">Pass</option>
          <option value="partial">Partial</option>
          <option value="fail">Fail</option>
          <option value="n/a">n/a</option>
        </select>
      )}
      {m.isError && <span className="text-[11px] text-error">{(m.error as Error).message}</span>}
    </span>
  );
}

/* ---------------- inspector ---------------- */

function Inspector({ id, view, span, finding, onFinding, onSpan, t0 }: { id: string; view: ConversationView; span: Span | null; finding: Finding | null; onFinding: (id: string) => void; onSpan: (id: string) => void; t0: number }) {
  const [w, setW] = useState(360);
  const drag = useRef<{ x: number; w: number } | null>(null);
  return (
    <aside aria-label="Inspector" className="relative shrink-0 overflow-y-auto border-l border-line bg-surface/30" style={{ width: w }}>
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize inspector"
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === "ArrowLeft") setW((v) => Math.min(720, v + 24));
          if (e.key === "ArrowRight") setW((v) => Math.max(300, v - 24));
        }}
        onPointerDown={(e) => {
          drag.current = { x: e.clientX, w };
          (e.currentTarget as Element).setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => drag.current && setW(Math.min(720, Math.max(300, drag.current.w + drag.current.x - e.clientX)))}
        onPointerUp={() => (drag.current = null)}
        className="absolute inset-y-0 left-0 z-10 w-1.5 cursor-col-resize hover:bg-aurora/40 focus-visible:bg-aurora/60 focus-visible:outline-none"
      />
      <div className="px-4 py-4">
        {finding ? (
          <FindingDetail id={id} view={view} f={finding} onFinding={onFinding} onSpan={onSpan} />
        ) : span ? (
          <SpanDetail id={id} view={view} s={span} t0={t0} onFinding={onFinding} />
        ) : (
          <p className="text-meta text-ink-3">Select anything on the timeline, a line in the transcript, or a finding to inspect it.</p>
        )}
        {finding && span && (
          <div className="mt-6 border-t border-line pt-4">
            <SpanDetail id={id} view={view} s={span} t0={t0} onFinding={onFinding} compact />
          </div>
        )}
      </div>
    </aside>
  );
}

function FindingDetail({ id, view, f, onFinding, onSpan }: { id: string; view: ConversationView; f: Finding; onFinding: (id: string) => void; onSpan: (id: string) => void }) {
  const { demo } = useIntel();
  const root = f.root_id ? view.findings.find((x) => x.id === f.root_id) : null;
  const downstream = view.findings.filter((x) => f.downstream.includes(x.id));
  const review = view.reviews.find((r) => r.target_id === f.id);
  return (
    <div>
      <p className="text-[11px] text-ink-3">Finding</p>
      <h2 className="mt-1 text-body font-medium text-ink">{f.title}</h2>
      <div className="mt-2">
        <FindingBadge f={f} />
      </div>
      {review && (
        <p className="mt-2 text-[11px] text-ink-2">
          Reviewed: {review.verdict} by {review.reviewer}
        </p>
      )}
      {root && (
        <button type="button" onClick={() => onFinding(root.id)} className="mt-3 block text-left text-meta text-ink underline decoration-ink-3 underline-offset-4 hover:decoration-ink">
          Believed to follow from: {root.title}
        </button>
      )}
      <Block title="Evidence">
        <ul className="space-y-1">
          {f.evidence.map((e, i) => (
            <li key={i} className="text-ink-2">
              {e}
            </li>
          ))}
        </ul>
      </Block>
      {downstream.length > 0 && (
        <Block title="Downstream">
          {downstream.map((d) => (
            <button key={d.id} type="button" onClick={() => onFinding(d.id)} className="block text-left text-ink-2 hover:text-ink">
              {d.title}
            </button>
          ))}
        </Block>
      )}
      {f.business_impact && <Block title="Business impact">{f.business_impact}</Block>}
      {f.recommendation && <Block title="Recommended fix">{f.recommendation}</Block>}
      {f.related_span_ids.length > 0 && (
        <Block title="Related events">
          {f.related_span_ids.map((sid) => {
            const s = view.spans.find((x) => x.span_id === sid);
            return s ? (
              <button key={sid} type="button" onClick={() => onSpan(sid)} className="block text-left text-ink-2 hover:text-ink">
                {trackOf(s.track)?.label ?? s.track}: {s.name}
              </button>
            ) : null;
          })}
        </Block>
      )}
      <p className="mt-4 text-[10px] text-ink-3">
        {f.rule}, {f.evaluator_version}
      </p>
      {!demo && (
        <div className="mt-3">
          <ReviewButtons id={id} targetId={f.id} type="finding" />
        </div>
      )}
    </div>
  );
}

function SpanDetail({ id, view, s, t0, onFinding, compact }: { id: string; view: ConversationView; s: Span; t0: number; onFinding: (id: string) => void; compact?: boolean }) {
  const t = trackOf(s.track);
  const related = view.findings.filter((f) => f.origin_span_id === s.span_id || f.related_span_ids.includes(s.span_id));
  const attrs = Object.entries(s.attrs).filter(([k, v]) => v != null && k !== "usage" && typeof v !== "object");
  const usage = s.attrs.usage as Record<string, number> | undefined;
  return (
    <div>
      <p className="flex items-center gap-1.5 text-[11px] text-ink-3">
        <span className="size-2 rounded-sm" style={{ background: t?.color }} aria-hidden />
        {t?.label ?? human(s.track)} event
      </p>
      <h2 className="mt-1 text-body font-medium text-ink">{s.name}</h2>
      <dl className="mt-3 grid grid-cols-[7rem_1fr] gap-x-3 gap-y-1.5 text-meta">
        <dt className="text-ink-3">Status</dt>
        <dd className={cn("text-ink", s.status === "error" && "text-error")}>{s.status}</dd>
        <dt className="text-ink-3">Starts</dt>
        <dd className="text-ink tabular">{((s.start - t0) / 1000).toFixed(2)} s</dd>
        <dt className="text-ink-3">Duration</dt>
        <dd className="text-ink tabular">{s.end == null ? "open" : ms(s.end - s.start)}</dd>
        {s.provider && (
          <>
            <dt className="text-ink-3">Provider</dt>
            <dd className="text-ink">{s.provider}</dd>
          </>
        )}
        {s.model && (
          <>
            <dt className="text-ink-3">Model</dt>
            <dd className="break-all text-ink">{s.model}</dd>
          </>
        )}
        {s.cost_usd != null && (
          <>
            <dt className="text-ink-3">Cost</dt>
            <dd className="text-ink tabular">{usd(s.cost_usd)}</dd>
          </>
        )}
        {usage && (
          <>
            <dt className="text-ink-3">Tokens</dt>
            <dd className="text-ink tabular">
              {usage.prompt_tokens ?? "?"} in{usage.cached_tokens ? ` (${usage.cached_tokens} cached)` : ""} / {usage.completion_tokens ?? "?"} out
            </dd>
          </>
        )}
        {attrs.map(([k, v]) => (
          <span key={k} className="contents">
            <dt className="truncate text-ink-3" title={k}>
              {human(k)}
            </dt>
            <dd className="break-words text-ink tabular">{k.endsWith("_ms") ? ms(v as number) : String(v)}</dd>
          </span>
        ))}
      </dl>
      {s.error && <Block title="Error">{s.error}</Block>}
      {!compact && related.length > 0 && (
        <Block title="Findings here">
          {related.map((f) => (
            <button key={f.id} type="button" onClick={() => onFinding(f.id)} className="flex items-center gap-1.5 text-left text-ink-2 hover:text-ink">
              <span className="size-2 rounded-full" style={{ background: SEV_COLOR[f.severity] }} aria-hidden />
              {f.title}
            </button>
          ))}
        </Block>
      )}
      {s.input && <Text title={s.track === "llm" ? "Input (context sent to the model)" : "Input"} text={s.input} />}
      {s.output && <Text title={s.track === "stt" ? "Transcript" : "Output"} text={s.output} />}
      {s.track === "stt" && <Reference id={id} view={view} s={s} />}
      {s.status === "unavailable" && <CircleSlash className="mt-2 size-4 text-ink-3" aria-label="Unavailable" />}
    </div>
  );
}

function Reference({ id, view, s }: { id: string; view: ConversationView; s: Span }) {
  const { demo } = useIntel();
  const qc = useQueryClient();
  const line = view.transcript.find((l) => l.id === s.turn_id) ?? view.transcript.find((l) => l.text === s.output);
  const existing = line ? view.references.find((r) => r.event_id === line.id) : undefined;
  const [text, setText] = useState("");
  const m = useMutation({
    mutationFn: () => intelApi.reference(id, { event_id: line!.id, text }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["intel-conv"] }),
  });
  if (existing)
    return (
      <Block title="Verified transcript">
        <p className="text-ink">{existing.text}</p>
        <p className="mt-1 text-ink-3 tabular">
          Word error rate {Math.round(existing.wer * 100)}%, character error rate {Math.round(existing.cer * 100)}%. Verified by {existing.reviewer}.
        </p>
      </Block>
    );
  if (demo || !line) return null;
  return (
    <Block title="Add the verified transcript">
      <label htmlFor="ref" className="sr-only">
        What was actually said
      </label>
      <textarea id="ref" value={text} onChange={(e) => setText(e.target.value)} rows={3} placeholder="What was actually said" className="w-full rounded-md bg-surface p-2 text-meta text-ink ring-1 ring-line focus:outline-none focus-visible:ring-2 focus-visible:ring-aurora" />
      <button type="button" disabled={!text.trim() || m.isPending} onClick={() => m.mutate()} className="mt-2 inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-meta text-ink ring-1 ring-line hover:bg-elevated disabled:opacity-50">
        {m.isPending && <RotateCw className="size-3 animate-spin" aria-hidden />}
        Score recognition
      </button>
      {m.isError && <p className="mt-1 text-[11px] text-error">{(m.error as Error).message}</p>}
    </Block>
  );
}

function Block({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="mt-4 text-meta">
      <h3 className="mb-1 text-[11px] text-ink-3">{title}</h3>
      <div className="text-ink-2">{children}</div>
    </div>
  );
}

function Text({ title, text }: { title: string; text: string }) {
  return (
    <details className="mt-4 text-meta" open={text.length < 400}>
      <summary className="cursor-pointer text-[11px] text-ink-3 hover:text-ink-2">
        {title} ({text.length.toLocaleString()} characters)
      </summary>
      <pre className="mt-1 max-h-72 overflow-auto whitespace-pre-wrap rounded-md bg-bg/60 p-2 font-sans text-[12px] leading-relaxed text-ink-2 ring-1 ring-line">{text}</pre>
    </details>
  );
}
