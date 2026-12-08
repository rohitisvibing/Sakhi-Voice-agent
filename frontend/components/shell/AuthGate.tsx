"use client";

import { createContext, Suspense, useContext, useEffect, useRef, useState } from "react";
import type { Session } from "@supabase/supabase-js";
import { usePathname } from "next/navigation";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/services/api";
import { supabase } from "@/lib/supabase";
import { Landing } from "@/components/landing/Landing";

export interface Me {
  id: string;
  name: string | null;
  email: string | null;
  avatar: string | null;
}

const MeContext = createContext<Me | null>(null);

/** The signed-in person, or null when sign-in is off. */
export function useMe() {
  return useContext(MeContext);
}

export async function signOut() {
  await supabase?.auth.signOut();
}

function meFrom(s: Session): Me {
  const m = s.user.user_metadata ?? {};
  return { id: s.user.id, name: m.full_name ?? m.name ?? null, email: s.user.email ?? null, avatar: m.avatar_url ?? m.picture ?? null };
}

// These paths, and everything under them, open without signing in.
const PUBLIC_PATHS = ["/legal", "/meet-bot", "/intelligence/demo"];
const isPublic = (path: string) => PUBLIC_PATHS.some((p) => path === p || path.startsWith(`${p}/`));

function PathWatcher({ onChange }: { onChange: (path: string) => void }) {
  const pathname = usePathname();
  useEffect(() => onChange(pathname), [pathname, onChange]);
  return null;
}

/**
 * The page always renders, so its static shell paints first; once the browser knows
 * nobody is signed in (and the backend asks for sign-in), the sign-in screen replaces it.
 */
export function AuthGate({ children }: { children: React.ReactNode }) {
  const qc = useQueryClient();
  const [path, setPath] = useState<string | null>(null);
  const [session, setSession] = useState<Session | null | undefined>(supabase ? undefined : null);
  const userId = useRef<string | null | undefined>(undefined);
  const required = useQuery({ queryKey: ["auth-required"], queryFn: async () => (await api.session()).required, staleTime: Infinity });

  useEffect(() => {
    if (!supabase) return;
    supabase.auth.getSession().then(({ data }) => setSession(data.session));
    const { data } = supabase.auth.onAuthStateChange((_event, s) => {
      // A different person (or nobody) now: nothing cached for the last one may show.
      const id = s?.user.id ?? null;
      if (userId.current !== undefined && userId.current !== id) qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "auth-required" });
      userId.current = id;
      setSession(s);
    });
    return () => data.subscription.unsubscribe();
  }, [qc]);

  const signedOut =
    supabase !== null && session === null && required.data === true && path !== null && !isPublic(path);
  return (
    <MeContext.Provider value={session ? meFrom(session) : null}>
      <Suspense fallback={null}>
        <PathWatcher onChange={setPath} />
      </Suspense>
      {signedOut ? <Landing /> : children}
    </MeContext.Provider>
  );
}
