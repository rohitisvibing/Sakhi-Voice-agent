"use client";

import { useState } from "react";
import Link from "next/link";
import { ChevronRight } from "lucide-react";
import { human, SEV_COLOR, SEV_LABEL, trackOf, useFailures, useIntel, useRows } from "@/lib/intel";
import { cn } from "@/lib/utils";
import { FilterBar, useFilters } from "./Filters";
import { Empty, PageHead } from "./Shell";

const chips = (m: Record<string, number>) =>
  Object.entries(m)
    .sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `${k} ${v}`)
    .join(", ") || "—";

/** Problems that recur across conversations, ranked by how many failed outcomes they appear in. */
export function Failures() {
  const [f, setF] = useFilters();
  const q = useFailures(f);
  const rows = useRows(f);
  const { base } = useIntel();
  const [open, setOpen] = useState<string | null>(null);
  const title = (id: string) => {
    const r = rows.data?.find((x) => x.conversation_id === id);
    return r?.story ?? r?.title ?? id.slice(0, 18);
  };
  return (
    <div>
      <PageHead title="Failures">
        <FilterBar value={f} onChange={setF} />
      </PageHead>
      {q.isPending ? (
        <Empty title="Loading…" />
      ) : q.isError ? (
        <Empty title="Couldn't load failures" body={(q.error as Error).message} />
      ) : q.data.groups.length === 0 ? (
        <Empty title="No recurring failures" body="Nothing was diagnosed in this period." />
      ) : (
        <div className="px-6 py-4">
          <p className="mb-3 text-meta text-ink-3">
            Root causes and confirmed problems across {q.data.total} conversations. Ranked by how many conversations with a failed objective they appear in, then by frequency. Appearing together with a failed objective is correlation, not proof of cause.
          </p>
          <div role="table" aria-label="Failure categories" className="text-meta">
            <div role="row" className="grid grid-cols-[1.5rem_minmax(14rem,2fr)_8rem_5rem_7rem_minmax(10rem,1fr)_minmax(10rem,1fr)] gap-3 border-b border-line px-2 py-2 text-ink-3">
              <span role="columnheader" />
              <span role="columnheader">Failure</span>
              <span role="columnheader">Stage</span>
              <span role="columnheader" className="text-right">
                Seen
              </span>
              <span role="columnheader" className="text-right">
                In failed outcomes
              </span>
              <span role="columnheader">Languages</span>
              <span role="columnheader">Models, prompts</span>
            </div>
            {q.data.groups.map((g) => {
              const isOpen = open === g.category;
              return (
                <div key={g.category} role="rowgroup" className="border-b border-line/60">
                  <div role="row" className="grid grid-cols-[1.5rem_minmax(14rem,2fr)_8rem_5rem_7rem_minmax(10rem,1fr)_minmax(10rem,1fr)] items-center gap-3 px-2 py-2.5">
                    <button type="button" aria-expanded={isOpen} aria-label={`Show conversations with ${human(g.category)}`} onClick={() => setOpen(isOpen ? null : g.category)} className="rounded text-ink-3 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
                      <ChevronRight className={cn("size-4 transition-transform", isOpen && "rotate-90")} aria-hidden />
                    </button>
                    <span role="cell" className="min-w-0">
                      <span className="flex items-center gap-2 text-ink">
                        <span className="rounded px-1.5 py-0.5 text-[11px]" style={{ color: SEV_COLOR[g.severity], background: `${SEV_COLOR[g.severity]}1f` }}>
                          {SEV_LABEL[g.severity]}
                        </span>
                        {human(g.category)}
                      </span>
                      <span className="mt-0.5 block truncate text-ink-3">{g.example}</span>
                    </span>
                    <span role="cell" className="flex items-center gap-1.5 text-ink-2">
                      <span className="size-2 rounded-sm" style={{ background: trackOf(g.stage)?.color ?? "#8f8f8f" }} aria-hidden />
                      {g.stage === "eval" ? "Business outcome" : (trackOf(g.stage)?.label ?? human(g.stage))}
                    </span>
                    <span role="cell" className="text-right text-ink tabular">
                      {g.count}
                    </span>
                    <span role="cell" className="text-right text-ink tabular">
                      {g.failed_outcomes} of {g.conversations.length}
                    </span>
                    <span role="cell" className="truncate text-ink-2">
                      {chips(g.languages)}
                    </span>
                    <span role="cell" className="truncate text-ink-2" title={`${chips(g.models)}; prompts ${chips(g.prompts)}`}>
                      {chips(g.models)}
                    </span>
                  </div>
                  {isOpen && (
                    <div className="grid gap-3 px-10 pb-4 md:grid-cols-[1fr_1fr]">
                      <ul className="space-y-1">
                        {g.conversations.map((id) => (
                          <li key={id}>
                            <Link href={`${base}/c/${id}`} className="text-ink underline decoration-ink-3 underline-offset-4 hover:decoration-ink">
                              {title(id)}
                            </Link>
                          </li>
                        ))}
                      </ul>
                      {g.recommendation && (
                        <p className="text-ink-2">
                          <span className="text-ink-3">Suggested fix: </span>
                          {g.recommendation}
                        </p>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
