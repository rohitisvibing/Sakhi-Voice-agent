"use client";

import { useState } from "react";
import Link from "next/link";
import { Info } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { human, ms, pct, trackOf, useIntel, useOverview, usd, type Overview as O } from "@/lib/intel";
import { FilterBar, useFilters } from "./Filters";
import { Empty, PageHead } from "./Shell";

/** A metric with its exact definition one hover away, and how many conversations it covers. */
function Metric({ label, value, def, n, of }: { label: string; value: string; def: string; n?: number; of?: number }) {
  return (
    <div className="min-w-0 border-l border-line px-4 py-3 first:border-l-0">
      <div className="flex items-center gap-1 text-meta text-ink-3">
        {label}
        <Tooltip>
          <TooltipTrigger aria-label={`How ${label} is calculated`} className="rounded text-ink-3 hover:text-ink-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
            <Info className="size-3.5" aria-hidden />
          </TooltipTrigger>
          <TooltipContent className="max-w-xs text-meta">{def}</TooltipContent>
        </Tooltip>
      </div>
      <p className="mt-1 text-[1.5rem] leading-tight text-ink tabular">{value}</p>
      {n != null && of != null && <p className="mt-0.5 text-[11px] text-ink-3 tabular">{n === of ? `all ${of}` : `${n} of ${of} with data`}</p>}
    </div>
  );
}

/** Horizontal bars on one axis, each labelled directly; hover shows the exact value. */
export function Bars({ rows, unit }: { rows: { key: string; label: string; value: number | null; color: string; note?: string }[]; unit: (v: number) => string }) {
  const max = Math.max(1, ...rows.map((r) => r.value ?? 0));
  return (
    <ul className="space-y-2">
      {rows.map((r) => (
        <li key={r.key} className="grid grid-cols-[8rem_1fr_4.5rem] items-center gap-3 text-meta" title={r.value == null ? `${r.label}: no data` : `${r.label}: ${unit(r.value)}`}>
          <span className="flex items-center gap-2 text-ink-2">
            <span className="size-2 shrink-0 rounded-sm" style={{ background: r.color }} aria-hidden />
            {r.label}
          </span>
          <span className="h-3 rounded-r bg-line/40">
            {r.value != null && <span className="block h-3 rounded-r" style={{ width: `${(r.value / max) * 100}%`, background: r.color }} />}
          </span>
          <span className="text-right text-ink tabular">{r.value == null ? "—" : unit(r.value)}</span>
        </li>
      ))}
    </ul>
  );
}

/** One measure over days: a 2 px line, dots you can hover, values in text tokens. */
function Trend({ label, points, fmt }: { label: string; points: { day: string; v: number | null }[]; fmt: (v: number) => string }) {
  const [hover, setHover] = useState<number | null>(null);
  const W = 360;
  const H = 96;
  const vals = points.map((p) => p.v).filter((v): v is number => v != null);
  if (vals.length === 0) return <p className="text-meta text-ink-3">{label}: no data in this period.</p>;
  const lo = Math.min(0, ...vals);
  const hi = Math.max(...vals) || 1;
  const x = (i: number) => (points.length === 1 ? W / 2 : 8 + (i / (points.length - 1)) * (W - 16));
  const y = (v: number) => H - 14 - ((v - lo) / (hi - lo || 1)) * (H - 28);
  const path = points.map((p, i) => (p.v == null ? null : `${x(i)},${y(p.v)}`)).filter(Boolean).join(" L ");
  const h = hover != null ? points[hover] : null;
  return (
    <figure>
      <figcaption className="flex justify-between text-meta text-ink-3">
        <span>{label}</span>
        <span className="text-ink tabular">{h ? `${h.day}: ${h.v == null ? "—" : fmt(h.v)}` : ""}</span>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} className="mt-1 h-24 w-full" role="img" aria-label={`${label} by day`} onMouseLeave={() => setHover(null)}>
        <line x1={0} x2={W} y1={H - 14} y2={H - 14} stroke="var(--line)" />
        <path d={`M ${path}`} fill="none" stroke="var(--ink)" strokeWidth={2} strokeLinejoin="round" />
        {points.map((p, i) =>
          p.v == null ? null : (
            <g key={p.day} onMouseEnter={() => setHover(i)}>
              <rect x={x(i) - 12} y={0} width={24} height={H} fill="transparent" />
              <circle cx={x(i)} cy={y(p.v)} r={hover === i ? 5 : 4} fill="var(--ink)" stroke="var(--bg)" strokeWidth={2} />
            </g>
          ),
        )}
        <text x={2} y={H - 2} className="fill-ink-3 text-[10px]">
          {points[0]?.day.slice(5)}
        </text>
        <text x={W - 2} y={H - 2} textAnchor="end" className="fill-ink-3 text-[10px]">
          {points.at(-1)?.day.slice(5)}
        </text>
      </svg>
    </figure>
  );
}

