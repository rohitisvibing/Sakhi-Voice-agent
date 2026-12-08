"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Maximize2, Minus, Plus } from "lucide-react";
import { ms, SEV_COLOR, TRACKS, type ConversationView, type Finding, type Span, type Track } from "@/lib/intel";
import { cn } from "@/lib/utils";

const GUTTER = 148;
const LANE = 16;
const ROW_PAD = 8;
const AXIS = 26;
const RESPONSE_ROW = 20;

export interface Focus {
  start: number;
  end: number;
  key: number;
}

interface Placed {
  s: Span;
  lane: number;
}

/** Stack overlapping spans of one track into lanes (up to `max`), so concurrency stays visible. */
function lanes(spans: Span[], max = 4): { placed: Placed[]; count: number } {
  const ends: number[] = [];
  const placed = [...spans]
    .sort((a, b) => a.start - b.start)
    .map((s) => {
      const end = s.end ?? s.start;
      let lane = ends.findIndex((e) => e <= s.start);
      if (lane === -1) lane = ends.length < max ? ends.length : ends.indexOf(Math.min(...ends));
      ends[lane] = Math.max(end, s.start + 1);
      return { s, lane };
    });
  return { placed, count: Math.max(1, ends.length) };
}

const clock = (t: number) => {
  const s = Math.max(0, t / 1000);
  const m = Math.floor(s / 60);
  return `${m}:${(s % 60).toFixed(s < 60 && s % 1 ? 1 : 0).padStart(s % 1 ? 4 : 2, "0")}`;
};

