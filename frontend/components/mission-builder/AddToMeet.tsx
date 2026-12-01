"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation } from "@tanstack/react-query";
import { Video } from "lucide-react";
import { api } from "@/services/api";
import { normalizeMeetUrl } from "@/lib/meet";
import { useMe } from "@/components/shell/AuthGate";
import { Button } from "@/components/ui/button";
import { ErrorNote } from "@/components/shell/ErrorNote";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";

const field =
  "h-12 w-full rounded-2xl bg-surface/80 px-4 text-body text-ink ring-1 ring-line placeholder:text-ink-3 focus:outline-none focus:ring-aurora/60";

/** Paste a meeting link, say what you're called there, confirm, and Sakhi asks to join. */
export function AddToMeet({ missionId, objective }: { missionId: string; objective: string }) {
  const router = useRouter();
  const me = useMe();
  const [link, setLink] = useState("");
  const [name, setName] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const url = normalizeMeetUrl(link);
  const bad = touched && link.trim() !== "" && !url;
  const mine = name ?? me?.name ?? "";

  const join = useMutation({
    mutationFn: async () => {
      const c = await api.createConversation(missionId, "meet", true, { meet_url: url!, meet_principal_name: mine.trim() || undefined });
      await api.join(c.id);
      return c;
    },
    onSuccess: (c) => router.push(`/conversations/${c.id}`),
  });

  return (
    <section aria-label="Add Sakhi to a Google Meet" className="mx-auto mt-10 w-full max-w-md space-y-4 text-left">
      <div>
        <label htmlFor="meet-link" className="mb-1 block text-meta text-ink-2">
          Meeting link
        </label>
        <input
          id="meet-link"
          type="url"
          inputMode="url"
          autoComplete="off"
          className={field}
          placeholder="https://meet.google.com/abc-defg-hij"
          value={link}
          onChange={(e) => setLink(e.target.value)}
          onBlur={() => setTouched(true)}
          aria-invalid={bad}
          aria-describedby={bad ? "meet-link-error" : undefined}
        />
        {bad && (
          <p id="meet-link-error" role="alert" className="mt-1.5 text-meta text-error">
            Paste a Google Meet link, like meet.google.com/abc-defg-hij.
          </p>
        )}
      </div>
      <div>
        <label htmlFor="meet-name" className="mb-1 block text-meta text-ink-2">
          Your name in Google Meet
        </label>
        <input id="meet-name" className={field} maxLength={80} autoComplete="name" value={mine} onChange={(e) => setName(e.target.value)} />
        <p className="mt-1.5 text-meta text-ink-3">Alone with her, you play the other side. When others join, she works for you.</p>
      </div>
      <div className="pt-4 text-center">
        <Button
          size="lg"
          disabled={!url}
          onClick={() => {
            join.reset();
            setConfirming(true);
          }}
          className="h-14 rounded-full px-10 text-lead shadow-[0_10px_50px_-10px_rgb(157_176_255/0.7)]"
        >
          <Video className="size-5" aria-hidden /> Add Sakhi
        </Button>
      </div>

      <Sheet open={confirming} onOpenChange={(o) => !join.isPending && setConfirming(o)}>
        <SheetContent
          side="bottom"
          className="mx-auto max-h-[90dvh] w-full max-w-xl gap-5 overflow-y-auto rounded-t-[2rem] border-0 bg-surface px-6 pb-[calc(1.5rem+env(safe-area-inset-bottom))] pt-7 ring-1 ring-aurora/30 sm:bottom-6 sm:rounded-[2rem]"
        >
          <div>
            <SheetTitle className="font-serif text-[2rem] font-normal leading-tight text-ink">Add Sakhi to this meeting?</SheetTitle>
            <SheetDescription className="mt-1 text-body text-ink-2">{url?.replace("https://", "")}</SheetDescription>
          </div>
          <p className="border-l-2 border-aurora/70 pl-3.5 text-body text-ink">{objective}</p>
          <ul className="list-disc space-y-1.5 pl-5 text-meta text-ink-2">
            <li>Someone in the meeting has to admit her.</li>
            <li>She says she&apos;s an AI and that the conversation is transcribed. Tell people beforehand too: the meeting service also records it and deletes it after an hour.</li>
            <li>She leaves after 30 minutes, or when you remove her.</li>
          </ul>
          <ErrorNote error={join.error} />
          <div className="flex items-center gap-2">
            <Button className="h-12 flex-1 rounded-full" disabled={join.isPending} onClick={() => join.mutate()}>
              {join.isPending ? "Adding…" : "Add Sakhi"}
            </Button>
            <Button variant="secondary" className="h-12 rounded-full px-6" disabled={join.isPending} onClick={() => setConfirming(false)}>
              Cancel
            </Button>
          </div>
        </SheetContent>
      </Sheet>
    </section>
  );
}
