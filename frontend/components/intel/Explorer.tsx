"use client";

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowDown, ArrowUp, Search } from "lucide-react";
import { human, ms, OUTCOME, SEV_COLOR, trackOf, usd, useIntel, useRows, type Row } from "@/lib/intel";
import { cn } from "@/lib/utils";
import { FilterBar, useFilters } from "./Filters";
import { Empty, PageHead } from "./Shell";

type Key = "started_at" | "duration_s" | "score" | "response_ms" | "cost_usd" | "outcome";
const COLS: { key: Key | null; label: string; cls?: string }[] = [
  { key: "started_at", label: "When" },
  { key: null, label: "Conversation" },
  { key: null, label: "Language" },
  { key: "duration_s", label: "Duration", cls: "text-right" },
  { key: "outcome", label: "Outcome" },
  { key: "score", label: "Score", cls: "text-right" },
  { key: null, label: "Primary failure" },
  { key: "response_ms", label: "Response", cls: "text-right" },
  { key: "cost_usd", label: "Cost", cls: "text-right" },
];

const when = (s: string | null) => (s ? new Date(s).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "—");

export function Explorer() {
  const [f, setF] = useFilters();
  const rows = useRows(f);
  const { base } = useIntel();
  const router = useRouter();
  const [q, setQ] = useState("");
  const [outcome, setOutcome] = useState("");
  const [sort, setSort] = useState<{ key: Key; dir: 1 | -1 }>({ key: "started_at", dir: -1 });

  const shown = useMemo(() => {
    const term = q.trim().toLowerCase();
    const list = (rows.data ?? []).filter((r) => {
      if (outcome && r.outcome !== outcome) return false;
      if (!term) return true;
      return [r.conversation_id, r.title, r.story, r.objective, r.primary_failure, r.language].some((v) => v?.toLowerCase().includes(term));
    });
    const val = (r: Row): number | string => {
      const v = r[sort.key];
      return v == null ? (sort.dir === 1 ? Infinity : -Infinity) : (v as number | string);
    };
    return [...list].sort((a, b) => (val(a) > val(b) ? sort.dir : val(a) < val(b) ? -sort.dir : 0));
  }, [rows.data, q, outcome, sort]);

  return (
    <div>
      <PageHead title="Conversations">
        <FilterBar value={f} onChange={setF} />
      </PageHead>
      <div className="flex flex-wrap items-center gap-3 px-6 py-3">
        <label className="flex h-8 w-72 items-center gap-2 rounded-md bg-surface px-2 ring-1 ring-line focus-within:ring-2 focus-within:ring-aurora">
          <Search className="size-4 text-ink-3" aria-hidden />
          <span className="sr-only">Search conversations</span>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by ID, title or failure" className="w-full bg-transparent text-meta text-ink placeholder:text-ink-3 focus:outline-none" />
        </label>
        <label className="flex items-center gap-1.5 text-meta text-ink-3">
          Outcome
          <select value={outcome} onChange={(e) => setOutcome(e.target.value)} className="h-8 rounded-md bg-surface px-2 text-meta text-ink ring-1 ring-line focus:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
            <option value="">All</option>
            {Object.entries(OUTCOME).map(([k, v]) => (
              <option key={k} value={k}>
                {v.label}
              </option>
            ))}
          </select>
        </label>
        <span className="ml-auto text-meta text-ink-3 tabular">{shown.length} conversations</span>
      </div>
      {rows.isPending ? (
        <Empty title="Loading…" />
      ) : rows.isError ? (
        <Empty title="Couldn't load conversations" body={(rows.error as Error).message} />
      ) : shown.length === 0 ? (
        <Empty title="Nothing matches" body="Change the search or filters." />
      ) : (
        <div className="overflow-x-auto px-6 pb-10">
          <table className="w-full min-w-[960px] border-collapse text-meta">
            <thead>
              <tr className="border-b border-line text-left text-ink-3">
                {COLS.map((c) => (
                  <th key={c.label} scope="col" className={cn("px-2 py-2 font-normal", c.cls)} aria-sort={c.key && sort.key === c.key ? (sort.dir === 1 ? "ascending" : "descending") : undefined}>
                    {c.key ? (
                      <button type="button" className="inline-flex items-center gap-1 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora" onClick={() => setSort((s) => ({ key: c.key!, dir: s.key === c.key ? ((-s.dir) as 1 | -1) : -1 }))}>
                        {c.label}
                        {sort.key === c.key && (sort.dir === 1 ? <ArrowUp className="size-3" aria-hidden /> : <ArrowDown className="size-3" aria-hidden />)}
                      </button>
                    ) : (
                      c.label
                    )}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => {
                const href = `${base}/c/${r.conversation_id}`;
                return (
                  <tr key={r.conversation_id} className="cursor-pointer border-b border-line/60 hover:bg-elevated/60" onClick={() => router.push(href)}>
                    <td className="px-2 py-2.5 whitespace-nowrap text-ink-2 tabular">{when(r.started_at)}</td>
                    <td className="max-w-[22rem] px-2 py-2.5">
                      <a href={href} onClick={(e) => e.stopPropagation()} className="block truncate text-ink hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
                        {r.story ?? r.title ?? "Untitled"}
                      </a>
                      <span className="block truncate text-[11px] text-ink-3">
                        {r.conversation_id.slice(0, 18)}
                        <span className="ml-2">{r.mode}</span>
                        {r.telemetry !== "full" && <span className="ml-2">{r.telemetry}</span>}
                      </span>
                    </td>
                    <td className="px-2 py-2.5 text-ink-2">{r.language ?? "—"}</td>
                    <td className="px-2 py-2.5 text-right text-ink-2 tabular">{r.duration_s == null ? "—" : `${Math.round(r.duration_s)} s`}</td>
                    <td className="px-2 py-2.5">
                      <span className="inline-flex items-center gap-1.5">
                        <span className="size-2 rounded-full" style={{ background: OUTCOME[r.outcome].color }} aria-hidden />
                        {OUTCOME[r.outcome].label}
                      </span>
                    </td>
                    <td className="px-2 py-2.5 text-right text-ink tabular">{r.score ?? "—"}</td>
                    <td className="px-2 py-2.5">
                      {r.primary_failure ? (
                        <span className="inline-flex items-center gap-1.5">
                          <span className="size-2 rounded-sm" style={{ background: trackOf(r.primary_stage ?? "")?.color ?? SEV_COLOR.failure }} aria-hidden />
                          {human(r.primary_failure)}
                        </span>
                      ) : (
                        <span className="text-ink-3">None</span>
                      )}
                    </td>
                    <td className="px-2 py-2.5 text-right text-ink-2 tabular">{ms(r.response_ms)}</td>
                    <td className="px-2 py-2.5 text-right text-ink-2 tabular">{usd(r.cost_usd)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