export function Timeline({
  view,
  selected,
  onSelect,
  findingId,
  onFinding,
  focus,
  hidden,
}: {
  view: ConversationView;
  selected: string | null;
  onSelect: (spanId: string) => void;
  findingId: string | null;
  onFinding: (id: string) => void;
  focus: Focus | null;
  hidden: Set<Track>;
}) {
  const spans = view.spans;
  const t0 = useMemo(() => Math.min(...spans.map((s) => s.start)), [spans]);
  const t1 = useMemo(() => Math.max(...spans.map((s) => s.end ?? s.start)), [spans]);
  const pad = Math.max(500, (t1 - t0) * 0.02);
  const full = useMemo(() => ({ a: t0 - pad, b: t1 + pad }), [t0, t1, pad]);
  const [win, setWin] = useState(full);
  const [width, setWidth] = useState(900);
  const [hover, setHover] = useState<{ s: Span; x: number; y: number } | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<{ x: number; a: number; b: number } | null>(null);

  // A new conversation resets the view; a new focus request zooms to it (adjusted while rendering).
  const [seen, setSeen] = useState({ full, focus });
  if (seen.full !== full || seen.focus !== focus) {
    setSeen({ full, focus });
    if (seen.full !== full) setWin(full);
    if (focus && seen.focus !== focus) {
      const p = Math.max(400, (focus.end - focus.start) * 0.15);
      setWin({ a: focus.start - p, b: focus.end + p });
    }
  }
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(480, e.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const plotW = width - GUTTER - 12;
  const x = useCallback((t: number) => GUTTER + ((t - win.a) / (win.b - win.a)) * plotW, [win, plotW]);
  const zoom = useCallback(
    (factor: number, at?: number) => {
      setWin((w) => {
        const c = at ?? (w.a + w.b) / 2;
        const span = Math.min(full.b - full.a, Math.max(200, (w.b - w.a) * factor));
        const a = c - ((c - w.a) / (w.b - w.a)) * span;
        return { a, b: a + span };
      });
    },
    [full],
  );

  // Wheel zooms around the pointer; shift+wheel (or a trackpad's sideways swipe) pans.
  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const px = e.clientX - r.left;
      setWin((w) => {
        const per = (w.b - w.a) / plotW;
        if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
          const d = (e.shiftKey ? e.deltaY : e.deltaX) * per;
          return { a: w.a + d, b: w.b + d };
        }
        const at = w.a + (px - GUTTER) * per;
        const f = Math.exp(e.deltaY * 0.0015);
        const span = Math.min(full.b - full.a, Math.max(200, (w.b - w.a) * f));
        const a = at - ((at - w.a) / (w.b - w.a)) * span;
        return { a, b: a + span };
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [plotW, full]);

  const tracks = TRACKS.filter((t) => !hidden.has(t.id));
  const byTrack = useMemo(() => {
    const m: Record<string, { placed: Placed[]; count: number }> = {};
    for (const t of TRACKS) if (t.id !== "state" && t.id !== "eval") m[t.id] = lanes(spans.filter((s) => s.track === t.id));
    return m;
  }, [spans]);

  const states = useMemo(() => {
    const tr = spans.filter((s) => s.track === "state").sort((a, b) => a.start - b.start);
    return tr.map((s, i) => ({ s, end: tr[i + 1]?.start ?? t1 }));
  }, [spans, t1]);

  // Where each finding sits, and which spans it marks (origin solid, symptom dashed).
  const spanById = useMemo(() => new Map(spans.map((s) => [s.span_id, s])), [spans]);
  const rings = useMemo(() => {
    const m = new Map<string, { color: string; dashed: boolean; finding: Finding }>();
    for (const f of view.findings) {
      if (f.severity === "info" || !f.origin_span_id) continue;
      const prev = m.get(f.origin_span_id);
      if (!prev || (prev.dashed && f.kind !== "symptom")) m.set(f.origin_span_id, { color: SEV_COLOR[f.severity], dashed: f.kind === "symptom", finding: f });
    }
    return m;
  }, [view.findings]);
  const active = view.findings.find((f) => f.id === findingId) ?? null;
  const chain = useMemo(() => {
    if (!active) return new Set<string>();
    const root = active.root_id ? view.findings.find((f) => f.id === active.root_id) : active;
    const ids = new Set<string>();
    for (const f of view.findings) if (f.id === root?.id || f.root_id === root?.id) [f.origin_span_id, ...f.related_span_ids].forEach((i) => i && ids.add(i));
    return ids;
  }, [active, view.findings]);

  // Rows and their y positions.
  const rows = tracks.reduce<{ t: (typeof TRACKS)[number]; y: number; h: number }[]>((acc, t) => {
    const n = t.id === "state" || t.id === "eval" ? 1 : byTrack[t.id].count;
    const prev = acc.at(-1);
    acc.push({ t, y: prev ? prev.y + prev.h : AXIS + RESPONSE_ROW, h: n * LANE + ROW_PAD * 2 });
    return acc;
  }, []);
  const height = (rows.at(-1) ? rows.at(-1)!.y + rows.at(-1)!.h : AXIS + RESPONSE_ROW) + 4;
  const rowY = new Map(rows.map((r) => [r.t.id, r]));
  const spanY = (s: Span) => {
    const r = rowY.get(s.track);
    if (!r) return null;
    const lane = byTrack[s.track]?.placed.find((p) => p.s === s)?.lane ?? 0;
    return r.y + ROW_PAD + lane * LANE;
  };

  // Ticks: a readable step for the visible window.
  const ticks = useMemo(() => {
    const spanMs = win.b - win.a;
    const step = [100, 250, 500, 1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000].find((s) => spanMs / s <= Math.max(4, plotW / 90)) ?? 300000;
    const out: number[] = [];
    for (let t = Math.ceil((win.a - t0) / step) * step; t0 + t <= win.b; t += step) out.push(t);
    return out;
  }, [win, t0, plotW]);

  const responses = spans.filter((s) => s.track === "turn" && s.end != null);

  const onPointerDown = (e: React.PointerEvent) => {
    if ((e.target as Element).closest("[data-span]")) return;
    drag.current = { x: e.clientX, a: win.a, b: win.b };
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const per = (d.b - d.a) / plotW;
    const dt = (d.x - e.clientX) * per;
    setWin({ a: d.a + dt, b: d.b + dt });
  };
  const onPointerUp = () => (drag.current = null);

  return (
    <div className="relative">
      <div className="mb-2 flex items-center gap-1">
        <button type="button" onClick={() => zoom(0.6)} aria-label="Zoom in" className="grid size-7 place-items-center rounded-md text-ink-2 ring-1 ring-line hover:bg-elevated hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
          <Plus className="size-3.5" aria-hidden />
        </button>
        <button type="button" onClick={() => zoom(1 / 0.6)} aria-label="Zoom out" className="grid size-7 place-items-center rounded-md text-ink-2 ring-1 ring-line hover:bg-elevated hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
          <Minus className="size-3.5" aria-hidden />
        </button>
        <button type="button" onClick={() => setWin(full)} className="flex h-7 items-center gap-1.5 rounded-md px-2 text-meta text-ink-2 ring-1 ring-line hover:bg-elevated hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora">
          <Maximize2 className="size-3.5" aria-hidden /> Whole conversation
        </button>
        <span className="ml-2 text-[11px] text-ink-3">Scroll to zoom · drag or shift+scroll to pan</span>
        <span className="ml-auto text-[11px] text-ink-3 tabular">
          {clock(win.a - t0)} – {clock(win.b - t0)}
        </span>
      </div>
      <div ref={box} className="relative select-none overflow-hidden rounded-lg ring-1 ring-line">
        <svg
          ref={svg}
          width={width}
          height={height}
          role="group"
          aria-label="Conversation timeline"
          className="block cursor-grab active:cursor-grabbing"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerLeave={() => setHover(null)}
        >
          <defs>
            <clipPath id="plot">
              <rect x={GUTTER} y={0} width={plotW + 12} height={height} />
            </clipPath>
            <pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
              <line x1="0" y1="0" x2="0" y2="6" stroke="#f07c86" strokeWidth="2" strokeOpacity="0.55" />
            </pattern>
          </defs>

          {/* turn bands: each exchange gets a faint column */}
          <g clipPath="url(#plot)">
            {view.turns.map((t, i) =>
              i % 2 ? (
                <rect key={t.id} x={x(t.start)} y={AXIS} width={Math.max(0, x(t.end) - x(t.start))} height={height - AXIS} fill="var(--elevated)" opacity={0.35} />
              ) : null,
            )}
          </g>

          {/* axis */}
          <rect x={0} y={0} width={width} height={AXIS} fill="var(--surface)" />
          <g clipPath="url(#plot)">
            {ticks.map((t) => (
              <g key={t}>
                <line x1={x(t0 + t)} x2={x(t0 + t)} y1={AXIS - 6} y2={height} stroke="var(--line)" strokeOpacity={0.5} />
                <text x={x(t0 + t) + 3} y={AXIS - 9} className="fill-ink-3 text-[10px] tabular">
                  {clock(t)}
                </text>
              </g>
            ))}
          </g>

          {/* response latency: their end of speech to her first audio */}
          <text x={10} y={AXIS + 14} className="fill-ink-3 text-[11px]">
            Response time
          </text>
          <g clipPath="url(#plot)">
            {responses.map((s) => {
              const slow = (s.end! - s.start) >= 3000;
              const xa = x(s.start);
              const xb = x(s.end!);
              return (
                <g key={s.span_id}>
                  <line x1={xa} x2={xb} y1={AXIS + 10} y2={AXIS + 10} stroke={slow ? SEV_COLOR.warning : "var(--ink-3)"} strokeWidth={2} />
                  <line x1={xa} x2={xa} y1={AXIS + 6} y2={AXIS + 14} stroke={slow ? SEV_COLOR.warning : "var(--ink-3)"} />
                  <line x1={xb} x2={xb} y1={AXIS + 6} y2={AXIS + 14} stroke={slow ? SEV_COLOR.warning : "var(--ink-3)"} />
                  {xb - xa > 34 && (
                    <text x={(xa + xb) / 2} y={AXIS + 7} textAnchor="middle" className={cn("text-[10px] tabular", slow ? "fill-warning" : "fill-ink-2")}>
                      {ms(s.end! - s.start)}
                    </text>
                  )}
                </g>
              );
            })}
          </g>

          {rows.map(({ t, y: ry, h }) => {
            const avail = view.availability[t.id] ?? "measured";
            return (
              <g key={t.id}>
                <line x1={0} x2={width} y1={ry} y2={ry} stroke="var(--line)" />
                <rect x={8} y={ry + h / 2 - 4} width={8} height={8} rx={2} fill={t.color} opacity={t.id === "state" || t.id === "eval" ? 0.6 : 1} />
                <text x={22} y={ry + h / 2 + 4} className="fill-ink-2 text-[12px]">
                  {t.label}
                </text>
                {avail !== "measured" && t.id !== "eval" && (
                  <text x={GUTTER + 8} y={ry + h / 2 + 4} className="fill-ink-3 text-[11px] italic">
                    {avail === "unavailable" ? "Not measured for this conversation" : avail === "derived" ? "" : avail}
                  </text>
                )}
              </g>
            );
          })}

          <g clipPath="url(#plot)">
            {/* connectors: from a root cause to each symptom believed to follow from it */}
            {view.findings
              .filter((f) => f.kind === "symptom" && f.root_id && f.origin_span_id)
              .map((f) => {
                const root = view.findings.find((r) => r.id === f.root_id);
                const a = root?.origin_span_id ? spanById.get(root.origin_span_id) : null;
                const b = spanById.get(f.origin_span_id!);
                if (!a || !b) return null;
                const ya = spanY(a);
                const yb = spanY(b);
                if (ya == null || yb == null) return null;
                const xa = x(a.end ?? a.start);
                const xb = x(b.start);
                const on = chain.has(a.span_id);
                return (
                  <path
                    key={f.id}
                    d={`M ${xa} ${ya + LANE / 2} C ${xa + 40} ${ya + LANE / 2}, ${xb - 40} ${yb + LANE / 2}, ${xb} ${yb + LANE / 2}`}
                    fill="none"
                    stroke={SEV_COLOR[f.severity]}
                    strokeWidth={on ? 2 : 1.25}
                    strokeDasharray="4 3"
                    opacity={on || !findingId ? 0.9 : 0.25}
                  />
                );
              })}

            {/* spans */}
            {tracks
              .filter((t) => t.id !== "state" && t.id !== "eval")
              .flatMap((t) =>
                byTrack[t.id].placed.map(({ s }) => {
                  const sy = spanY(s)!;
                  const xa = x(s.start);
                  const w = s.end == null ? 0 : x(s.end) - xa;
                  if (xa + Math.max(w, 6) < GUTTER || xa > width) return null;
                  const ring = rings.get(s.span_id);
                  const isSel = selected === s.span_id;
                  const dim = findingId && !chain.has(s.span_id) && !isSel;
                  const derived = Boolean(s.attrs.derived);
                  const instant = w < 3;
                  const label = `${t.label}: ${s.name}${s.end != null && !instant ? `, ${ms(s.end - s.start)}` : ""}${s.status !== "ok" ? ` (${s.status})` : ""}`;
                  return (
                    <g
                      key={s.span_id}
                      data-span
                      role="button"
                      tabIndex={0}
                      aria-label={label}
                      aria-pressed={isSel}
                      opacity={dim ? 0.3 : 1}
                      className="cursor-pointer focus:outline-none [&:focus-visible>*:first-child]:stroke-aurora"
                      onClick={() => onSelect(s.span_id)}
                      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onSelect(s.span_id))}
                      onMouseEnter={(e) => setHover({ s, x: e.nativeEvent.offsetX, y: sy })}
                      onMouseMove={(e) => setHover({ s, x: e.nativeEvent.offsetX, y: sy })}
                      onMouseLeave={() => setHover(null)}
                    >
                      {instant ? (
                        <path d={`M ${xa} ${sy + 1} l 6 6 l -6 6 l -6 -6 Z`} fill={s.status === "error" ? SEV_COLOR.failure : t.color} stroke={isSel ? "var(--ink)" : "var(--bg)"} strokeWidth={isSel ? 2 : 1.5} />
                      ) : (
                        <rect
                          x={xa}
                          y={sy + 1}
                          width={Math.max(2, w)}
                          height={LANE - 3}
                          rx={3}
                          fill={s.status === "error" ? "url(#hatch)" : t.color}
                          fillOpacity={derived ? 0.35 : s.status === "cancelled" ? 0.55 : 0.9}
                          stroke={isSel ? "var(--ink)" : s.status === "error" ? SEV_COLOR.failure : s.status === "cancelled" ? t.color : "var(--bg)"}
                          strokeWidth={isSel ? 2 : 1}
                          strokeDasharray={s.status === "cancelled" ? "3 2" : undefined}
                        />
                      )}
                      {ring && (
                        <rect
                          x={xa - 3}
                          y={sy - 2}
                          width={Math.max(2, w) + 6 + (instant ? 6 : 0)}
                          height={LANE + 3}
                          rx={5}
                          fill="none"
                          stroke={ring.color}
                          strokeWidth={2}
                          strokeDasharray={ring.dashed ? "4 3" : undefined}
                          pointerEvents="none"
                        />
                      )}
                      {!instant && w > 70 && (
                        <text x={xa + 5} y={sy + LANE - 5} className="pointer-events-none fill-[var(--bg)] text-[10px] font-medium" clipPath="url(#plot)">
                          {s.name.length * 5.5 < w - 8 ? s.name : ""}
                        </text>
                      )}
                    </g>
                  );
                }),
              )}

            {/* conversation state: each state lasts until the next one */}
            {rowY.get("state") &&
              states.map(({ s, end }, i) => {
                const r = rowY.get("state")!;
                const xa = x(s.start);
                const w = Math.max(2, x(end) - xa);
                return (
                  <g key={s.span_id} data-span role="button" tabIndex={0} aria-label={`State: ${s.name}`} className="cursor-pointer focus:outline-none" onClick={() => onSelect(s.span_id)} onKeyDown={(e) => e.key === "Enter" && onSelect(s.span_id)}>
                    <rect x={xa} y={r.y + ROW_PAD + 1} width={w} height={LANE - 3} rx={3} fill={i % 2 ? "#5d6079" : "#73768f"} stroke={selected === s.span_id ? "var(--ink)" : "var(--bg)"} strokeWidth={selected === s.span_id ? 2 : 1} />
                    {w > 50 && (
                      <text x={xa + 5} y={r.y + ROW_PAD + LANE - 5} className="pointer-events-none fill-ink text-[10px]">
                        {s.name.length * 5.5 < w - 8 ? s.name : ""}
                      </text>
                    )}
                  </g>
                );
              })}

            {/* findings, placed where they originate */}
            {rowY.get("eval") &&
              view.findings.map((f) => {
                const origin = f.origin_span_id ? spanById.get(f.origin_span_id) : null;
                const at = origin?.start ?? t1;
                const r = rowY.get("eval")!;
                const cx = x(at) + 6;
                const cy = r.y + ROW_PAD + LANE / 2;
                const on = f.id === findingId;
                return (
                  <g key={f.id} data-span role="button" tabIndex={0} aria-label={`Finding: ${f.title}`} className="cursor-pointer focus:outline-none" onClick={() => onFinding(f.id)} onKeyDown={(e) => e.key === "Enter" && onFinding(f.id)}>
                    <rect x={cx - 10} y={cy - 10} width={20} height={20} fill="transparent" />
                    <circle cx={cx} cy={cy} r={on ? 7 : 5.5} fill={f.kind === "symptom" ? "var(--bg)" : SEV_COLOR[f.severity]} stroke={on ? "var(--ink)" : SEV_COLOR[f.severity]} strokeWidth={2} />
                  </g>
                );
              })}
          </g>
        </svg>
        {hover && (
          <div className="pointer-events-none absolute z-10 max-w-xs rounded-md bg-elevated px-2.5 py-1.5 text-meta text-ink shadow-lg ring-1 ring-line" style={{ left: Math.min(hover.x + 12, width - 260), top: hover.y + 24 }}>
            <p className="font-medium">{hover.s.name}</p>
            <p className="text-ink-2 tabular">
              {clock(hover.s.start - t0)}
              {hover.s.end != null && hover.s.end > hover.s.start && ` · ${ms(hover.s.end - hover.s.start)}`}
              {hover.s.status !== "ok" && ` · ${hover.s.status}`}
            </p>
            {hover.s.output && <p className="mt-0.5 line-clamp-2 text-ink-3">{hover.s.output}</p>}
          </div>
        )}
      </div>
      <Legend />
    </div>
  );
}

