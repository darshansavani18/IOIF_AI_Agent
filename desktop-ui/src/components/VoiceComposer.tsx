import { useCallback, useEffect, useRef, useState } from 'react';
import { Mic, MicOff, Send, Navigation, Volume2, VolumeX, Square } from 'lucide-react';
import { api } from '../api';
import type { PendingPrompt, ThemeMeta, VoiceVocab } from '../types';
import { VoiceOrb, type OrbMode } from './VoiceOrb';

interface SpeechRecResultItem {
  isFinal: boolean;
  0: { transcript: string };
}

interface SpeechRecEvent {
  resultIndex: number;
  results: ArrayLike<SpeechRecResultItem>;
}

interface SpeechRecInstance {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  onaudiostart: (() => void) | null;
  onspeechstart: (() => void) | null;
  onresult: ((ev: SpeechRecEvent) => void) | null;
  onerror: ((ev: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

interface VoiceComposerProps {
  theme: ThemeMeta;
  running: boolean;
  pendingPrompt: PendingPrompt | null;
  autoListenForApproval: boolean;
  whisperReady: boolean;
  isSpeaking: boolean;
  orbMode: OrbMode;
  autoSpeak: boolean;
  vocab: VoiceVocab;
  onToggleAutoSpeak: () => void;
  onStopSpeaking: () => void;
  onSend: (text: string, fromVoice?: boolean) => void;
  onSteer: (text: string) => void;
  onApprove: (ok: boolean, fromVoice?: boolean) => void;
  onClarify: (answer: string) => void;
  onHeard?: (text: string) => void;
  onNotice?: (msg: string) => void;
  onAmplitude?: (amp: number) => void;
  onListeningChange?: (listening: boolean) => void;
}

const APPROVE_PHRASES = new Set([
  'approve', 'approved', 'yes', 'yeah', 'yep', 'ok', 'okay', 'confirm', 'confirmed',
  'go ahead', 'do it', 'send it', 'proceed', 'accept', 'allow', 'sure', 'fine', 'send',
  'હા', 'મંજૂર', 'મોકલો', 'કરો', 'ઓકે', 'हाँ', 'मंजूर', 'भेजो', 'करो', 'ठीक है', 'ओके',
]);

const REJECT_PHRASES = new Set([
  'reject', 'rejected', 'no', 'nope', 'cancel', 'cancelled', 'stop', 'deny', 'dont',
  "don't", 'do not', 'abort', 'decline', 'never mind',
  'ના', 'નહીં', 'રદ', 'રોકો', 'નથી', 'नहीं', 'रद्द', 'रोको', 'मत भेजो', 'बंद करो',
]);

function parseVoiceApproval(raw: string): 'approve' | 'reject' | null {
  const cleaned = raw
    .toLowerCase()
    .replace(/[.!?,।:;]+/g, ' ')
    .replace(/\b(?:please|now|hey|agent|ioif)\b/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  if (!cleaned) return null;
  if (APPROVE_PHRASES.has(cleaned)) return 'approve';
  if (REJECT_PHRASES.has(cleaned)) return 'reject';
  // Check short leading keyword ("yes approve", "no cancel").
  const words = cleaned.split(' ');
  if (words.length <= 3) {
    if (words.some((w) => ['approve', 'approved', 'confirm', 'મંજૂર', 'मंजूर'].includes(w))) {
      return 'approve';
    }
    if (words.some((w) => ['reject', 'rejected', 'cancel', 'deny', 'abort', 'રદ', 'रद्द'].includes(w))) {
      return 'reject';
    }
  }
  return null;
}

function playMicCue(open: boolean) {
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(open ? 690 : 510, ctx.currentTime);
    gain.gain.setValueAtTime(0.06, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.14);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.15);
  } catch {
    /* ignore browser autoplay policy */
  }
}

function applyVocab(text: string, vocab: VoiceVocab): string {
  let out = text;
  for (const [wrong, right] of Object.entries(vocab.replacements || {})) {
    if (!wrong.trim()) continue;
    const escaped = wrong.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    out = out.replace(new RegExp(`\\b${escaped}\\b`, 'gi'), right);
  }
  return out;
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const s = String(reader.result || '');
      resolve(s.includes(',') ? s.split(',')[1] : s);
    };
    reader.onerror = () => reject(reader.error || new Error('Failed to read audio blob'));
    reader.readAsDataURL(blob);
  });
}

