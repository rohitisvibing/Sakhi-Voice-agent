/** Canvas and WebGL can't read CSS: this tells them whether the page is light or dark. */

export type RGB = [number, number, number];

export function isLightTheme(): boolean {
  if (typeof window === "undefined") return true;
  const hex = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  const m = /^#?([0-9a-f]{6})$/i.exec(hex);
  if (!m) return true;
  const n = parseInt(m[1], 16);
  const lum = (0.299 * ((n >> 16) & 255) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255;
  return lum > 0.5;
}

/** The element sits on the light leak (vivid colour): draw as light, not as ink. */
export function isVivid(el?: Element | null): boolean {
  if (typeof window === "undefined") return false;
  return getComputedStyle(el ?? document.documentElement).getPropertyValue("--vivid").trim() === "1";
}

/** Draw dark marks on a light page (true), or light on dark or on colour (false). */
export function drawsAsInk(el?: Element | null): boolean {
  return isLightTheme() && !isVivid(el);
}

/** A colour drawn for a dark page, made to read on a light one: greys invert, colours darken. */
export function forLight([r, g, b]: RGB): RGB {
  if (Math.abs(r - g) < 8 && Math.abs(g - b) < 8) return [255 - r, 255 - g, 255 - b];
  return [r * 0.62, g * 0.62, b * 0.62];
}
