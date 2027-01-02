import { useEffect, useRef } from 'react';
import type { ThemeMeta } from '../types';

export type OrbMode = 'idle' | 'listening' | 'thinking' | 'acting' | 'verified' | 'alert';

interface VoiceOrbProps {
  theme: ThemeMeta;
  mode: OrbMode;
  size?: number;
  amplitude?: number; // 0..1 live voice level
  onClick?: () => void;
  title?: string;
}

/**
 * 60fps HTML5 Canvas liquid-energy AI voice orb.
 * Adapts automatically to the active theme palette (Solar Amber gold plasma,
 * Emerald jade liquid, Pearl translucent lens, Titanium Nothing-OS dot matrix!).
 */
export function VoiceOrb({
  theme,
  mode,
  size = 160,
  amplitude = 0,
  onClick,
  title,
}: VoiceOrbProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const ampRef = useRef(amplitude);
  const modeRef = useRef(mode);
  const themeRef = useRef(theme);

  ampRef.current = amplitude;
  modeRef.current = mode;
  themeRef.current = theme;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = size * dpr;
    canvas.height = size * dpr;
    ctx.scale(dpr, dpr);

    let raf = 0;
    let t = 0;
    let smoothAmp = 0;

    const draw = () => {
      const m = modeRef.current;
      const th = themeRef.current;
      const targetAmp =
        m === 'listening'
          ? Math.max(0.28, ampRef.current)
          : m === 'acting'
            ? 0.45
            : m === 'thinking'
              ? 0.25
              : m === 'alert'
                ? 0.55
                : 0.08;
      smoothAmp += (targetAmp - smoothAmp) * 0.14;

      const speed =
        m === 'thinking' ? 0.055 : m === 'acting' ? 0.042 : m === 'listening' ? 0.065 : 0.018;
      t += speed;

      ctx.clearRect(0, 0, size, size);
      const cx = size / 2;
      const cy = size / 2;
      const baseR = size * 0.34;

      const [r1, g1, b1] =
        m === 'alert' ? [239, 68, 68] : m === 'verified' ? [52, 211, 153] : th.orbPrimary;
      const [r2, g2, b2] =
        m === 'alert' ? [248, 113, 113] : m === 'verified' ? [16, 185, 129] : th.orbSecondary;
      const [r3, g3, b3] = th.orbAccent;
      const [rc, gc, bc] = th.orbCore;

      // Special iconic Nothing-OS / Leica dot-matrix orb for Titanium Crimson theme.
      if (th.id === 'titanium-crimson') {
        const glow = ctx.createRadialGradient(cx, cy, baseR * 0.2, cx, cy, size * 0.49);
        glow.addColorStop(0, `rgba(${r1},${g1},${b1},${0.28 + smoothAmp * 0.25})`);
        glow.addColorStop(1, 'rgba(0,0,0,0)');
        ctx.fillStyle = glow;
        ctx.beginPath();
        ctx.arc(cx, cy, size * 0.49, 0, Math.PI * 2);
        ctx.fill();

        const step = Math.max(5, Math.round(size / 14));
        const maxDist = baseR * (1.05 + smoothAmp * 0.18);
        for (let y = cy - maxDist; y <= cy + maxDist; y += step) {
          for (let x = cx - maxDist; x <= cx + maxDist; x += step) {
            const dx = x - cx;
            const dy = y - cy;
            const d = Math.hypot(dx, dy);
            if (d > maxDist) continue;
            const wave = Math.sin(d * 0.18 - t * 3.2) * 0.5 + 0.5;
            const norm = 1 - d / maxDist;
            const intensity = norm * (0.45 + 0.55 * wave) * (0.7 + smoothAmp * 0.7);
            const dotR = Math.max(0.8, step * 0.34 * Math.min(1, intensity));
            const isHot = wave > 0.58 || m === 'listening' || m === 'alert';
            ctx.fillStyle = isHot
              ? `rgba(${r1},${g1},${b1},${Math.min(1, intensity)})`
              : `rgba(250,250,250,${Math.min(0.92, intensity * 0.8)})`;
            ctx.beginPath();
            ctx.arc(x, y, dotR, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        raf = requestAnimationFrame(draw);
        return;
      }

      // Outer ambient halo
      const halo = ctx.createRadialGradient(cx, cy, baseR * 0.3, cx, cy, size * 0.5);
      halo.addColorStop(0, `rgba(${r1},${g1},${b1},${0.36 + smoothAmp * 0.24})`);
      halo.addColorStop(0.55, `rgba(${r3},${g3},${b3},${0.13 + smoothAmp * 0.1})`);
      halo.addColorStop(1, `rgba(${r1},${g1},${b1},0)`);
      ctx.fillStyle = halo;
      ctx.beginPath();
      ctx.arc(cx, cy, size * 0.5, 0, Math.PI * 2);
      ctx.fill();

      // Rotating harmonic orbit ring
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(t * 0.7);
      ctx.strokeStyle = `rgba(${r2},${g2},${b2},${0.22 + smoothAmp * 0.25})`;
      ctx.lineWidth = Math.max(1, size * 0.01);
      ctx.beginPath();
      ctx.ellipse(0, 0, baseR * 1.28, baseR * 1.12, 0.4, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();

      // Morphing organic liquid plasma layers
      const layers = 3;
      for (let l = 0; l < layers; l++) {
        ctx.save();
        ctx.beginPath();
        const pts = 72;
        const phase = t * (1 + l * 0.35) + l * 2.1;
        for (let i = 0; i <= pts; i++) {
          const ang = (i / pts) * Math.PI * 2;
          const n1 = Math.sin(ang * 3 + phase) * (0.065 + smoothAmp * 0.11);
          const n2 = Math.cos(ang * 5 - phase * 1.3) * (0.035 + smoothAmp * 0.07);
          const rad = baseR * (1 + n1 + n2 - l * 0.06);
          const px = cx + Math.cos(ang) * rad;
          const py = cy + Math.sin(ang) * rad;
          if (i === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        }
        ctx.closePath();

        const grad = ctx.createRadialGradient(
          cx - baseR * 0.28 + Math.sin(t + l) * baseR * 0.14,
          cy - baseR * 0.28 + Math.cos(t * 0.8 + l) * baseR * 0.14,
          baseR * 0.08,
          cx,
          cy,
          baseR * 1.22
        );
        if (l === 0) {
          grad.addColorStop(0, `rgba(${r2},${g2},${b2},0.92)`);
          grad.addColorStop(0.55, `rgba(${r1},${g1},${b1},0.72)`);
          grad.addColorStop(1, `rgba(${r3},${g3},${b3},0.18)`);
        } else if (l === 1) {
          grad.addColorStop(0, `rgba(${rc},${gc},${bc},0.92)`);
          grad.addColorStop(0.5, `rgba(${r2},${g2},${b2},0.48)`);
          grad.addColorStop(1, `rgba(${r1},${g1},${b1},0.0)`);
        } else {
          grad.addColorStop(0, `rgba(255,255,255,0.65)`);
          grad.addColorStop(0.35, `rgba(${rc},${gc},${bc},0.22)`);
          grad.addColorStop(1, 'rgba(255,255,255,0)');
        }
        ctx.fillStyle = grad;
        ctx.fill();
        ctx.restore();
      }

      // Crisp specular lens rim
      ctx.strokeStyle = `rgba(255,255,255,${th.isLight ? 0.65 : 0.34})`;
      ctx.lineWidth = Math.max(1, size * 0.011);
      ctx.beginPath();
      ctx.arc(cx, cy, baseR * 0.96, Math.PI * 1.08, Math.PI * 1.72);
      ctx.stroke();

      raf = requestAnimationFrame(draw);
    };

    draw();
    return () => cancelAnimationFrame(raf);
  }, [size]);

  const Interactive = onClick ? 'button' : 'div';
  return (
    <Interactive
      type={onClick ? 'button' : undefined}
      onClick={onClick}
      title={title}
      className={`relative inline-flex items-center justify-center rounded-full select-none shrink-0 ${
        onClick ? 'cursor-pointer transition-transform duration-200 hover:scale-105 active:scale-95' : ''
      }`}
      style={{ width: size, height: size }}
    >
      <canvas ref={canvasRef} style={{ width: size, height: size }} />
    </Interactive>
  );
}
