import { useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Mic,
  ShieldAlert,
  Volume2,
  XCircle,
  Loader2,
  HelpCircle,
} from 'lucide-react';
import type { PendingPrompt, StepItem } from '../types';

interface StepCardProps {
  step: StepItem;
  onSpeak?: (text: string) => void;
  speakingText?: string | null;
}

function renderInlineMarkdown(text: string): React.ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, i) => {
    if (part.startsWith('**') && part.endsWith('**')) {
      return (
        <strong key={i} className="font-semibold text-[var(--text)]">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith('`') && part.endsWith('`')) {
      return (
        <code
          key={i}
          className="font-mono-code rounded px-1.5 py-0.5 text-[12px]"
          style={{ background: 'var(--accent-soft)', color: 'var(--accent-bright)' }}
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={i}>{part}</span>;
  });
}

function SimpleMarkdown({ content }: { content: string }) {
  const lines = content.split('\n');
  return (
    <div className="space-y-1.5 text-[13.5px] leading-relaxed text-[var(--text)]">
      {lines.map((line, idx) => {
        const trimmed = line.trim();
        if (!trimmed) return <div key={idx} className="h-1" />;
        if (trimmed.startsWith('### ')) {
          return (
            <h4 key={idx} className="pt-1 text-sm font-semibold text-[var(--accent-bright)]">
              {trimmed.slice(4)}
            </h4>
          );
        }
        if (trimmed.startsWith('## ')) {
          return (
            <h3 key={idx} className="pt-1 text-[15px] font-semibold text-[var(--text)]">
              {trimmed.slice(3)}
            </h3>
          );
        }
        if (trimmed.startsWith('- ') || trimmed.startsWith('* ')) {
          return (
            <div key={idx} className="flex gap-2 pl-1">
              <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent)]" />
              <div>{renderInlineMarkdown(trimmed.slice(2))}</div>
            </div>
          );
        }
        return <p key={idx}>{renderInlineMarkdown(line)}</p>;
      })}
    </div>
  );
}

