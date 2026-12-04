"use client";

import { useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { signInWithGoogle, signInWithPassword } from "@/lib/supabase";
import { AgentOrb } from "@/components/orb/AgentOrb";
import { GREETINGS } from "./greetings";

const ScriptField = dynamic(() => import("./ScriptField"), { ssr: false });

/** What a signed-out visitor sees: her orb, saying hello in every script she speaks. */
export function Landing() {
  const reduce = useReducedMotion();
  const [lang, setLang] = useState<string | null>(null);
  const [noGl, setNoGl] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [narrow, setNarrow] = useState(false);
  const plain = reduce || noGl;

  useEffect(() => {
    const m = window.matchMedia("(max-width: 640px)");
    const set = () => setNarrow(m.matches);
    set();
    m.addEventListener("change", set);
    return () => m.removeEventListener("change", set);
  }, []);

  // Without particles, the greetings still take turns, as plain words.
  const [i, setI] = useState(0);
  useEffect(() => {
    if (!plain) return;
    const t = setInterval(() => setI((n) => (n + 1) % GREETINGS.length), 2600);
    return () => clearInterval(t);
  }, [plain]);
  const shown = plain ? null : lang;

  return (
    <main className="relative min-h-dvh overflow-hidden bg-bg">
      {/* The room light, so there's never a blank screen while the scene loads. */}
      <div
        aria-hidden
        className="pointer-events-none fixed inset-0"
        style={{ background: `radial-gradient(60% 45% at 50% ${narrow ? 30 : 34}%, rgb(157 176 255 / 0.10), transparent 70%)` }}
      />
      <div className="fixed inset-0" aria-hidden>
        {plain ? (
          <div className="absolute inset-x-0 top-[16%] mx-auto flex flex-col items-center">
            <div className="size-56 sm:size-64">
              <AgentOrb state="ready" label="" />
            </div>
            <p className="mt-6 font-serif text-[2.5rem] leading-none text-ink sm:text-[3.25rem]">{GREETINGS[i].text}</p>
            <p className="mt-4 text-meta text-ink-3">{GREETINGS[i].lang}</p>
          </div>
        ) : (
          <ScriptField onWord={setLang} onFail={() => setNoGl(true)} stageY={narrow ? 0.3 : 0.34} />
        )}
      </div>

      <div className="pointer-events-none relative z-10 flex min-h-dvh flex-col px-6 pt-[calc(1.25rem+env(safe-area-inset-top))] pb-[calc(1.5rem+env(safe-area-inset-bottom))] sm:px-12 sm:pt-8 sm:pb-10">
        <p className="font-serif text-[1.75rem] leading-none text-ink">Sakhi</p>

        <div className={`flex-1 ${narrow ? "min-h-[48dvh]" : "min-h-[56dvh]"}`} />
        <p className="sr-only">Sakhi speaks {GREETINGS.map((g) => g.lang).join(", ")}.</p>
        <p aria-hidden className="mb-auto h-5 text-center text-meta text-ink-3">
          <AnimatePresence mode="wait">
            {shown && (
              <motion.span key={shown} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.4 }}>
                {shown}
              </motion.span>
            )}
          </AnimatePresence>
        </p>

        <div className="pointer-events-auto mt-10 grid gap-8 sm:mt-14 sm:grid-cols-[1fr_auto] sm:items-end">
          <div>
            <h1 className="font-serif text-[3rem] leading-[0.95] tracking-[-0.01em] text-ink sm:text-[4.5rem]">Say it once.</h1>
            <p className="mt-3 max-w-md text-lead text-ink-2">She says it in their language.</p>
            <p className="mt-1 text-body text-ink-3">In person or in Google Meet.</p>
          </div>

          <div className="flex w-full flex-col items-stretch sm:w-80">
            <button
              type="button"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                setError(null);
                try {
                  await signInWithGoogle();
                } catch {
                  setError("Couldn't reach Google. Try again.");
                  setBusy(false);
                }
              }}
              className="inline-flex h-13 items-center justify-center gap-3 rounded-full bg-ink px-6 text-body font-medium text-bg transition-[transform,opacity] hover:opacity-90 active:scale-[0.98] disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora focus-visible:ring-offset-2 focus-visible:ring-offset-bg"
            >
              <GoogleMark />
              {busy ? "Opening Google…" : "Continue with Google"}
            </button>
            <p role="alert" className="mt-2 min-h-5 text-center text-meta text-error">
              {error}
            </p>
            <EmailSignIn onError={setError} />
          </div>
        </div>

        <p className="pointer-events-auto mt-8 flex flex-wrap items-baseline gap-x-4 gap-y-1 text-meta text-ink-3 sm:mt-10">
          <span>First mission free, then ₹499 a month.</span>
          <Link href="/legal" className="rounded underline-offset-4 hover:text-ink-2 hover:underline">
            Terms
          </Link>
        </p>
      </div>
    </main>
  );
}

const field =
  "h-12 w-full rounded-full bg-surface px-5 text-body text-ink ring-1 ring-line placeholder:text-ink-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora";

/** Accounts made by an admin (e.g. a reviewer's test login) sign in here; nobody signs up here. */
function EmailSignIn({ onError }: { onError: (e: string | null) => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const emailRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) emailRef.current?.focus();
  }, [open]);

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="mt-2 rounded-full px-3 py-1.5 text-meta text-ink-2 underline-offset-4 hover:text-ink hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora"
      >
        Sign in with email
      </button>
    );
  }
  return (
    <form
      className="mt-2 flex w-full flex-col gap-3"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        onError(null);
        let ok = false;
        try {
          ok = await signInWithPassword(email.trim(), password);
        } catch {
          ok = false;
        }
        if (!ok) {
          onError("That email and password don't match.");
          setBusy(false);
        }
      }}
    >
      <label htmlFor="signin-email" className="sr-only">
        Email
      </label>
      <input
        id="signin-email"
        ref={emailRef}
        type="email"
        autoComplete="email"
        required
        placeholder="Email"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        className={field}
      />
      <label htmlFor="signin-password" className="sr-only">
        Password
      </label>
      <input
        id="signin-password"
        type="password"
        autoComplete="current-password"
        required
        placeholder="Password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        className={field}
      />
      <button
        type="submit"
        disabled={busy}
        className="h-12 rounded-full px-6 text-body font-medium text-aurora ring-1 ring-aurora/40 transition-colors hover:bg-aurora-soft disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-aurora"
      >
        {busy ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}

function GoogleMark() {
  return (
    <svg viewBox="0 0 48 48" className="size-5" aria-hidden="true">
      <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
      <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
      <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
    </svg>
  );
}