export function Overview() {
  const [f, setF] = useFilters();
  const q = useOverview(f);
  const { base } = useIntel();
  const o = q.data;
  return (
    <div>
      <PageHead title="Overview">
        <FilterBar value={f} onChange={setF} facets={o?.facets} />
      </PageHead>
      {q.isPending ? (
        <Empty title="Loading…" />
      ) : q.isError ? (
        <Empty title="Couldn't load the overview" body={(q.error as Error).message} />
      ) : !o || o.conversations === 0 ? (
        <Empty title="No analysed conversations yet" body="Conversations are analysed when they end, or when you open one in Conversations." />
      ) : (
        <Body o={o} base={base} />
      )}
    </div>
  );
}

function Body({ o, base }: { o: O; base: string }) {
  const known = o.successful + o.failed;
  return (
    <div className="space-y-8 px-6 py-6">
      <section aria-label="Outcomes" className="grid grid-cols-2 rounded-lg ring-1 ring-line md:grid-cols-4 xl:grid-cols-8">
        <Metric label="Conversations" value={`${o.conversations}`} def="Conversations that have been analysed in this period." />
        <Metric label="Achieved" value={`${o.successful}`} def="The outcome report says the objective was achieved. Not inferred from technical success." n={known} of={o.conversations} />
        <Metric label="Not achieved" value={`${o.failed}`} def="An outcome report exists and the objective was not (or only partly) achieved." n={known} of={o.conversations} />
        <Metric label="Completion rate" value={pct(o.completion_rate)} def="Achieved ÷ conversations with an outcome report. Conversations without one are excluded, not counted as failures." n={known} of={o.conversations} />
        <Metric label="Response, avg" value={ms(o.response_ms.avg)} def="Mean of each conversation's average response latency: from the end of their speech (or the transcript, when speech end isn't measured) to her first audio." n={o.response_ms.n} of={o.conversations} />
        <Metric label="Response, p95" value={ms(o.response_ms.p95)} def="95th percentile of the conversations' p95 response latencies." n={o.response_ms.n} of={o.conversations} />
        <Metric label="Interrupted lines" value={pct(o.interruption_rate.value)} def="Her spoken lines that were cut off ÷ her spoken lines with measured playback." n={o.interruption_rate.lines} of={o.interruption_rate.lines} />
        <Metric label="Cost / success" value={usd(o.cost_usd.per_success)} def="Total model cost reported by OpenRouter ÷ achieved conversations. Speech provider costs are not included (not reported per request)." n={o.cost_usd.n} of={o.conversations} />
      </section>

      <div className="grid gap-8 lg:grid-cols-2">
        <section aria-labelledby="stages">
          <h2 id="stages" className="text-body font-medium text-ink">
            Where the time goes
          </h2>
          <p className="mb-3 text-meta text-ink-3">Average per stage across conversations. Stages overlap in time, so they don&apos;t add up to the response latency.</p>
          <Bars
            unit={(v) => ms(v)}
            rows={[
              { key: "stt", label: "Recognition", value: o.stage_ms.stt.avg, color: trackOf("stt")!.color },
              { key: "llm", label: "Model (her line)", value: o.stage_ms.llm.avg, color: trackOf("llm")!.color },
              { key: "tts", label: "Synthesis start", value: o.stage_ms.tts.avg, color: trackOf("tts")!.color },
            ]}
          />
          <p className="mt-4 text-meta text-ink-3">
            Average duration {o.duration_s.avg == null ? "—" : `${o.duration_s.avg} s`}. Cost per conversation {usd(o.cost_usd.per_conversation)}.
          </p>
        </section>

        <section aria-labelledby="by-stage">
          <h2 id="by-stage" className="text-body font-medium text-ink">
            Failures by originating stage
          </h2>
          <p className="mb-3 text-meta text-ink-3">Root causes and confirmed failures (warnings and symptoms excluded).</p>
          {Object.keys(o.failures_by_stage).length === 0 ? (
            <p className="text-meta text-ink-3">No failures in this period.</p>
          ) : (
            <Bars
              unit={(v) => `${v}`}
              rows={Object.entries(o.failures_by_stage).map(([k, v]) => ({ key: k, label: k === "eval" ? "Business outcome" : (trackOf(k)?.label ?? human(k)), value: v, color: trackOf(k)?.color ?? "#8f8f8f" }))}
            />
          )}
          <Link href={`${base}/failures`} className="mt-3 inline-block text-meta text-ink underline decoration-ink-3 underline-offset-4 hover:decoration-ink">
            See recurring failures
          </Link>
        </section>
      </div>

      <section aria-labelledby="trend" className="grid gap-8 lg:grid-cols-2">
        <h2 id="trend" className="sr-only">
          Trends
        </h2>
        <Trend label="Completion rate by day" points={o.trend.map((t) => ({ day: t.day, v: t.completion }))} fmt={(v) => pct(v)} />
        <Trend label="Average response latency by day" points={o.trend.map((t) => ({ day: t.day, v: t.latency }))} fmt={(v) => ms(v)} />
      </section>
    </div>
  );
}