export function StepCard({ step, onSpeak, speakingText }: StepCardProps) {
  const [expanded, setExpanded] = useState(false);

  // User bubble
  if (step.status === 'user') {
    const label = String(step.output?.label || '');
    const text = String(step.output?.text || '');
    return (
      <motion.div
        initial={{ opacity: 0, y: 10, scale: 0.98 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ type: 'spring', stiffness: 360, damping: 28 }}
        className="flex flex-col items-end"
      >
        <div
          className="max-w-[82%] rounded-2xl rounded-br-md px-4 py-2.5 text-[13.5px] font-medium shadow-sm"
          style={{
            background: 'var(--accent-soft)',
            border: '1px solid var(--border-strong)',
            color: 'var(--text)',
          }}
        >
          {text}
        </div>
        {label && (
          <span className="font-mono-code mt-1 text-[10px] text-[var(--text-faint)]">{label}</span>
        )}
      </motion.div>
    );
  }

  // Assistant chat / done answer
  if (step.status === 'chat' || step.status === 'done') {
    const answer = String(step.output?.final_answer || step.thought || 'Completed.');
    const isSpeaking = speakingText === answer;
    return (
      <motion.div
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.28 }}
        className="glass-card max-w-[92%] rounded-2xl rounded-tl-md p-4"
        style={{ borderColor: step.status === 'done' ? 'var(--border-strong)' : 'var(--border)' }}
      >
        <div className="mb-2 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <CheckCircle2 size={15} style={{ color: 'var(--ok)' }} />
            <span className="font-mono-code text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
              {step.status === 'done' ? 'Task Verified' : 'IOIF Assistant'}
            </span>
            {step.latency_ms ? (
              <span className="font-mono-code text-[10px] text-[var(--text-faint)]">
                {Math.round(step.latency_ms)}ms
              </span>
            ) : null}
          </div>
          {onSpeak && (
            <button
              type="button"
              onClick={() => onSpeak(answer)}
              className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-[var(--border)] px-2.5 py-0.5 text-[11px] text-[var(--text-muted)] transition hover:border-[var(--accent)] hover:text-[var(--accent-bright)]"
              title="Read reply aloud"
            >
              {isSpeaking ? <Loader2 size={11} className="animate-spin" /> : <Volume2 size={11} />}
              {isSpeaking ? 'Speaking' : 'Speak'}
            </button>
          )}
        </div>
        <SimpleMarkdown content={answer} />
      </motion.div>
    );
  }

  // Failure / verify blocked
  if (step.status === 'fail' || step.status === 'verify_blocked') {
    return (
      <motion.div
        initial={{ opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        className="max-w-[92%] rounded-2xl border p-3.5"
        style={{ background: 'var(--danger-soft)', borderColor: 'var(--danger)' }}
      >
        <div className="flex items-start gap-2.5">
          <XCircle size={16} className="mt-0.5 shrink-0" style={{ color: 'var(--danger)' }} />
          <div className="min-w-0 text-[13px] text-[var(--text)]">
            <div className="font-mono-code text-[10.5px] font-semibold uppercase tracking-wider" style={{ color: 'var(--danger)' }}>
              {step.status === 'verify_blocked' ? 'Invariant I1 Blocked' : 'Execution Failed'}
            </div>
            <p className="mt-1 break-words">{step.error || step.thought}</p>
          </div>
        </div>
      </motion.div>
    );
  }

  // Action step card (compact collapsible — AND displays fast-path Answer + Speak button!)
  const isOk = step.ok !== false;
  const isIrrev = step.risk_tier === 'irreversible';
  const fastAnswer =
    isOk && typeof step.output?.final_answer === 'string' && step.output.final_answer.trim()
      ? step.output.final_answer.trim()
      : null;
  const isSpeakingFast = Boolean(fastAnswer && speakingText === fastAnswer);
  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2 }}
      className="glass-card max-w-[92%] overflow-hidden rounded-xl"
    >
      <button
        type="button"
        onClick={() => setExpanded((e) => !e)}
        className="flex w-full cursor-pointer items-center justify-between gap-2 px-3.5 py-2.5 text-left transition hover:bg-white/[0.03]"
      >
        <div className="flex min-w-0 items-center gap-2">
          {expanded ? (
            <ChevronDown size={14} className="shrink-0 text-[var(--text-faint)]" />
          ) : (
            <ChevronRight size={14} className="shrink-0 text-[var(--text-faint)]" />
          )}
          <span
            className="font-mono-code rounded px-1.5 py-0.5 text-[10.5px] font-semibold"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent-bright)' }}
          >
            {step.backend || 'api'}:{step.action || step.status}
          </span>
          {isIrrev && (
            <span
              className="font-mono-code rounded px-1.5 py-0.5 text-[9.5px] font-semibold"
              style={{ background: 'var(--danger-soft)', color: 'var(--danger)' }}
            >
              I2
            </span>
          )}
          <span className="truncate text-[12px] text-[var(--text-muted)]">{step.thought}</span>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <span className="font-mono-code text-[10.5px] text-[var(--text-faint)]">
            {Math.round(step.latency_ms || 0)}ms
          </span>
          {isOk ? (
            <CheckCircle2 size={14} style={{ color: 'var(--ok)' }} />
          ) : (
            <XCircle size={14} style={{ color: 'var(--danger)' }} />
          )}
        </div>
      </button>

      {fastAnswer && (
        <div className="flex items-start justify-between gap-3 border-t border-[var(--border)] bg-white/[0.02] px-3.5 py-2.5">
          <div className="min-w-0 flex-1 text-[13px] text-[var(--text)]">
            <span className="font-semibold" style={{ color: 'var(--ok)' }}>
              Answer:{' '}
            </span>
            {fastAnswer}
          </div>
          {onSpeak && (
            <button
              type="button"
              onClick={() => onSpeak(fastAnswer)}
              className="inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-full border border-[var(--border)] px-2.5 py-0.5 text-[11px] text-[var(--text-muted)] transition hover:border-[var(--accent)] hover:text-[var(--accent-bright)]"
              title="Read reply aloud"
            >
              {isSpeakingFast ? (
                <Loader2 size={11} className="animate-spin" />
              ) : (
                <Volume2 size={11} />
              )}
              {isSpeakingFast ? 'Speaking' : 'Speak'}
            </button>
          )}
        </div>
      )}

      <AnimatePresence initial={false}>
        {expanded && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="border-t border-[var(--border)] bg-black/20 px-3.5 py-2.5"
          >
            {step.params && Object.keys(step.params).length > 0 && (
              <div className="mb-2">
                <div className="font-mono-code text-[9.5px] uppercase text-[var(--text-faint)]">
                  Params
                </div>
                <pre className="font-mono-code mt-0.5 max-h-36 overflow-auto rounded-lg bg-black/25 p-2 text-[11px] text-[var(--text-muted)]">
                  {JSON.stringify(step.params, null, 2)}
                </pre>
              </div>
            )}
            {step.error ? (
              <div className="font-mono-code text-[11px]" style={{ color: 'var(--danger)' }}>
                {step.error}
              </div>
            ) : (
              step.output && (
                <div>
                  <div className="font-mono-code text-[9.5px] uppercase text-[var(--text-faint)]">
                    Output
                  </div>
                  <pre className="font-mono-code mt-0.5 max-h-40 overflow-auto rounded-lg bg-black/25 p-2 text-[11px] text-[var(--text-muted)]">
                    {JSON.stringify(step.output, null, 2)}
                  </pre>
                </div>
              )
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </motion.div>
  );
}

interface PromptGateCardProps {
  prompt: PendingPrompt;
  onApprove: (approved: boolean) => void;
  onClarify: (answer: string) => void;
}

export function PromptGateCard({ prompt, onApprove, onClarify }: PromptGateCardProps) {
  const [reply, setReply] = useState('');

  if (prompt.kind === 'approve') {
    const isIrrev = prompt.data.risk_tier === 'irreversible';
    return (
      <motion.div
        initial={{ opacity: 0, y: 12, scale: 0.98 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        className="rounded-2xl border-2 p-4 shadow-lg"
        style={{
          background: isIrrev ? 'var(--danger-soft)' : 'var(--accent-soft)',
          borderColor: isIrrev ? 'var(--danger)' : 'var(--accent)',
        }}
      >
        <div className="mb-2 flex items-center gap-2">
          <ShieldAlert size={18} style={{ color: isIrrev ? 'var(--danger)' : 'var(--accent)' }} />
          <span className="font-mono-code text-xs font-semibold uppercase tracking-wider text-[var(--text)]">
            {isIrrev ? 'Invariant I2 Approval Required' : 'Action Review'}
          </span>
        </div>
        <div className="font-mono-code text-sm font-semibold text-[var(--text)]">
          {prompt.data.action}
        </div>
        {prompt.data.thought && (
          <p className="mt-1 text-xs text-[var(--text-muted)]">{prompt.data.thought}</p>
        )}
        {prompt.data.params && (
          <pre className="font-mono-code mt-2 max-h-32 overflow-auto rounded-lg bg-black/30 p-2 text-[11px] text-[var(--text)]">
            {JSON.stringify(prompt.data.params, null, 2)}
          </pre>
        )}
        <div className="mt-3 flex gap-2">
          <button
            type="button"
            onClick={() => onApprove(true)}
            className="cursor-pointer rounded-xl px-4 py-1.5 text-xs font-semibold text-black transition hover:brightness-110"
            style={{ background: 'var(--ok)' }}
          >
            Approve & Execute
          </button>
          <button
            type="button"
            onClick={() => onApprove(false)}
            className="cursor-pointer rounded-xl border border-[var(--danger)] px-4 py-1.5 text-xs font-semibold transition hover:bg-red-500/20"
            style={{ color: 'var(--danger)' }}
          >
            Reject
          </button>
        </div>
      </motion.div>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      className="rounded-2xl border p-4"
      style={{ background: 'var(--accent-soft)', borderColor: 'var(--accent)' }}
    >
      <div className="mb-1.5 flex items-center gap-2">
        <HelpCircle size={16} style={{ color: 'var(--accent-bright)' }} />
        <span className="font-mono-code text-[11px] font-semibold uppercase tracking-wider text-[var(--accent-bright)]">
          Clarification Needed
        </span>
      </div>
      <p className="text-sm font-medium text-[var(--text)]">{prompt.data.question}</p>
      {prompt.data.options && prompt.data.options.length > 0 && (
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {prompt.data.options.map((opt) => (
            <button
              key={opt}
              type="button"
              onClick={() => onClarify(opt)}
              className="cursor-pointer rounded-full border border-[var(--border-strong)] bg-[var(--surface-solid)] px-3 py-1 text-xs text-[var(--text)] transition hover:border-[var(--accent)]"
            >
              {opt}
            </button>
          ))}
        </div>
      )}
      <div className="mt-3 flex gap-2">
        <input
          value={reply}
          onChange={(e) => setReply(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && reply.trim()) {
              onClarify(reply.trim());
              setReply('');
            }
          }}
          placeholder="Type your answer..."
          className="flex-1 rounded-xl border border-[var(--border)] bg-[var(--surface-solid)] px-3 py-1.5 text-xs text-[var(--text)] outline-none focus:border-[var(--accent)]"
        />
        <button
          type="button"
          onClick={() => {
            if (!reply.trim()) return;
            onClarify(reply.trim());
            setReply('');
          }}
          className="cursor-pointer rounded-xl px-4 py-1.5 text-xs font-semibold text-black"
          style={{ background: 'var(--accent)' }}
        >
          Reply
        </button>
      </div>
    </motion.div>
  );
}

export function VoiceHeardChip({
  heard,
  onFixWord,
}: {
  heard: string;
  onFixWord: (wrong: string, right: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [right, setRight] = useState(heard);
  return (
    <div className="flex items-center justify-end gap-2 text-[11px] text-[var(--text-faint)]">
      <Mic size={11} style={{ color: 'var(--accent)' }} />
      <span className="font-mono-code">HEARD: &ldquo;{heard}&rdquo;</span>
      {!editing ? (
        <button
          type="button"
          onClick={() => {
            setRight(heard);
            setEditing(true);
          }}
          className="cursor-pointer rounded-full border border-[var(--border)] px-2 py-0.5 text-[10px] hover:border-[var(--accent)] hover:text-[var(--accent-bright)]"
        >
          Fix word
        </button>
      ) : (
        <span className="inline-flex items-center gap-1">
          <input
            value={right}
            onChange={(e) => setRight(e.target.value)}
            className="w-36 rounded border border-[var(--border-strong)] bg-[var(--surface-solid)] px-1.5 py-0.5 text-[10px] text-[var(--text)] outline-none"
          />
          <button
            type="button"
            onClick={() => {
              if (right.trim() && right.trim() !== heard.trim()) {
                onFixWord(heard.trim(), right.trim());
              }
              setEditing(false);
            }}
            className="cursor-pointer rounded px-2 py-0.5 text-[10px] font-semibold text-black"
            style={{ background: 'var(--accent)' }}
          >
            Save
          </button>
        </span>
      )}
    </div>
  );
}
