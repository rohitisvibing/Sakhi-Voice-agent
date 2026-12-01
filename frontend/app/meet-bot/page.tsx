import type { Metadata } from "next";
import { MeetBot } from "@/components/meet/MeetBot";

export const metadata: Metadata = {
  title: "Sakhi",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

/** The page Sakhi's meeting bot opens inside Google Meet. People never visit it. */
export default function MeetBotPage() {
  return <MeetBot />;
}
