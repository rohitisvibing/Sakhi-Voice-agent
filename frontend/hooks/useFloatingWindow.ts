"use client";

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";

type PiP = { requestWindow: (o: { width: number; height: number }) => Promise<Window> };
const api = () => (typeof window === "undefined" ? undefined : (window as unknown as { documentPictureInPicture?: PiP }).documentPictureInPicture);
const never = () => () => {};

/**
 * A small always-on-top window (Document Picture-in-Picture: desktop Chrome, Edge and Firefox).
 * `supported` is false elsewhere. Must be opened from a click.
 */
export function useFloatingWindow() {
  const supported = useSyncExternalStore(never, () => Boolean(api()), () => false);
  const [win, setWin] = useState<Window | null>(null);

  const open = useCallback(async () => {
    const pip = api();
    if (!pip) return false;
    try {
      const w = await pip.requestWindow({ width: 380, height: 560 });
      for (const sheet of Array.from(document.styleSheets)) {
        try {
          const style = w.document.createElement("style");
          style.textContent = Array.from(sheet.cssRules, (r) => r.cssText).join("\n");
          w.document.head.append(style);
        } catch {
          if (!sheet.href) continue;
          const link = w.document.createElement("link");
          link.rel = "stylesheet";
          link.href = sheet.href;
          w.document.head.append(link);
        }
      }
      // Colour tokens and fonts hang off <html>; relative font URLs need our address.
      const base = w.document.createElement("base");
      base.href = document.baseURI;
      w.document.head.prepend(base);
      w.document.documentElement.className = document.documentElement.className;
      w.document.documentElement.lang = document.documentElement.lang;
      w.document.body.className = "h-dvh overflow-hidden bg-bg text-ink";
      w.document.title = "Sakhi";
      w.addEventListener("pagehide", () => setWin(null), { once: true });
      setWin(w);
      return true;
    } catch {
      return false;
    }
  }, []);

  const close = useCallback(() => win?.close(), [win]);
  useEffect(() => () => win?.close(), [win]);
  return { supported, win, open, close };
}
