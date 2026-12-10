"use client";

import { ThinkingOrb, type OrbState } from "thinking-orbs";
import type { ConversationState, MissionStatus } from "@/types/api";

/** While Sakhi herself is working, her glyph wears her colour (the violet end of the leak). */
const SAKHI = "#7c4de6";

const STATE_TO_ORB: Record<ConversationState, { state: OrbState; paused?: boolean; color?: string }> = {
  idle: { state: "breathing", paused: true },
  ready: { state: "breathing" },
  preparing: { state: "connecting", color: SAKHI },
  connecting: { state: "connecting", color: SAKHI },
  listening: { state: "listening", color: "#64616e" },
  thinking: { state: "working", color: SAKHI },
  speaking: { state: "composing", color: SAKHI },
  interrupted: { state: "listening", color: "#64616e" },
  paused: { state: "breathing", paused: true },
  awaiting_approval: { state: "breathing", color: "#8a5500" },
  completed: { state: "solving", paused: true, color: "#17703f" },
  failed: { state: "breathing", paused: true, color: "#b3263a" },
};

/** Small animated glyph for lists and transcript rows (thinking-orbs, MIT). */
export function StatusGlyph({
  state,
  size = 20,
  label,
}: {
  state: ConversationState;
  size?: 20 | 32 | 64;
  label?: string;
}) {
  const cfg = STATE_TO_ORB[state];
  return (
    <ThinkingOrb
      state={cfg.state}
      size={size}
      theme="light"
      paused={cfg.paused}
      color={cfg.color}
      aria-label={label ?? state.replace("_", " ")}
    />
  );
}

export function missionGlyphState(status: MissionStatus, conv: ConversationState | null): ConversationState {
  if (status === "active" && conv) return conv === "ready" ? "paused" : conv;
  if (status === "completed") return "completed";
  if (status === "failed") return "failed";
  if (status === "prepared") return "ready";
  return "idle";
}
