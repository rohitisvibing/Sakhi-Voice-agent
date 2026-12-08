"use client";

/**
 * Sakhi's orb as a particle cloud that keeps re-forming into "hello" in another script.
 * One THREE.Points; the shader eases every particle from where it was to where it's going,
 * each with its own delay, so words ripple into shape. Coordinates are CSS pixels.
 */

import { useEffect, useRef } from "react";
import * as THREE from "three";
import { GREETINGS } from "./greetings";
import { drawsAsInk, isVivid } from "@/lib/theme";

const GOLDEN = Math.PI * (3 - Math.sqrt(5));
const T_SPHERE = 1700; // resting as her orb
const T_TO_WORD = 1700; // streaming into the word (delays included)
const T_WORD = 2000; // holding the word
const T_TO_SPHERE = 1500;

const vertex = /* glsl */ `
  attribute vec3 aFrom;
  attribute vec3 aTo;
  attribute float aFromSphere;
  attribute float aToSphere;
  attribute float aSeed;
  uniform float uT;
  uniform float uTime;
  uniform float uRadius;
  uniform vec2 uCenter;
  uniform vec2 uPointer;
  uniform vec2 uTilt;
  uniform float uDpr;
  uniform float uScale;
  varying float vSeed;
  varying float vDepth;

  vec3 sphere(vec3 p) {
    float a = uTime * 0.22 + uTilt.x;
    float c = cos(a), s = sin(a);
    p = vec3(c * p.x + s * p.z, p.y, -s * p.x + c * p.z);
    float b = uTilt.y;
    float cb = cos(b), sb = sin(b);
    p = vec3(p.x, cb * p.y - sb * p.z, sb * p.y + cb * p.z);
    float breathe = 1.0 + 0.015 * sin(uTime * 1.3);
    return vec3(uCenter + p.xy * uRadius * breathe, p.z);
  }

  void main() {
    vSeed = aSeed;
    vec3 a = aFromSphere > 0.5 ? sphere(aFrom) : vec3(aFrom.xy, 0.0);
    vec3 b = aToSphere > 0.5 ? sphere(aTo) : vec3(aTo.xy, 0.0);
    float t = clamp((uT - aSeed * 0.4) / 0.6, 0.0, 1.0);
    t = t * t * (3.0 - 2.0 * t);
    vec3 p = mix(a, b, t);
    // Swing out sideways on the way, so the stream reads as a current, not a fade.
    float arc = sin(3.14159 * t);
    vec2 dir = normalize(b.xy - a.xy + vec2(0.0001));
    p.xy += vec2(-dir.y, dir.x) * arc * (40.0 + 90.0 * aSeed) * (aSeed > 0.5 ? 1.0 : -1.0);
    // A little life in a held word.
    p.xy += vec2(sin(uTime * 1.7 + aSeed * 40.0), cos(uTime * 1.3 + aSeed * 30.0)) * 0.6;
    // Make way for the pointer.
    vec2 away = p.xy - uPointer;
    float d = length(away);
    p.xy += normalize(away + vec2(0.0001)) * (1.0 - smoothstep(0.0, 110.0, d)) * 26.0;
    vDepth = p.z;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(p.xy, 0.0, 1.0);
    gl_PointSize = (1.6 + 1.1 * (p.z * 0.5 + 0.5) + aSeed * 0.6) * uDpr * uScale;
  }
`;

const fragment = /* glsl */ `
  uniform vec3 uAurora;
  uniform vec3 uEmber;
  uniform float uGain;
  varying float vSeed;
  varying float vDepth;
  void main() {
    vec2 c = gl_PointCoord - 0.5;
    float r = length(c);
    if (r > 0.5) discard;
    float soft = smoothstep(0.5, 0.0, r);
    vec3 col = vSeed > 0.93 ? uEmber : uAurora;
    float alpha = min(1.0, soft * (0.55 + 0.45 * (vDepth * 0.5 + 0.5)) * uGain);
    gl_FragColor = vec4(col, alpha);
  }
`;

