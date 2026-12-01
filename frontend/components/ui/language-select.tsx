"use client";

import { ChevronDown, Languages } from "lucide-react";
import { LANGUAGES } from "@/lib/languages";
import { cn } from "@/lib/utils";

/** The language Sakhi speaks. Empty means she works it out from the request. */
export function LanguageSelect({
  value,
  onChange,
  auto,
  disabled,
  className,
}: {
  value: string;
  onChange: (v: string) => void;
  auto: string;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <span className={cn("relative inline-flex min-w-0 items-center", className)}>
      <Languages className="pointer-events-none absolute left-3 size-4 text-ink-2" aria-hidden />
      <select
        aria-label="Language Sakhi speaks"
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        className={cn(
          "h-9 min-w-0 cursor-pointer appearance-none truncate rounded-full bg-transparent pl-9 pr-8 text-base text-ink-2 ring-1 ring-line transition-colors hover:text-ink focus:outline-none focus-visible:ring-2 focus-visible:ring-aurora disabled:cursor-default disabled:opacity-60 sm:text-meta",
          value && "bg-aurora-soft text-ink ring-aurora/50",
        )}
      >
        <option value="" className="bg-surface text-ink">
          {auto}
        </option>
        {LANGUAGES.map((l) => (
          <option key={l} value={l} className="bg-surface text-ink">
            {l}
          </option>
        ))}
      </select>
      <ChevronDown className="pointer-events-none absolute right-2.5 size-4 text-ink-3" aria-hidden />
    </span>
  );
}
