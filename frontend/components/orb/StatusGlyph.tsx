"use client";

import { ThinkingOrb, type OrbState } from "thinking-orbs";
import type { ConversationState, MissionStatus } from "@/types/api";

const STATE_TO_ORB: Record<ConversationState, { state: OrbState; paused?: boolean; color?: string }> = {
  idle: { state: "breathing", paused: true },
  ready: { state: "breathing" },
  preparing: { state: "connecting", color: "#000000" },
  connecting: { state: "connecting", color: "#000000" },
  listening: { state: "listening", color: "#6b6b6b" },
  thinking: { state: "working", color: "#000000" },
  speaking: { state: "composing", color: "#000000" },
  interrupted: { state: "listening", color: "#6b6b6b" },
  paused: { state: "breathing", paused: true },
  awaiting_approval: { state: "breathing", color: "#9a6200" },
  completed: { state: "solving", paused: true, color: "#1d7a4c" },
  failed: { state: "breathing", paused: true, color: "#c0283a" },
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
