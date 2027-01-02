import { useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { KeyRound, X, CheckCircle2 } from 'lucide-react';
import type { ProviderId } from '../types';

interface KeyModalProps {
  open: boolean;
  provider: ProviderId;
  savedStatus: Record<ProviderId, boolean>;
  onClose: () => void;
  onSave: (provider: ProviderId, key: string) => Promise<void>;
}

const LABELS: Record<ProviderId, string> = {
  gemini: 'Gemini API Key (AI Studio)',
  groq: 'Groq API Key',
  openrouter: 'OpenRouter API Key',
  ollama: 'Local Ollama (no key required)',
};

export function KeyModal({ open, provider, savedStatus, onClose, onSave }: KeyModalProps) {
  const [selected, setSelected] = useState<ProviderId>(provider);
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');

  const handleSave = async () => {
    if (!value.trim() || selected === 'ollama') return;
    setBusy(true);
    setMsg('');
    try {
      await onSave(selected, value.trim());
      setValue('');
      setMsg('Saved securely to local .env (never sent to GitHub).');
    } catch (err) {
      setMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm"
          onClick={onClose}
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.94, y: 12 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: 8 }}
            className="glass-panel w-full max-w-md rounded-2xl p-5"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-4 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <KeyRound size={17} style={{ color: 'var(--accent-bright)' }} />
                <h3 className="text-sm font-semibold text-[var(--text)]">Provider API Keys</h3>
              </div>
              <button
                type="button"
                onClick={onClose}
                className="cursor-pointer rounded-lg p-1 text-[var(--text-muted)] hover:text-[var(--text)]"
              >
                <X size={16} />
              </button>
            </div>

            <div className="mb-3 grid grid-cols-2 gap-2">
              {(['gemini', 'groq', 'openrouter', 'ollama'] as ProviderId[]).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => {
                    setSelected(p);
                    setMsg('');
                  }}
                  className="flex cursor-pointer items-center justify-between rounded-xl border px-3 py-2 text-xs font-medium capitalize transition"
                  style={{
                    borderColor: selected === p ? 'var(--accent)' : 'var(--border)',
                    background: selected === p ? 'var(--accent-soft)' : 'transparent',
                    color: 'var(--text)',
                  }}
                >
                  <span>{p}</span>
                  {savedStatus[p] && <CheckCircle2 size={13} style={{ color: 'var(--ok)' }} />}
                </button>
              ))}
            </div>

            <label className="block text-[11px] text-[var(--text-muted)]">{LABELS[selected]}</label>
            <input
              type="password"
              disabled={selected === 'ollama'}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder={selected === 'ollama' ? 'Runs locally at 127.0.0.1:11434' : 'Paste API key…'}
              className="font-mono-code mt-1.5 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-solid)] px-3 py-2 text-xs text-[var(--text)] outline-none focus:border-[var(--accent)] disabled:opacity-50"
            />
            {msg && <p className="mt-2 text-xs text-[var(--accent-bright)]">{msg}</p>}

            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={onClose}
                className="cursor-pointer rounded-xl border border-[var(--border)] px-3.5 py-1.5 text-xs text-[var(--text-muted)]"
              >
                Close
              </button>
              <button
                type="button"
                disabled={busy || !value.trim() || selected === 'ollama'}
                onClick={handleSave}
                className="cursor-pointer rounded-xl px-4 py-1.5 text-xs font-semibold text-black disabled:opacity-40"
                style={{ background: 'var(--accent)' }}
              >
                {busy ? 'Saving…' : 'Save to .env'}
              </button>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
