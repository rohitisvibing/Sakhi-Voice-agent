"use client";

import { Suspense } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Activity, AlertTriangle, LayoutGrid, ListTree } from "lucide-react";
import { IntelBase, useAdmin, useIntel } from "@/lib/intel";
import { cn } from "@/lib/utils";

const NAV = [
  { href: "", label: "Overview", icon: LayoutGrid },
  { href: "/conversations", label: "Conversations", icon: ListTree },
  { href: "/failures", label: "Failures", icon: AlertTriangle },
];

/** The frame for every Intelligence page: a left rail, and a banner when the data is synthetic. */
export function IntelShell({ demo, children }: { demo: boolean; children: React.ReactNode }) {
  const base = demo ? "/intelligence/demo" : "/intelligence";
  return (
    <IntelBase.Provider value={{ demo, base }}>
      <div className="leak flex min-h-dvh text-ink">
        <Suspense fallback={<Rail base={base} demo={demo} path="" />}>
          <CurrentRail base={base} demo={demo} />
        </Suspense>
        <div className="min-w-0 flex-1 bg-white/88">
          {demo && (
            <div role="note" className="flex items-center gap-2 border-b border-warning/30 bg-warning/10 px-6 py-2 text-meta text-warning">
              <span className="font-medium">Synthetic demonstration data.</span>
              <span className="text-ink-2">Every conversation, name and figure here is made up. The findings are real output of the analysis engine run on that data.</span>
            </div>
          )}
          {demo ? children : <AdminOnly>{children}</AdminOnly>}
        </div>
      </div>
    </IntelBase.Provider>
  );
}

function CurrentRail({ base, demo }: { base: string; demo: boolean }) {
  return <Rail base={base} demo={demo} path={usePathname()} />;
}

function Rail({ base, demo, path }: { base: string; demo: boolean; path: string }) {
  return (
    <nav aria-label="Intelligence" className="sticky top-0 flex h-dvh w-52 shrink-0 flex-col border-r border-line bg-surface/40 px-3 py-5">
      <Link href={base} className="flex items-center gap-2 px-2 text-body font-medium text-ink">
        <Activity className="size-4 text-aurora" aria-hidden />
        Sakhi Intelligence
      </Link>
      <ul className="mt-6 space-y-0.5">
        {NAV.map(({ href, label, icon: Icon }) => {
          const to = base + href;
          const on = href ? path.startsWith(to) || (href === "/conversations" && path.startsWith(`${base}/c/`)) : path === base;
          return (
            <li key={label}>
              <Link
                href={to}
                aria-current={on ? "page" : undefined}
                className={cn(
                  "flex items-center gap-2.5 rounded-md px-2 py-1.5 text-body text-ink-2 transition-colors hover:bg-elevated hover:text-ink",
                  on && "bg-elevated text-ink",
                )}
              >
                <Icon className="size-4" aria-hidden />
                {label}
              </Link>
            </li>
          );
        })}
      </ul>
      <div className="mt-auto space-y-2 px-2 text-meta text-ink-3">
        {demo ? (
          <p>Read-only demo. Real traces are visible to admins only.</p>
        ) : (
          <Link href="/intelligence/demo" className="hover:text-ink-2">
            View the public demo
          </Link>
        )}
        <Link href="/" className="block hover:text-ink-2">
          Back to Sakhi
        </Link>
      </div>
    </nav>
  );
}

function AdminOnly({ children }: { children: React.ReactNode }) {
  const me = useAdmin();
  if (me.isPending) return <Empty title="Checking access…" />;
  if (me.data?.admin) return <>{children}</>;
  return (
    <Empty title="Admins only" body="Conversation traces contain what people said. Only accounts on the admin list can open them.">
      <Link href="/intelligence/demo" className="text-ink underline decoration-ink-3 underline-offset-4 hover:decoration-ink">
        Open the synthetic demo instead
      </Link>
    </Empty>
  );
}

export function Empty({ title, body, children }: { title: string; body?: string; children?: React.ReactNode }) {
  return (
    <div className="grid min-h-[60dvh] place-items-center px-6 text-center">
      <div className="max-w-md">
        <p className="text-title text-ink">{title}</p>
        {body && <p className="mt-2 text-body text-ink-2">{body}</p>}
        {children && <div className="mt-4 text-body">{children}</div>}
      </div>
    </div>
  );
}

export function PageHead({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-4 border-b border-line px-6 pt-6 pb-4">
      <h1 className="text-title font-medium text-ink">{title}</h1>
      {children}
    </header>
  );
}

export function useBase() {
  return useIntel().base;
}
