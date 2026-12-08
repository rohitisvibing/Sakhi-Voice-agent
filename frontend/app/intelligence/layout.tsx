import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Sakhi Intelligence",
  description: "Diagnose voice conversations: what happened, where it went wrong, and what to fix.",
};

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
