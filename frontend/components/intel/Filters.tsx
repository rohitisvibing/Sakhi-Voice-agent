"use client";

import { useState } from "react";
import type { Filters } from "@/lib/intel";
import { useIntel } from "@/lib/intel";

const select =
  "h-8 rounded-md bg-surface px-2 text-meta text-ink ring-1 ring-line focus:outline-none focus-visible:ring-2 focus-visible:ring-aurora disabled:opacity-50";

/** One row of filters above the data. In the demo they're fixed: the data is a small, curated set. */
export function FilterBar({ value, onChange, facets }: { value: Filters; onChange: (f: Filters) => void; facets?: Record<string, string[]> }) {
  const { demo } = useIntel();
  const opt = (key: keyof Filters, label: string, values: string[] = []) => (
    <label className="flex items-center gap-1.5 text-meta text-ink-3">
      {label}
      <select className={select} disabled={demo} value={value[key] ?? ""} onChange={(e) => onChange({ ...value, [key]: e.target.value || undefined })}>
        <option value="">All</option>
        {values.map((v) => (
          <option key={v} value={v}>
            {v}
          </option>
        ))}
      </select>
    </label>
  );
  return (
    <div className="flex flex-wrap items-center gap-3" role="group" aria-label="Filters">
      <label className="flex items-center gap-1.5 text-meta text-ink-3">
        Period
        <select className={select} disabled={demo} value={value.days ?? "30"} onChange={(e) => onChange({ ...value, days: e.target.value })}>
          <option value="7">Last 7 days</option>
          <option value="30">Last 30 days</option>
          <option value="90">Last 90 days</option>
          <option value="3650">All time</option>
        </select>
      </label>
      {opt("agent", "Agent", facets?.agent_type)}
      {opt("model", "Model", facets?.model)}
      {opt("language", "Language", facets?.language)}
      {opt("prompt", "Prompt", facets?.prompt_version)}
    </div>
  );
}

export function useFilters() {
  return useState<Filters>({ days: "30" });
}
