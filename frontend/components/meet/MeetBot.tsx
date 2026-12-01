"use client";

import { useEffect, useRef, useState } from "react";
import { wsUrl } from "@/services/api";
import { useAudioEngine } from "@/hooks/useAudioEngine";
import { cn } from "@/lib/utils";

const MAX_BUFFERED = 250; // 25 s of sound kept while reconnecting

/**
 * Runs inside the meeting bot: the meeting's sound is this page's microphone, and what it plays
 * is heard in the meeting. The page itself is Sakhi's video tile. The server changes every few
 * minutes, so it reconnects on its own and keeps the sound it heard meanwhile.
 */
export function MeetBot() {
  const audio = useAudioEngine();
  const engine = useRef(audio);
  const hearRef = useRef<(pcm: ArrayBuffer) => void>(() => {});
  const [speaking, setSpeaking] = useState(false);
  useEffect(() => {
    engine.current = audio;
  });

  useEffect(() => {
    const token = window.location.hash.slice(1);
    if (!token) return;
    let ws: WebSocket | null = null;
    let ready = false;
    let over = false;
    let tries = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const waiting: ArrayBuffer[] = [];
    const say = (m: object) => ws?.readyState === WebSocket.OPEN && ws.send(JSON.stringify(m));

    const hear = (pcm: ArrayBuffer) => {
      if (ready && ws?.readyState === WebSocket.OPEN) ws.send(pcm);
      else {
        waiting.push(pcm);
        if (waiting.length > MAX_BUFFERED) waiting.shift();
      }
    };
    hearRef.current = hear;
    const silence = () => {
      engine.current.stopAll();
      setSpeaking(false);
    };
    const connect = () => {
      const sock = new WebSocket(wsUrl("/ws/meet"));
      ws = sock;
      ready = false;
      sock.onopen = () => sock.send(JSON.stringify({ type: "hello", token }));
      sock.onmessage = (e) => {
        if (sock !== ws || typeof e.data !== "string") return;
        const m = JSON.parse(e.data);
        switch (m.type) {
          case "ready":
            tries = 0;
            ready = true;
            for (const pcm of waiting.splice(0)) sock.send(pcm);
            break;
          case "audio":
            setSpeaking(true);
            engine.current.enqueue(m.turn, m.data, m.rate);
            break;
          case "end":
            engine.current.endTurn(m.turn, () => {
              setSpeaking(false);
              say({ type: "done", turn: m.turn });
            });
            break;
          case "clear":
            silence();
            break;
          case "rollover":
            // Reconnect now: on Vercel the old socket takes many seconds to finish closing.
            silence();
            connect();
            sock.close();
            break;
          case "bye":
            over = true;
            silence();
            break;
        }
      };
      sock.onclose = (e) => {
        if (sock !== ws || over) return;
        ready = false;
        silence(); // a half-said line is not finished by the next server
        if (e.code === 4401) return;
        timer = setTimeout(connect, Math.min(4000, 150 * 2 ** tries++));
      };
    };
    const ping = setInterval(() => ready && say({ type: "ping" }), 15000);
    (async () => {
      await engine.current.unlock();
      await engine.current.startMic((pcm) => hearRef.current(pcm));
      if (!over) connect();
    })();
    return () => {
      over = true;
      clearTimeout(timer);
      clearInterval(ping);
      ws?.close();
    };
  }, []);

  return (
    <main className="grid h-dvh place-items-center overflow-hidden bg-bg">
      <div className="relative grid place-items-center">
        <span
          aria-hidden
          className={cn(
            "absolute size-[26rem] rounded-full bg-aurora/10 ring-1 ring-aurora/20 transition-transform duration-500",
            speaking ? "scale-110 animate-pulse" : "scale-75",
          )}
        />
        {/* eslint-disable-next-line @next/next/no-img-element -- one fixed icon, shown as the video tile */}
        <img src="/sakhi-tile.png" alt="Sakhi" width={256} height={256} className="relative size-64 rounded-[3.5rem]" />
      </div>
    </main>
  );
}