function Legend() {
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-ink-3">
      <span className="flex items-center gap-1.5">
        <span className="inline-block h-3 w-5 rounded-sm ring-2" style={{ boxShadow: `0 0 0 2px ${SEV_COLOR.failure}` }} /> Where a problem originates
      </span>
      <span className="flex items-center gap-1.5">
        <span className="inline-block h-3 w-5 rounded-sm border-2 border-dashed" style={{ borderColor: SEV_COLOR.failure }} /> Downstream symptom
      </span>
      <span className="flex items-center gap-1.5">
        <svg width="20" height="8" aria-hidden>
          <line x1="0" y1="4" x2="20" y2="4" stroke={SEV_COLOR.failure} strokeDasharray="4 3" strokeWidth="1.5" />
        </svg>
        Believed to lead to
      </span>
      <span className="flex items-center gap-1.5">
        <svg width="14" height="10" aria-hidden>
          <rect width="14" height="10" rx="2" fill="url(#hatch)" stroke={SEV_COLOR.failure} />
        </svg>
        Error
      </span>
      <span className="flex items-center gap-1.5">
        <span className="inline-block h-3 w-5 rounded-sm border border-dashed border-ink-2 opacity-70" /> Cut off
      </span>
      <span className="flex items-center gap-1.5">
        <span className="inline-block h-3 w-5 rounded-sm bg-ink-3/40" /> From transcript time only
      </span>
    </div>
  );
}
