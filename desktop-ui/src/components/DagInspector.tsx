import { motion } from 'framer-motion';
import { CheckCircle2, ShieldAlert, Cpu, Eye, Play, Sparkles, XCircle } from 'lucide-react';
import type { ProfilerSummary, StepItem } from '../types';

interface DagInspectorProps {
  fsmState: string;
  steps: StepItem[];
  profiler: ProfilerSummary;
}

interface DagNodeSpec {
  id: string;
  num: string;
  label: string;
  sub: string;
  x: number;
  y: number;
  icon: typeof Eye;
}

const NODES: DagNodeSpec[] = [
  { id: 'OBSERVE', num: '01', label: 'OBSERVE', sub: 'Screen / Memory', x: 24, y: 38, icon: Eye },
  { id: 'THINK', num: '02', label: 'THINK', sub: 'LLM / Fast Router', x: 184, y: 38, icon: Sparkles },
  { id: 'GATE', num: '03', label: 'I2 GATE', sub: 'Policy & Safety', x: 184, y: 146, icon: ShieldAlert },
  { id: 'ACT', num: '04', label: 'ACT', sub: 'API / UIA / HID', x: 24, y: 146, icon: Play },
  { id: 'VERIFY', num: '05', label: 'VERIFY', sub: 'Post-Condition', x: 24, y: 254, icon: Cpu },
  { id: 'DONE', num: '06', label: 'VERIFIED', sub: 'Outcome Logged', x: 184, y: 254, icon: CheckCircle2 },
];

function getActiveStage(fsm: string, steps: StepItem[]): string {
  const s = fsm.toUpperCase();
  if (s === 'VERIFIED') return 'DONE';
  if (s === 'FAILED' || s === 'ABORTED') return 'GATE';
  if (s === 'PLAN_PENDING' || s === 'CLARIFYING') return 'GATE';
  if (s === 'VERIFYING') return 'VERIFY';
  if (s === 'EXECUTING') {
    const last = steps[steps.length - 1];
    if (!last) return 'OBSERVE';
    if (last.action === 'capture_screen') return 'OBSERVE';
    if (last.status === 'act') return 'ACT';
    return 'THINK';
  }
  return 'OBSERVE';
}

const STAGE_ORDER = ['OBSERVE', 'THINK', 'GATE', 'ACT', 'VERIFY', 'DONE'];