/** Pixels of `text` drawn in the device's own font for that script, or null if it can't draw it. */
function sample(text: string, maxW: number, maxH: number): Float32Array | null {
  const cw = 1200;
  const ch = 300;
  const canvas = document.createElement("canvas");
  canvas.width = cw;
  canvas.height = ch;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) return null;
  const family = getComputedStyle(document.body).fontFamily || "system-ui, sans-serif";
  const draw = (s: string) => {
    ctx.clearRect(0, 0, cw, ch);
    ctx.fillStyle = "#fff";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = `600 200px ${family}`;
    const w = ctx.measureText(s).width;
    if (w > cw * 0.94) ctx.font = `600 ${Math.floor((200 * cw * 0.94) / w)}px ${family}`;
    ctx.fillText(s, cw / 2, ch / 2);
    return ctx.getImageData(0, 0, cw, ch).data;
  };
  const px = draw(text);
  // A script without a font draws as identical boxes: compare with a codepoint nobody draws.
  const tofu = draw("͸".repeat([...text].length));
  let same = true;
  for (let i = 3; i < px.length; i += 4 * 97) {
    if ((px[i] > 128) !== (tofu[i] > 128)) {
      same = false;
      break;
    }
  }
  if (same) return null;
  const pts: number[] = [];
  let minX = cw, maxX = 0, minY = ch, maxY = 0;
  for (let y = 0; y < ch; y += 2) {
    for (let x = 0; x < cw; x += 2) {
      if (px[(y * cw + x) * 4 + 3] > 140) {
        pts.push(x, y);
        if (x < minX) minX = x;
        if (x > maxX) maxX = x;
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
      }
    }
  }
  if (pts.length < 40) return null;
  const scale = Math.min(maxW / (maxX - minX || 1), maxH / (maxY - minY || 1));
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  const out = new Float32Array(pts.length);
  for (let i = 0; i < pts.length; i += 2) {
    out[i] = (pts[i] - cx) * scale;
    out[i + 1] = -(pts[i + 1] - cy) * scale;
  }
  return out;
}

export interface FieldProps {
  /** The language now on screen, or null while she's an orb. */
  onWord: (lang: string | null) => void;
  /** WebGL isn't available: the page shows its fallback. */
  onFail: () => void;
  /** Vertical centre of the stage, as a share of the viewport height from the top. */
  stageY: number;
}

