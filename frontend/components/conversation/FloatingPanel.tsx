"use client";

import { useState } from "react";
import { createPortal } from "react-dom";
import { ArrowUp, PictureInPicture2 } from "lucide-react";
import type { Approval, ConversationState, MeetStatus, TranscriptEvent } from "@/types/api";
import type { Partial } from "@/hooks/useConversation";
import { APPROVAL_LABEL, STATE_LABEL } from "@/lib/format";
import { MEET_LABEL } from "@/lib/meet";
import { Transcript, type Activity } from "@/components/transcript/Transcript";

const noProgress = () => null;
const pill = "min-h-10 rounded-full px-4 text-meta ring-1 ring-line focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora disabled:opacity-40";

/**
 * The floating window's contents. Plain elements only: sheets, tooltips and animation frames
 * belong to the main page, which is usually hidden behind the meeting.
 */
export function FloatingPanel({
  win,
  status,
  state,
  paused,
  people,
  events,
  partials,
  counterpartyLabel,
  activity,
  english,
  pending,
  error,
  finished,
  onNudge,
  onDecide,
  onResume,
  onLeave,
  leaving,
}: {
  win: Window;
  status: MeetStatus;
  state: ConversationState;
  paused: boolean;
  people: string[];
  events: TranscriptEvent[];
  partials: Partial[];
  counterpartyLabel: string;
  activity: Activity | null;
  english: boolean;
  pending: Approval | null;
  error: string | null;
  finished: boolean;
  onNudge: (t: string) => void;
  onDecide: (d: "approved" | "rejected" | "alternative", alt?: string) => void;
  onResume: () => void;
  onLeave: () => void;
  leaving: boolean;
}) {
  const [text, setText] = useState("");
  const [alt, setAlt] = useState<{ id: string; text: string } | null>(null);
  const writing = pending && alt?.id === pending.id ? alt : null;
  return createPortal(
    <div className="flex h-dvh flex-col gap-2 p-3">
      <header className="flex shrink-0 items-center gap-2">
        <div className="min-w-0 flex-1">
          <p role="status" className="truncate text-body text-ink">
            {status === "in_meeting" && !finished ? (paused ? "Paused" : STATE_LABEL[state]) : MEET_LABEL[status]}
          </p>
          {people.length > 0 && <p className="truncate text-meta text-ink-3">With {people.join(", ")}</p>}
        </div>
        {paused && !finished && !pending && (
          <button type="button" className={`${pill} text-ink`} onClick={onResume}>
            Resume
          </button>
        )}
        {!finished && (
          <button type="button" className={`${pill} text-error`} disabled={leaving} onClick={onLeave}>
            {leaving ? "Removing…" : "Remove"}
          </button>
        )}
      </header>
      {error && (
        <p role="alert" className="shrink-0 rounded-xl bg-elevated px-3 py-2 text-meta text-ink ring-1 ring-error/40">
          {error}
        </p>
      )}
      <Transcript
        events={events}
        partials={partials}
        counterpartyLabel={counterpartyLabel}
        progressFor={noProgress}
        activity={activity}
        english={english}
        showNames
        className="flex-1"
      />
      {pending && (
        <section aria-label="Needs you" className="max-h-[55%] shrink-0 space-y-2 overflow-y-auto rounded-2xl bg-surface p-3 ring-1 ring-warning/50">
          <p className="text-meta text-warning">{APPROVAL_LABEL[pending.kind]}</p>
          <p className="text-meta text-ink-2">{pending.request_en ?? pending.request}</p>
          <p className="text-body text-ink">{pending.proposed_en ?? pending.proposed}</p>
          {writing ? (
            <>
              <textarea
                aria-label="What should Sakhi say instead?"
                className="min-h-16 w-full resize-none rounded-xl bg-bg/60 px-3 py-2 text-body text-ink ring-1 ring-line focus:outline-none focus:ring-aurora/50"
                value={writing.text}
                onChange={(e) => setAlt({ id: pending.id, text: e.target.value })}
              />
              <div className="flex gap-2">
                <button type="button" className={`${pill} flex-1 text-ink`} disabled={!writing.text.trim()} onClick={() => onDecide("alternative", writing.text.trim())}>
                  Say this
                </button>
                <button type="button" className={`${pill} text-ink-2`} onClick={() => setAlt(null)}>
                  Back
                </button>
              </div>
            </>
          ) : (
            <div className="flex flex-wrap gap-2">
              <button type="button" className={`${pill} flex-1 bg-success text-bg`} onClick={() => onDecide("approved")}>
                Approve
              </button>
              <button type="button" className={`${pill} flex-1 text-ink`} onClick={() => onDecide("rejected")}>
                Decline
              </button>
              <button type="button" className={`${pill} text-ink-2`} onClick={() => setAlt({ id: pending.id, text: "" })}>
                Say something else
              </button>
            </div>
          )}
        </section>
      )}
      {!finished && (
        <form
          className="flex shrink-0 items-center gap-1 rounded-3xl bg-surface p-1 ring-1 ring-line focus-within:ring-aurora/50"
          onSubmit={(e) => {
            e.preventDefault();
            if (!text.trim()) return;
            onNudge(text.trim());
            setText("");
          }}
        >
          <input
            aria-label="Nudge Sakhi"
            placeholder="Nudge Sakhi…"
            className="h-10 min-w-0 flex-1 bg-transparent px-3 text-body text-ink placeholder:text-ink-3 focus:outline-none"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <button type="submit" aria-label="Send nudge" disabled={!text.trim()} className="grid size-10 place-items-center rounded-full bg-aurora text-bg disabled:opacity-30">
            <ArrowUp className="size-5" />
          </button>
        </form>
      )}
    </div>,
    win.document.body,
  );
}

/** Where the transcript was, while it is floating. */
export function FloatingPlaceholder({ onBack }: { onBack: () => void }) {
  return (
    <div className="grid flex-1 place-items-center px-6 text-center">
      <div>
        <PictureInPicture2 className="mx-auto size-6 text-ink-3" aria-hidden />
        <p className="mt-3 text-body text-ink-2">The transcript is in the floating window.</p>
        <button type="button" className="mt-4 min-h-11 rounded-full px-5 text-body text-ink ring-1 ring-line hover:bg-elevated" onClick={onBack}>
          Bring it back
        </button>
      </div>
    </div>
  );
}