export function VoiceComposer({
  theme,
  running,
  pendingPrompt,
  autoListenForApproval,
  whisperReady,
  isSpeaking,
  orbMode,
  autoSpeak,
  vocab,
  onToggleAutoSpeak,
  onStopSpeaking,
  onSend,
  onSteer,
  onApprove,
  onClarify,
  onHeard,
  onNotice,
  onAmplitude,
  onListeningChange,
}: VoiceComposerProps) {
  const [text, setText] = useState('');
  const [listening, setListening] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [statusNote, setStatusNote] = useState('');
  const [statusKind, setStatusKind] = useState<'listening' | 'hearing' | 'warn'>('listening');
  const [waveAmp, setWaveAmp] = useState(0);

  const recRef = useRef<SpeechRecInstance | null>(null);
  const mediaRecRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const silenceTimerRef = useRef<number | null>(null);
  const idleTimerRef = useRef<number | null>(null);
  const warnTimerRef = useRef<number | null>(null);
  const committedRef = useRef(false);
  const textRef = useRef('');
  const runningRef = useRef(running);
  const pendingRef = useRef<PendingPrompt | null>(pendingPrompt);
  const vocabRef = useRef(vocab);
  const lastAutoPromptKeyRef = useRef('');

  textRef.current = text;
  runningRef.current = running;
  pendingRef.current = pendingPrompt;
  vocabRef.current = vocab;

  const clearTimers = useCallback(() => {
    if (silenceTimerRef.current !== null) {
      window.clearTimeout(silenceTimerRef.current);
      silenceTimerRef.current = null;
    }
    if (idleTimerRef.current !== null) {
      window.clearTimeout(idleTimerRef.current);
      idleTimerRef.current = null;
    }
  }, []);

  const showBanner = useCallback(
    (kind: 'listening' | 'hearing' | 'warn', msg: string, autoHideMs = 0) => {
      if (warnTimerRef.current !== null) {
        window.clearTimeout(warnTimerRef.current);
        warnTimerRef.current = null;
      }
      setStatusKind(kind);
      setStatusNote(msg);
      if (autoHideMs > 0) {
        warnTimerRef.current = window.setTimeout(() => setStatusNote(''), autoHideMs);
      }
    },
    []
  );

  const releaseMedia = useCallback(() => {
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((t) => t.stop());
      mediaStreamRef.current = null;
    }
    mediaRecRef.current = null;
  }, []);

  const cleanupMic = useCallback(() => {
    clearTimers();
    const r = recRef.current;
    recRef.current = null;
    if (r) {
      try {
        r.onend = null;
        r.onerror = null;
        r.stop();
      } catch {
        /* ignore */
      }
    }
    setListening(false);
    setWaveAmp(0);
    onListeningChange?.(false);
    onAmplitude?.(0);
  }, [clearTimers, onAmplitude, onListeningChange]);

  const dispatchText = useCallback(
    (raw: string, fromVoice = true) => {
      const cleaned = applyVocab(raw.replace(/\s+/g, ' ').trim(), vocabRef.current);
      if (!cleaned) return;
      onHeard?.(cleaned);
      setText('');
      const pend = pendingRef.current;
      if (pend && pend.kind === 'approve') {
        const verdict = parseVoiceApproval(cleaned);
        if (verdict === 'approve') {
          onApprove(true, fromVoice);
        } else if (verdict === 'reject') {
          onApprove(false, fromVoice);
        } else {
          const msg = `Say "Approve" / "Yes" or "Reject" / "No" (heard: "${cleaned}").`;
          showBanner('warn', msg, 3600);
          onNotice?.(msg);
        }
        return;
      }
      if (pend && pend.kind === 'clarify') {
        onClarify(cleaned);
        return;
      }
      if (runningRef.current) onSteer(cleaned);
      else onSend(cleaned, fromVoice);
    },
    [onApprove, onClarify, onHeard, onNotice, onSend, onSteer, showBanner]
  );

  const startWhisperFallback = useCallback(async () => {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      const msg = 'Microphone unavailable — use Chrome/Edge or check Windows mic privacy settings.';
      showBanner('warn', msg, 4000);
      onNotice?.(msg);
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      mediaStreamRef.current = stream;
      const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : 'audio/webm';
      const chunks: BlobPart[] = [];
      const mr = new MediaRecorder(stream, { mimeType });
      mediaRecRef.current = mr;
      setListening(true);
      onListeningChange?.(true);
      playMicCue(true);
      showBanner('listening', '● Recording (Whisper v3 HD) — click mic to send…');

      mr.ondataavailable = (ev) => {
        if (ev.data.size > 0) chunks.push(ev.data);
      };
      mr.onstop = async () => {
        releaseMedia();
        setListening(false);
        onListeningChange?.(false);
        const blob = new Blob(chunks, { type: mimeType });
        if (blob.size < 800) {
          showBanner('warn', 'Recording too short — speak a bit longer.', 2600);
          return;
        }
        setTranscribing(true);
        showBanner('hearing', 'Transcribing with Groq Whisper v3…');
        try {
          const b64 = await blobToBase64(blob);
          // Omit language so Groq Whisper v3 auto-detects ANY spoken language (99+ languages)!
          const res = await api.transcribe(b64, mimeType);
          setTranscribing(false);
          if (res.text && res.text.trim()) {
            setStatusNote('');
            playMicCue(false);
            dispatchText(res.text);
          } else {
            showBanner('warn', `No speech detected${res.reason ? ` (${res.reason})` : ''}`, 2800);
          }
        } catch (err) {
          setTranscribing(false);
          const msg = err instanceof Error ? err.message : 'Whisper transcription failed';
          showBanner('warn', msg, 4000);
          onNotice?.(msg);
        }
      };
      mr.start();
    } catch (err) {
      releaseMedia();
      setListening(false);
      onListeningChange?.(false);
      const msg = err instanceof Error ? `Mic blocked: ${err.message}` : 'Microphone denied.';
      showBanner('warn', msg, 4000);
      onNotice?.(msg);
    }
  }, [dispatchText, onListeningChange, onNotice, releaseMedia, showBanner]);

  const stopVoice = useCallback(
    (autoSubmit: boolean) => {
      if (mediaRecRef.current && mediaRecRef.current.state !== 'inactive') {
        try {
          mediaRecRef.current.stop();
        } catch {
          releaseMedia();
        }
        return;
      }
      committedRef.current = true;
      const captured = textRef.current.trim();
      cleanupMic();
      if (autoSubmit && captured) {
        setStatusNote('');
        playMicCue(false);
        dispatchText(captured);
      } else if (autoSubmit) {
        showBanner('warn', "Didn't catch anything — click Speak and talk clearly.", 2600);
      }
    },
    [cleanupMic, dispatchText, releaseMedia, showBanner]
  );

  const startVoice = useCallback(() => {
    onStopSpeaking();
    if (listening || transcribing) {
      stopVoice(true);
      return;
    }

    const SR =
      (window as unknown as { SpeechRecognition?: new () => SpeechRecInstance }).SpeechRecognition ||
      (window as unknown as { webkitSpeechRecognition?: new () => SpeechRecInstance })
        .webkitSpeechRecognition;

    if (!SR) {
      if (whisperReady) {
        void startWhisperFallback();
      } else {
        const msg = 'Use Chrome/Edge for live voice typing, or add a Groq API key for Whisper v3.';
        showBanner('warn', msg, 4500);
        onNotice?.(msg);
      }
      return;
    }

    cleanupMic();
    committedRef.current = false;
    setText('');

    const rec = new SR();
    rec.lang = navigator.language || 'en-IN';
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    recRef.current = rec;

    let finalText = '';
    let lastInterim = '';

    const finishAndSend = () => {
      if (committedRef.current) return;
      const captured =
        `${finalText} ${lastInterim}`.replace(/\s+/g, ' ').trim() || textRef.current.trim();
      committedRef.current = true;
      cleanupMic();
      if (captured) {
        setStatusNote('');
        playMicCue(false);
        dispatchText(captured);
      } else {
        showBanner('warn', "Didn't catch anything — click Speak and talk closer to the mic.", 2800);
      }
    };

    const resetSilence = () => {
      if (silenceTimerRef.current !== null) window.clearTimeout(silenceTimerRef.current);
      silenceTimerRef.current = window.setTimeout(finishAndSend, 1500);
    };

    setListening(true);
    onListeningChange?.(true);
    playMicCue(true);
    showBanner('listening', '● Listening — speak now… (auto-sends after 1.5s pause)');
    idleTimerRef.current = window.setTimeout(() => {
      if (!finalText && !lastInterim) finishAndSend();
    }, 9000);

    rec.onaudiostart = () => {
      if (!finalText && !lastInterim) {
        showBanner('listening', '● Mic active — speak now… (words appear live)');
      }
    };

    rec.onspeechstart = () => {
      if (idleTimerRef.current !== null) {
        window.clearTimeout(idleTimerRef.current);
        idleTimerRef.current = null;
      }
      showBanner('hearing', '● Hearing you… pause 1.5s to auto-send');
    };

    rec.onresult = (ev: SpeechRecEvent) => {
      if (idleTimerRef.current !== null) {
        window.clearTimeout(idleTimerRef.current);
        idleTimerRef.current = null;
      }
      // Rebuild cleanly from ev.results[0..length] with duplicate-segment guard (matches web_ui.html!)
      let interim = '';
      let prevFinal = '';
      const finalParts: string[] = [];
      for (let i = 0; i < ev.results.length; i++) {
        const res = ev.results[i];
        const seg = String(res[0]?.transcript || '').trim();
        if (!seg) continue;
        if (res.isFinal) {
          if (seg.toLowerCase() !== prevFinal.toLowerCase()) {
            finalParts.push(seg);
            prevFinal = seg;
          }
        } else {
          interim += `${seg} `;
        }
      }
      finalText = finalParts.join(' ').trim();
      lastInterim = interim.trim();
      const live = applyVocab(`${finalText} ${lastInterim}`.replace(/\s+/g, ' ').trim(), vocabRef.current);
      setText(live);
      if (live) {
        const amp = Math.min(1, 0.35 + (live.length % 10) * 0.06);
        setWaveAmp(amp);
        onAmplitude?.(amp);
        showBanner('hearing', `● Hearing: "${live.slice(-50)}"`);
        resetSilence();
      }
    };

    rec.onerror = (ev) => {
      if (ev.error === 'not-allowed' || ev.error === 'service-not-allowed') {
        committedRef.current = true;
        cleanupMic();
        const msg = 'Microphone blocked — allow mic permission in browser address bar.';
        showBanner('warn', msg, 4500);
        onNotice?.(msg);
        return;
      }
      if (ev.error === 'network' && whisperReady && !committedRef.current) {
        committedRef.current = true;
        cleanupMic();
        void startWhisperFallback();
        return;
      }
      if (ev.error === 'no-speech' && !finalText && !lastInterim) {
        committedRef.current = true;
        cleanupMic();
        showBanner('warn', 'No speech heard — click Speak and talk closer to the mic.', 2800);
        return;
      }
      if (ev.error !== 'aborted' && !committedRef.current) {
        showBanner('warn', `Voice error: ${ev.error}`, 3500);
        onNotice?.(`Voice error: ${ev.error}`);
      }
    };

    rec.onend = () => {
      if (!committedRef.current) finishAndSend();
    };

    try {
      rec.start();
    } catch {
      committedRef.current = true;
      cleanupMic();
      if (whisperReady) void startWhisperFallback();
      else showBanner('warn', 'Mic busy — click Speak again.', 2600);
    }
  }, [
    cleanupMic,
    dispatchText,
    listening,
    onAmplitude,
    onListeningChange,
    onNotice,
    onStopSpeaking,
    showBanner,
    startWhisperFallback,
    stopVoice,
    transcribing,
    whisperReady,
  ]);

  // Global Alt+M hotkey matches classic UI!
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.altKey && (ev.key === 'm' || ev.key === 'M')) {
        ev.preventDefault();
        startVoice();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [startVoice]);

  useEffect(
    () => () => {
      committedRef.current = true;
      cleanupMic();
      releaseMedia();
      if (warnTimerRef.current !== null) window.clearTimeout(warnTimerRef.current);
    },
    [cleanupMic, releaseMedia]
  );

  // Hands-free auto-listen when an I2 Approval card appears after a voice command!
  useEffect(() => {
    if (!pendingPrompt || !autoListenForApproval) {
      lastAutoPromptKeyRef.current = '';
      return;
    }
    if (pendingPrompt.kind !== 'approve') return;
    const key = `${pendingPrompt.kind}:${JSON.stringify(pendingPrompt.data || {})}`;
    if (key === lastAutoPromptKeyRef.current) return;
    lastAutoPromptKeyRef.current = key;
    if (listening || transcribing) return;
    const t = window.setTimeout(() => {
      if (pendingRef.current && pendingRef.current.kind === 'approve') {
        startVoice();
      }
    }, 450);
    return () => window.clearTimeout(t);
  }, [autoListenForApproval, listening, pendingPrompt, startVoice, transcribing]);

  const handleSubmit = () => {
    const trimmed = text.trim();
    if (!trimmed) return;
    if (listening) stopVoice(false);
    dispatchText(trimmed, false);
  };

  const isApprovalPending = pendingPrompt !== null && pendingPrompt.kind === 'approve';
  const isClarifyPending = pendingPrompt !== null && pendingPrompt.kind === 'clarify';

  const bars = Array.from({ length: 16 });

  return (
    <div className="relative">
      {statusNote && (
        <div
          className="mb-2 flex items-center justify-between rounded-full border px-3.5 py-1.5 text-xs"
          style={{
            background: 'var(--surface-solid)',
            borderColor: statusKind === 'warn' ? 'var(--danger)' : 'var(--border-strong)',
          }}
        >
          <div className="flex min-w-0 items-center gap-2">
            <span
              className={`h-2 w-2 shrink-0 rounded-full ${statusKind !== 'warn' ? 'animate-pulse' : ''}`}
              style={{ background: statusKind === 'warn' ? 'var(--danger)' : 'var(--accent)' }}
            />
            <span
              className="truncate font-medium"
              style={{ color: statusKind === 'warn' ? 'var(--danger)' : 'var(--accent-bright)' }}
            >
              {statusNote}
            </span>
          </div>
          {listening && (
            <div className="ml-2 flex h-4 shrink-0 items-center gap-[3px]">
              {bars.map((_, idx) => (
                <span
                  key={idx}
                  className="w-[2.5px] rounded-full transition-all duration-100"
                  style={{
                    background: 'var(--accent)',
                    height: `${Math.max(4, Math.min(16, 4 + Math.abs(Math.sin(idx * 0.7 + waveAmp * 8)) * 12))}px`,
                  }}
                />
              ))}
            </div>
          )}
        </div>
      )}

      <div
        className="glass-card flex items-center gap-2.5 rounded-2xl p-2 pr-2.5 transition-shadow"
        style={{
          borderColor: isApprovalPending
            ? 'var(--danger)'
            : listening
              ? 'var(--accent)'
              : 'var(--border-strong)',
          boxShadow: isApprovalPending
            ? '0 0 26px var(--danger-soft), var(--shadow)'
            : listening
              ? '0 0 28px var(--accent-glow), var(--shadow)'
              : '0 8px 32px rgba(0,0,0,0.28)',
        }}
      >
        <VoiceOrb
          theme={theme}
          mode={listening ? 'listening' : orbMode}
          size={46}
          amplitude={listening ? Math.max(0.45, waveAmp) : 0}
          onClick={startVoice}
          title={listening ? 'Stop & send voice command' : 'Click or press Alt+M to speak'}
        />

        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleSubmit();
            }
          }}
          placeholder={
            isApprovalPending
              ? 'Say "Approve" / "Yes" or "Reject" / "No"…'
              : isClarifyPending
                ? 'Speak or type your answer…'
                : running
                  ? 'Steer agent mid-flight (e.g. "Switch to YouTube")...'
                  : 'Ask IOIF-Desktop anything, or click Speak (Alt+M)…'
          }
          className="min-w-0 flex-1 bg-transparent px-1 text-[14px] text-[var(--text)] placeholder-[var(--text-faint)] outline-none"
        />

        {isSpeaking && (
          <button
            type="button"
            onClick={onStopSpeaking}
            className="inline-flex cursor-pointer items-center gap-1 rounded-xl border border-[var(--danger)] px-2.5 py-2 text-[11px] font-semibold"
            style={{ color: 'var(--danger)', background: 'var(--danger-soft)' }}
            title="Stop speaking"
          >
            <Square size={12} fill="currentColor" />
            Stop
          </button>
        )}

        <button
          type="button"
          onClick={onToggleAutoSpeak}
          className="cursor-pointer rounded-xl border border-[var(--border)] p-2 transition hover:border-[var(--accent)]"
          style={{
            color: autoSpeak ? 'var(--accent-bright)' : 'var(--text-faint)',
            background: autoSpeak ? 'var(--accent-soft)' : 'transparent',
          }}
          title={autoSpeak ? 'Auto-speak replies: ON' : 'Auto-speak replies: OFF'}
        >
          {autoSpeak ? <Volume2 size={15} /> : <VolumeX size={15} />}
        </button>

        <button
          type="button"
          onClick={startVoice}
          className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-semibold transition hover:border-[var(--accent)]"
          style={{
            borderColor: listening ? 'var(--accent)' : 'var(--border)',
            color: listening ? (theme.isLight ? '#fff' : '#09090b') : 'var(--text)',
            background: listening ? 'var(--accent)' : 'var(--surface-solid)',
          }}
          title="Click or press Alt+M to speak"
        >
          {listening ? <MicOff size={14} /> : <Mic size={14} />}
          <span className="hidden sm:inline">{listening ? 'Stop' : transcribing ? '…' : 'Speak'}</span>
        </button>

        <button
          type="button"
          onClick={handleSubmit}
          disabled={!text.trim()}
          className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-semibold transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40"
          style={{
            background: 'var(--accent)',
            color: theme.isLight ? '#ffffff' : '#09090b',
            boxShadow: text.trim() ? '0 0 14px var(--accent-glow)' : 'none',
          }}
        >
          {isApprovalPending || isClarifyPending ? (
            <Send size={13} />
          ) : running ? (
            <Navigation size={13} />
          ) : (
            <Send size={13} />
          )}
          {isApprovalPending || isClarifyPending ? 'Reply' : running ? 'Steer' : 'Send'}
        </button>
      </div>
    </div>
  );
}