export default function ScriptField({ onWord, onFail, stageY }: FieldProps) {
  const host = useRef<HTMLDivElement>(null);
  const cb = useRef({ onWord, onFail });
  useEffect(() => {
    cb.current = { onWord, onFail };
  }, [onWord, onFail]);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: false, alpha: true, powerPreference: "low-power" });
    } catch {
      cb.current.onFail();
      return;
    }
    const small = Math.min(window.innerWidth, window.innerHeight) < 600 || (navigator.hardwareConcurrency ?? 8) <= 4;
    const N = small ? 3200 : 6000;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    renderer.setPixelRatio(dpr);
    el.appendChild(renderer.domElement);
    renderer.domElement.setAttribute("aria-hidden", "true");
    renderer.domElement.style.display = "block";

    const scene = new THREE.Scene();
    const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, -10, 10);

    // Unit-sphere positions, in the same golden-angle layout as the app's orb.
    const unit = new Float32Array(N * 3);
    for (let i = 0; i < N; i++) {
      const y = 1 - (i / (N - 1)) * 2;
      const r = Math.sqrt(1 - y * y);
      const th = GOLDEN * i;
      unit.set([Math.cos(th) * r, y, Math.sin(th) * r], i * 3);
    }
    const seeds = new Float32Array(N);
    for (let i = 0; i < N; i++) seeds[i] = ((i * 9301 + 49297) % 233280) / 233280;

    const geo = new THREE.BufferGeometry();
    const from = new THREE.BufferAttribute(unit.slice(), 3);
    const to = new THREE.BufferAttribute(unit.slice(), 3);
    const fromS = new THREE.BufferAttribute(new Float32Array(N).fill(1), 1);
    const toS = new THREE.BufferAttribute(new Float32Array(N).fill(1), 1);
    geo.setAttribute("position", new THREE.BufferAttribute(new Float32Array(N * 3), 3));
    geo.setAttribute("aFrom", from);
    geo.setAttribute("aTo", to);
    geo.setAttribute("aFromSphere", fromS);
    geo.setAttribute("aToSphere", toS);
    geo.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 1));

    const css = getComputedStyle(document.documentElement);
    // Raw sRGB values: the shader writes them straight to the screen, like the CSS does.
    const color = (v: string, d: string) => {
      const c = new THREE.Color();
      c.setStyle((css.getPropertyValue(v) || d).trim(), THREE.LinearSRGBColorSpace);
      return new THREE.Vector3(c.r, c.g, c.b);
    };
    const uniforms = {
      uT: { value: 1 },
      uTime: { value: 0 },
      uRadius: { value: 150 },
      uCenter: { value: new THREE.Vector2() },
      uPointer: { value: new THREE.Vector2(1e5, 1e5) },
      uTilt: { value: new THREE.Vector2() },
      uDpr: { value: dpr },
      uAurora: { value: color("--orb-ink", "#ffffff") },
      uEmber: { value: color("--orb-ember", "#ffd7c4") },
      // On the light leak, white points need a little more body to read against the pink.
      uScale: { value: isVivid() ? 1.3 : 1 },
      uGain: { value: isVivid() ? 1.35 : 1 },
    };
    const mat = new THREE.ShaderMaterial({
      vertexShader: vertex,
      fragmentShader: fragment,
      uniforms,
      transparent: true,
      depthWrite: false,
      // On colour or dark: additive light. On a plain light page: dark dots painted normally.
      blending: drawsAsInk() ? THREE.NormalBlending : THREE.AdditiveBlending,
    });
    const points = new THREE.Points(geo, mat);
    points.frustumCulled = false;
    scene.add(points);

    let w = 0;
    let h = 0;
    let words: ({ lang: string; pts: Float32Array } | null)[] = [];
    const layout = () => {
      w = el.clientWidth;
      h = el.clientHeight;
      renderer.setSize(w, h, false);
      renderer.domElement.style.width = `${w}px`;
      renderer.domElement.style.height = `${h}px`;
      camera.left = -w / 2;
      camera.right = w / 2;
      camera.top = h / 2;
      camera.bottom = -h / 2;
      camera.updateProjectionMatrix();
      const cy = h / 2 - h * stageY;
      uniforms.uCenter.value.set(0, cy);
      uniforms.uRadius.value = Math.min(w * 0.3, h * 0.2, 210);
      const maxW = Math.min(w * 0.88, 920);
      const maxH = Math.min(h * 0.2, 190);
      words = GREETINGS.map((g) => {
        const pts = sample(g.text, maxW, maxH);
        if (!pts) return null;
        for (let i = 1; i < pts.length; i += 2) pts[i] += cy;
        return { lang: g.lang, pts };
      });
    };
    layout();

    // Every particle gets a pixel of the word; small words reuse pixels with a little scatter.
    const aim = (word: Float32Array) => {
      const n = word.length / 2;
      const arr = to.array as Float32Array;
      for (let i = 0; i < N; i++) {
        const k = ((i * 7919) % n) * 2;
        const jitter = i >= n ? 1.6 : 0;
        arr[i * 3] = word[k] + (seeds[i] - 0.5) * jitter;
        arr[i * 3 + 1] = word[k + 1] + (seeds[(i + 17) % N] - 0.5) * jitter;
        arr[i * 3 + 2] = 0;
      }
    };
    const setFromCurrent = () => {
      (from.array as Float32Array).set(to.array as Float32Array);
      (fromS.array as Float32Array).set(toS.array as Float32Array);
      from.needsUpdate = fromS.needsUpdate = true;
    };
    const toSphere = () => {
      setFromCurrent();
      (to.array as Float32Array).set(unit);
      (toS.array as Float32Array).fill(1);
      to.needsUpdate = toS.needsUpdate = true;
    };
    const toWord = (word: Float32Array) => {
      setFromCurrent();
      aim(word);
      (toS.array as Float32Array).fill(0);
      to.needsUpdate = toS.needsUpdate = true;
    };

    let phase: "sphere" | "toWord" | "word" | "toSphere" = "sphere";
    let phaseAt = performance.now();
    let next = 0;
    let raf = 0;
    let running = true;
    const start = performance.now();
    const tilt = new THREE.Vector2();
    const tiltGoal = new THREE.Vector2();

    const frame = (now: number) => {
      raf = requestAnimationFrame(frame);
      const since = now - phaseAt;
      if (phase === "sphere" && since > T_SPHERE) {
        let tries = 0;
        while (!words[next % words.length] && tries++ < words.length) next++;
        const word = words[next % words.length];
        if (word) {
          toWord(word.pts);
          cb.current.onWord(word.lang);
          next++;
          phase = "toWord";
        }
        phaseAt = now;
      } else if (phase === "toWord" && since > T_TO_WORD) {
        phase = "word";
        phaseAt = now;
      } else if (phase === "word" && since > T_WORD) {
        toSphere();
        cb.current.onWord(null);
        phase = "toSphere";
        phaseAt = now;
      } else if (phase === "toSphere" && since > T_TO_SPHERE) {
        phase = "sphere";
        phaseAt = now;
      }
      const moving = phase === "toWord" ? T_TO_WORD : phase === "toSphere" ? T_TO_SPHERE : 0;
      uniforms.uT.value = moving ? Math.min(1, (now - phaseAt) / moving) : 1;
      uniforms.uTime.value = (now - start) / 1000;
      tilt.lerp(tiltGoal, 0.04);
      uniforms.uTilt.value.copy(tilt);
      renderer.render(scene, camera);
    };
    raf = requestAnimationFrame(frame);

    const onMove = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      const x = e.clientX - r.left - w / 2;
      const y = h / 2 - (e.clientY - r.top);
      uniforms.uPointer.value.set(x, y);
      tiltGoal.set((x / w) * 0.6, (-y / h) * 0.5);
    };
    const onLeave = () => uniforms.uPointer.value.set(1e5, 1e5);
    const onVisible = () => {
      if (document.hidden && running) {
        running = false;
        cancelAnimationFrame(raf);
      } else if (!document.hidden && !running) {
        running = true;
        phaseAt = performance.now();
        raf = requestAnimationFrame(frame);
      }
    };
    let resizeT: ReturnType<typeof setTimeout> | undefined;
    const onResize = () => {
      clearTimeout(resizeT);
      resizeT = setTimeout(() => {
        layout();
        // Wherever it was, start the cycle again from her orb at the new size.
        (to.array as Float32Array).set(unit);
        (toS.array as Float32Array).fill(1);
        to.needsUpdate = toS.needsUpdate = true;
        setFromCurrent();
        phase = "sphere";
        phaseAt = performance.now();
        cb.current.onWord(null);
      }, 150);
    };
    window.addEventListener("pointermove", onMove, { passive: true });
    document.addEventListener("pointerleave", onLeave);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("resize", onResize);

    return () => {
      cancelAnimationFrame(raf);
      clearTimeout(resizeT);
      window.removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerleave", onLeave);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("resize", onResize);
      geo.dispose();
      mat.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [stageY]);

  return <div ref={host} className="absolute inset-0" />;
}