export function DagInspector({ fsmState, steps, profiler }: DagInspectorProps) {
  const active = getActiveStage(fsmState, steps);
  const activeIdx = STAGE_ORDER.indexOf(active);
  const isError = fsmState === 'FAILED' || fsmState === 'ABORTED';
  const actionSteps = steps.filter((s) => s.status === 'act');

  const nodeState = (id: string) => {
    const idx = STAGE_ORDER.indexOf(id);
    if (id === active) return isError ? 'error' : fsmState === 'VERIFIED' ? 'verified' : 'active';
    if (idx < activeIdx || fsmState === 'VERIFIED') return 'done';
    return 'idle';
  };

  return (
    <div className="flex h-full flex-col gap-3">
      <div className="dot-grid relative overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--surface-solid)] p-3">
        <div className="mb-2 flex items-center justify-between">
          <span className="font-mono-code text-[10px] font-semibold uppercase tracking-widest text-[var(--text-muted)]">
            IOIF Runtime Flow
          </span>
          <span
            className="font-mono-code rounded-full px-2 py-0.5 text-[10px] font-semibold"
            style={{
              background: isError ? 'var(--danger-soft)' : 'var(--accent-soft)',
              color: isError ? 'var(--danger)' : 'var(--accent-bright)',
            }}
          >
            {fsmState}
          </span>
        </div>

        <div className="relative mx-auto h-[338px] w-[332px]">
          <svg className="pointer-events-none absolute inset-0 h-full w-full" viewBox="0 0 332 338">
            <defs>
              <marker
                id="arrow"
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="5"
                markerHeight="5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--accent)" />
              </marker>
              <marker
                id="arrowMuted"
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="5"
                markerHeight="5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--border-strong)" />
              </marker>
            </defs>
            {[
              { d: 'M 148 70 L 182 70', idx: 0 },
              { d: 'M 246 102 L 246 144', idx: 1 },
              { d: 'M 184 178 L 150 178', idx: 2 },
              { d: 'M 86 210 L 86 252', idx: 3 },
              { d: 'M 148 286 L 182 286', idx: 4 },
            ].map((edge) => {
              const hot = activeIdx > edge.idx || fsmState === 'VERIFIED';
              return (
                <motion.path
                  key={edge.d}
                  d={edge.d}
                  fill="none"
                  stroke={hot ? 'var(--accent)' : 'var(--border-strong)'}
                  strokeWidth={hot ? 2.2 : 1.4}
                  strokeDasharray={edge.idx === activeIdx ? '5 4' : undefined}
                  markerEnd={hot ? 'url(#arrow)' : 'url(#arrowMuted)'}
                  initial={false}
                  animate={{ opacity: hot ? 1 : 0.6 }}
                />
              );
            })}
          </svg>

          {NODES.map((n) => {
            const st = nodeState(n.id);
            const Icon = n.id === 'DONE' && isError ? XCircle : n.icon;
            const borderColor =
              st === 'error'
                ? 'var(--danger)'
                : st === 'active' || st === 'verified'
                  ? 'var(--accent)'
                  : st === 'done'
                    ? 'var(--border-strong)'
                    : 'var(--border)';
            const bg =
              st === 'verified'
                ? 'var(--accent-soft)'
                : st === 'error'
                  ? 'var(--danger-soft)'
                  : 'var(--surface-elevated)';
            return (
              <motion.div
                key={n.id}
                initial={false}
                animate={{
                  scale: st === 'active' ? 1.03 : 1,
                }}
                transition={{ type: 'spring', stiffness: 320, damping: 24 }}
                className="absolute flex h-[64px] w-[124px] flex-col justify-between rounded-xl px-3 py-2"
                style={{
                  left: n.x,
                  top: n.y,
                  border: `1px solid ${borderColor}`,
                  background: bg,
                  boxShadow:
                    st === 'active' || st === 'verified'
                      ? '0 0 18px var(--accent-glow)'
                      : 'none',
                }}
              >
                <div className="flex items-center justify-between">
                  <span className="font-mono-code text-[9px] font-semibold text-[var(--text-faint)]">
                    {n.num}
                  </span>
                  <Icon
                    size={13}
                    style={{
                      color:
                        st === 'error'
                          ? 'var(--danger)'
                          : st === 'active' || st === 'verified' || st === 'done'
                            ? 'var(--accent-bright)'
                            : 'var(--text-faint)',
                    }}
                  />
                </div>
                <div>
                  <div className="font-mono-code text-[11px] font-semibold text-[var(--text)]">
                    {n.label}
                  </div>
                  <div className="truncate text-[9.5px] text-[var(--text-muted)]">{n.sub}</div>
                </div>
              </motion.div>
            );
          })}
        </div>
      </div>

      {/* Compact backend telemetry bar */}
      <div className="grid grid-cols-3 gap-2">
        {[
          { k: 'P50', v: `${profiler.p50_ms || 0}ms` },
          { k: 'FAST-PATH', v: `${Math.round((profiler.fast_path_rate || 0) * 100)}%` },
          { k: 'OK RATE', v: `${Math.round((profiler.ok_rate || 0) * 100)}%` },
        ].map((tile) => (
          <div
            key={tile.k}
            className="glass-card rounded-xl px-2.5 py-2 text-center"
          >
            <div className="font-mono-code text-[9px] tracking-wider text-[var(--text-faint)]">
              {tile.k}
            </div>
            <div className="font-mono-code text-xs font-semibold text-[var(--text)]">{tile.v}</div>
          </div>
        ))}
      </div>

      {/* Action trace mini-table */}
      <div className="glass-card min-h-0 flex-1 overflow-y-auto rounded-2xl p-2.5">
        <div className="mb-1.5 font-mono-code text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
          Executed Actions ({actionSteps.length})
        </div>
        {actionSteps.length === 0 ? (
          <div className="py-5 text-center text-[11px] text-[var(--text-faint)]">
            Run a mission to trace tool execution here.
          </div>
        ) : (
          <div className="space-y-1">
            {actionSteps.slice(-8).map((s) => (
              <div
                key={`${s.step}-${s.action}`}
                className="font-mono-code flex items-center justify-between rounded-lg border border-[var(--border)] px-2 py-1 text-[10px]"
              >
                <span className="truncate text-[var(--text)]">
                  {String(s.step).padStart(2, '0')} {s.backend}:{s.action}
                </span>
                <span
                  className="ml-2 shrink-0"
                  style={{ color: s.ok === false ? 'var(--danger)' : 'var(--ok)' }}
                >
                  {Math.round(s.latency_ms || 0)}ms
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
