import type { MeetStatus } from "@/types/api";

/** The canonical link, or null when it isn't a Google Meet link. The server checks it again. */
export function normalizeMeetUrl(raw: string): string | null {
  const m = /^(?:https:\/\/)?meet\.google\.com\/([a-z]{3}-[a-z]{4}-[a-z]{3})\/?(?:\?[^#\s]*)?$/i.exec(raw.trim());
  return m ? `https://meet.google.com/${m[1].toLowerCase()}` : null;
}

export const MEET_LABEL: Record<MeetStatus, string> = {
  preparing: "Getting ready",
  joining: "Joining the meeting",
  waiting: "Waiting to be let in",
  in_meeting: "In the meeting",
  left: "Left the meeting",
  denied: "Not let in",
  blocked: "Blocked by Google",
  failed: "Couldn't join",
};

/** What to do about it, when there is something to do. */
export const MEET_HELP: Partial<Record<MeetStatus, string>> = {
  joining: "This takes about 20 seconds.",
  waiting: "In Google Meet, click Admit when “Sakhi (AI)” asks to join.",
  denied: "Nobody admitted her within 5 minutes. Make sure the host is in the meeting, then add her again.",
  blocked: "Google refused her request. Check that the meeting lets people ask to join, then try again.",
  failed: "Check that the link works and the meeting is open, then try again.",
};
