import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Activity,
  Camera,
  Check,
  Code2,
  Eye,
  FileText,
  FolderOpen,
  Globe,
  KeyRound,
  Monitor,
  OctagonX,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Workflow,
  Zap,
} from 'lucide-react';
import { api } from './api';
import { DagInspector } from './components/DagInspector';
import { KeyModal } from './components/KeyModal';
import { ProgressRing } from './components/ProgressRing';
import { PromptGateCard, StepCard, VoiceHeardChip } from './components/StepCard';
import { VoiceComposer } from './components/VoiceComposer';
import { VoiceOrb, type OrbMode } from './components/VoiceOrb';
import {
  DEFAULT_MODELS,
  THEMES,
  type AppStateResponse,
  type ChatSummary,
  type InspectorTab,
  type ProviderId,
  type RunModeId,
  type SandboxFile,
  type ThemeId,
  type VoiceVocab,
} from './types';

const QUICK_MISSIONS = [
  {
    icon: Code2,
    title: 'Run VS Code File',
    prompt: 'Run my program currently working on VS Code.',
    hint: 'Native UIA button invoke',
  },
  {
    icon: Globe,
    title: 'YouTube Search',
    prompt: 'Open YouTube on Chrome and search TMKOC.',
    hint: 'Exact UTF-8 fast-path',
  },
  {
    icon: Monitor,
    title: 'Inspect Windows',
    prompt: 'List running apps',
    hint: 'Instant Win32 snapshot',
  },
  {
    icon: Camera,
    title: 'Capture Screen',
    prompt: 'Take screenshot',
    hint: 'Live vision preview',
  },
];

const PIPELINE_STAGES = ['Observe', 'Think', 'Plan', 'Act', 'Verify'] as const;

function getProgressPercent(state: AppStateResponse | null): number {
  if (!state) return 0;
  const fsm = state.fsm_state.toUpperCase();
  if (fsm === 'VERIFIED') return 100;
  if (fsm === 'IDLE') return state.steps.length > 0 ? 100 : 0;
  if (fsm === 'ABORTED' || fsm === 'FAILED') return Math.min(90, Math.max(18, state.steps.length * 20));
  if (fsm === 'PLAN_PENDING' || fsm === 'CLARIFYING') return 52;
  if (fsm === 'VERIFYING') return 88;
  return Math.min(82, Math.max(22, 18 + state.steps.length * 14));
}

function getActivePipelineIndex(fsm: string, stepsCount: number): number {
  switch (fsm.toUpperCase()) {
    case 'VERIFIED':
    case 'VERIFYING':
      return 4;
    case 'EXECUTING':
      return stepsCount <= 1 ? 1 : 3;
    case 'PLAN_PENDING':
    case 'CLARIFYING':
      return 2;
    case 'CHATTING':
      return 1;
    default:
      return stepsCount > 0 ? 4 : -1;
  }
}

export default function App() {
  const [themeId, setThemeId] = useState<ThemeId>(
    () => (localStorage.getItem('ioif_theme') as ThemeId) || 'solar-amber'
  );
  const [provider, setProvider] = useState<ProviderId>('gemini');
  const [modelId, setModelId] = useState(DEFAULT_MODELS.gemini);
  const [mode, setMode] = useState<RunModeId>('auto');
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>('overview');
  const [keyModalOpen, setKeyModalOpen] = useState(false);

  // Safety-first opt-in defaults (ONLY Auto-Safe is ON by default!)
  const [autoApproveSafe, setAutoApproveSafe] = useState(true);
  const [fullPcAccess, setFullPcAccess] = useState(false);
  const [allowShell, setAllowShell] = useState(false);
  const [allowLiveInput, setAllowLiveInput] = useState(false);
  const [attachScreen, setAttachScreen] = useState(false);
  const [autoSpeak, setAutoSpeak] = useState(
    () => localStorage.getItem('ioif_auto_speak') !== '0'
  );

  // Live backend state
  const [appState, setAppState] = useState<AppStateResponse | null>(null);
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [chatQuery, setChatQuery] = useState('');
  const [files, setFiles] = useState<SandboxFile[]>([]);
  const [previewFile, setPreviewFile] = useState<{ path: string; content: string } | null>(null);
  const [screenNonce, setScreenNonce] = useState(Date.now());
  const [screenMissing, setScreenMissing] = useState(false);
  const [vocab, setVocab] = useState<VoiceVocab>({ terms: [], replacements: {} });
  const [lastHeard, setLastHeard] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [brainStatus, setBrainStatus] = useState<string>('');
  const [speakingText, setSpeakingText] = useState<string | null>(null);
  const [micListening, setMicListening] = useState(false);
  const [micAmp, setMicAmp] = useState(0);
  const [lastInputWasVoice, setLastInputWasVoice] = useState(false);
  const [editingChatId, setEditingChatId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState('');

  const feedEndRef = useRef<HTMLDivElement | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const lastSpokenKeyRef = useRef<string>('');
  const prevStepCountRef = useRef<number>(0);

  useEffect(() => {
    localStorage.setItem('ioif_auto_speak', autoSpeak ? '1' : '0');
  }, [autoSpeak]);

  const stopSpeaking = useCallback(() => {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current = null;
    }
    try {
      window.speechSynthesis?.cancel();
    } catch {
      /* ignore */
    }
    setSpeakingText(null);
  }, []);

  const speakBrowserFallback = useCallback((text: string) => {
    if (!window.speechSynthesis) {
      setSpeakingText(null);
      return;
    }
    try {
      const utter = new SpeechSynthesisUtterance(text.slice(0, 500));
      utter.rate = 0.96;
      utter.pitch = 0.88;
      const voices = window.speechSynthesis.getVoices() || [];
      const ukMale =
        voices.find((v) => /en[-_]gb/i.test(v.lang) && /george|ryan|daniel|male/i.test(v.name)) ||
        voices.find((v) => /en[-_]gb/i.test(v.lang));
      if (ukMale) utter.voice = ukMale;
      utter.onend = () => setSpeakingText(null);
      utter.onerror = () => setSpeakingText(null);
      setSpeakingText(text);
      window.speechSynthesis.speak(utter);
    } catch {
      setSpeakingText(null);
    }
  }, []);

  const theme = useMemo(
    () => THEMES.find((t) => t.id === themeId) ?? THEMES[0],
    [themeId]
  );

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', themeId);
    localStorage.setItem('ioif_theme', themeId);
  }, [themeId]);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 3200);
  }, []);

  const refreshState = useCallback(async () => {
    try {
      const st = await api.getState();
      setAppState(st);
      if (st.steps.length > prevStepCountRef.current) {
        const last = st.steps[st.steps.length - 1];
        if (last.screenshot_rel_path || last.action === 'capture_screen') {
          setScreenNonce(Date.now());
        }
        prevStepCountRef.current = st.steps.length;
      } else if (st.steps.length < prevStepCountRef.current) {
        prevStepCountRef.current = st.steps.length;
      }
    } catch {
      /* backend restarting */
    }
  }, []);

  const refreshChats = useCallback(async () => {
    try {
      const data = await api.listChats(chatQuery);
      setChats(data.chats);
    } catch {
      /* ignore */
    }
  }, [chatQuery]);

  const refreshFiles = useCallback(async () => {
    try {
      const data = await api.listFiles();
      setFiles(data.files);
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    void refreshState();
    void refreshChats();
    void refreshFiles();
    api.getVoiceVocab().then(setVocab).catch(() => undefined);
    const id = window.setInterval(() => void refreshState(), 900);
    return () => window.clearInterval(id);
  }, [refreshChats, refreshFiles, refreshState]);

  useEffect(() => {
    void refreshChats();
  }, [chatQuery, appState?.chat_count, refreshChats]);

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [appState?.steps.length, appState?.pending_prompt?.kind]);

  const handleSpeak = useCallback(
    async (text: string) => {
      const clean = text
        .replace(/```[\s\S]*?```/g, ' code block shown on screen ')
        .replace(/[*_`#>]/g, ' ')
        .trim();
      if (!clean) return;
      stopSpeaking();
      try {
        setSpeakingText(text);
        const blob = await api.speak(clean);
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        audioRef.current = audio;
        audio.onended = () => {
          URL.revokeObjectURL(url);
          if (audioRef.current === audio) audioRef.current = null;
          setSpeakingText(null);
        };
        audio.onerror = () => {
          URL.revokeObjectURL(url);
          if (audioRef.current === audio) audioRef.current = null;
          speakBrowserFallback(clean);
        };
        await audio.play();
      } catch {
        // Fallback smoothly to built-in browser speechSynthesis if edge-tts or autoplay fails.
        speakBrowserFallback(clean);
      }
    },
    [speakBrowserFallback, stopSpeaking]
  );

  // Auto-speak newest reply — INCLUDING fast-path action steps (`api:open_url`, `search_web`, etc.)!
  useEffect(() => {
    if (!appState || appState.running) return;
    const last = appState.steps[appState.steps.length - 1];
    if (!last) return;
    const ans = typeof last.output?.final_answer === 'string' ? last.output.final_answer.trim() : '';
    if (!ans) return;
    const key = `${appState.chat_id}:${last.step}:${ans.slice(0, 60)}`;
    if (key === lastSpokenKeyRef.current) return;
    lastSpokenKeyRef.current = key;
    if (!autoSpeak) return;
    void handleSpeak(ans);
  }, [appState, autoSpeak, handleSpeak]);

  const handleSend = useCallback(
    async (instruction: string, fromVoice = false) => {
      setLastInputWasVoice(fromVoice);
      try {
        await api.runTask({
          provider,
          model_id: modelId,
          mode,
          instruction,
          attach_screen: attachScreen,
          auto_approve_safe: autoApproveSafe,
          full_pc_access: fullPcAccess,
          allow_shell: allowShell,
          allow_live_input: allowLiveInput,
        });
        await refreshState();
      } catch (err) {
        showToast(err instanceof Error ? err.message : String(err));
      }
    },
    [
      allowLiveInput,
      allowShell,
      attachScreen,
      autoApproveSafe,
      fullPcAccess,
      mode,
      modelId,
      provider,
      refreshState,
      showToast,
    ]
  );

  const handleSteer = useCallback(
    async (note: string) => {
      try {
        await api.steer(note);
        showToast(`Steering sent: "${note}"`);
      } catch (err) {
        showToast(err instanceof Error ? err.message : String(err));
      }
    },
    [showToast]
  );

  const handleKill = useCallback(async () => {
    try {
      await api.kill();
      showToast('Kill-Switch engaged — agent halted.');
      await refreshState();
    } catch (err) {
      showToast(err instanceof Error ? err.message : String(err));
    }
  }, [refreshState, showToast]);

  const handleNewChat = useCallback(async () => {
    try {
      await api.clearChat();
      setLastHeard(null);
      await refreshState();
      await refreshChats();
    } catch (err) {
      showToast(err instanceof Error ? err.message : String(err));
    }
  }, [refreshChats, refreshState, showToast]);

  const handleLoadChat = useCallback(
    async (id: string) => {
      try {
        await api.loadChat(id);
        await refreshState();
      } catch (err) {
        showToast(err instanceof Error ? err.message : String(err));
      }
    },
    [refreshState, showToast]
  );

  const handleRenameChat = useCallback(
    async (id: string) => {
      if (!editingTitle.trim()) return;
      try {
        await api.renameChat(id, editingTitle.trim());
        setEditingChatId(null);
        await refreshChats();
      } catch (err) {
        showToast(err instanceof Error ? err.message : String(err));
      }
    },
    [editingTitle, refreshChats, showToast]
  );

  const handleDeleteChat = useCallback(
    async (id: string) => {
      try {
        await api.deleteChat(id);
        await refreshChats();
        await refreshState();
      } catch (err) {
        showToast(err instanceof Error ? err.message : String(err));
      }
    },
    [refreshChats, refreshState, showToast]
  );

  const handleTestBrain = async () => {
    setBrainStatus('Pinging…');
    try {
      const res = await api.testBrain(provider, modelId);
      setBrainStatus(`${res.model_id} • ${res.latency_ms}ms`);
      showToast(`Brain online: ${res.model_id} (${res.latency_ms}ms)`);
    } catch (err) {
      setBrainStatus('Error');
      showToast(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCapture = async () => {
    try {
      await api.capture();
      setScreenMissing(false);
      setScreenNonce(Date.now());
      await refreshFiles();
      showToast('Screen captured.');
    } catch (err) {
      showToast(err instanceof Error ? err.message : String(err));
    }
  };

  const handleFixWord = async (wrong: string, right: string) => {
    try {
      const updated = await api.updateVoiceVocab({ wrong, right, term: right });
      setVocab(updated);
      showToast(`Learned: "${wrong}" → "${right}"`);
    } catch (err) {
      showToast(err instanceof Error ? err.message : String(err));
    }
  };

  const fsm = appState?.fsm_state || 'IDLE';
  const running = Boolean(appState?.running);
  const steps = appState?.steps || [];
  const progressPct = getProgressPercent(appState);
  const activeStageIdx = getActivePipelineIndex(fsm, steps.length);
  const profiler = appState?.security.profiler ?? {
    total_steps: 0,
    ok_rate: 0,
    fast_path_rate: 0,
    anchor_cache_hit_rate: 0,
    p50_ms: 0,
    p95_ms: 0,
    total_tokens: 0,
  };
  const mem = appState?.memory;

  const orbMode: OrbMode = micListening
    ? 'listening'
    : appState?.pending_prompt
      ? 'alert'
      : fsm === 'FAILED' || fsm === 'ABORTED'
        ? 'alert'
        : running
          ? steps.some((s) => s.status === 'act')
            ? 'acting'
            : 'thinking'
          : fsm === 'VERIFIED'
            ? 'verified'
            : 'idle';

  const statusColor =
    fsm === 'VERIFIED'
      ? 'var(--ok)'
      : fsm === 'FAILED' || fsm === 'ABORTED'
        ? 'var(--danger)'
        : running
          ? 'var(--accent-bright)'
          : 'var(--text-muted)';

  return (
    <div className="app-aurora flex h-screen w-screen flex-col p-2.5 text-[var(--text)]">
      {/* Main Window Shell */}
      <div className="glass-panel flex min-h-0 flex-1 flex-col overflow-hidden rounded-[22px]">
        {/* TOP COMMAND BAR */}
        <header className="flex h-14 shrink-0 items-center justify-between gap-2 border-b border-[var(--border)] px-3.5">
          {/* Left: Brand + Status */}
          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={() => setSidebarOpen((s) => !s)}
              className="cursor-pointer rounded-lg p-1.5 text-[var(--text-muted)] transition hover:bg-white/[0.06] hover:text-[var(--text)]"
              title="Toggle Missions sidebar"
            >
              {sidebarOpen ? <PanelLeftClose size={16} /> : <PanelLeftOpen size={16} />}
            </button>

            <div
              className="flex h-8 w-8 items-center justify-center rounded-xl"
              style={{
                background: 'var(--accent-soft)',
                border: '1px solid var(--border-strong)',
                boxShadow: '0 0 16px var(--accent-glow)',
              }}
            >
              <Zap size={16} style={{ color: 'var(--accent-bright)' }} />
            </div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold tracking-tight">IOIF-Desktop</span>
              <span
                className="font-mono-code inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider"
                style={{
                  borderColor: statusColor,
                  color: statusColor,
                  background: 'rgba(255,255,255,0.03)',
                }}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${running ? 'animate-pulse' : ''}`}
                  style={{ background: statusColor }}
                />
                {fsm}
              </span>
            </div>
          </div>

          {/* Center: Mode switcher + Provider selector */}
          <div className="hidden items-center gap-2 lg:flex">
            <div className="flex rounded-xl border border-[var(--border)] bg-[var(--surface-solid)] p-0.5">
              {(
                [
                  ['auto', 'Auto'],
                  ['chat', 'Chat'],
                  ['ioif', 'Agent'],
                  ['standard', 'Std'],
                ] as [RunModeId, string][]
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setMode(id)}
                  className="cursor-pointer rounded-lg px-2.5 py-1 text-[11px] font-medium transition"
                  style={{
                    background: mode === id ? 'var(--accent-soft)' : 'transparent',
                    color: mode === id ? 'var(--accent-bright)' : 'var(--text-muted)',
                  }}
                >
                  {label}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-1.5 rounded-xl border border-[var(--border)] bg-[var(--surface-solid)] px-2 py-1">
              <select
                value={provider}
                onChange={(e) => {
                  const p = e.target.value as ProviderId;
                  setProvider(p);
                  setModelId(DEFAULT_MODELS[p]);
                  setBrainStatus('');
                }}
                className="cursor-pointer bg-transparent text-[11.5px] font-medium capitalize text-[var(--text)] outline-none"
              >
                <option value="gemini" className="bg-[#141416] text-white">Gemini</option>
                <option value="groq" className="bg-[#141416] text-white">Groq</option>
                <option value="openrouter" className="bg-[#141416] text-white">OpenRouter</option>
                <option value="ollama" className="bg-[#141416] text-white">Ollama</option>
              </select>
              <span className="h-3.5 w-[1px] bg-[var(--border)]" />
              <input
                value={modelId}
                onChange={(e) => setModelId(e.target.value)}
                className="font-mono-code w-36 bg-transparent text-[10.5px] text-[var(--text-muted)] outline-none"
                title="Model ID"
              />
              <button
                type="button"
                onClick={handleTestBrain}
                className="cursor-pointer rounded-md px-1.5 py-0.5 text-[10px] font-semibold transition hover:bg-white/[0.08]"
                style={{ color: 'var(--accent-bright)' }}
                title={brainStatus || 'Ping active AI brain'}
              >
                Ping
              </button>
              <button
                type="button"
                onClick={() => setKeyModalOpen(true)}
                className="cursor-pointer rounded-md p-1 text-[var(--text-muted)] hover:text-[var(--text)]"
                title="Manage API Keys (.env)"
              >
                <KeyRound size={12} />
              </button>
            </div>
          </div>

          {/* Right: Themes + Kill-Switch */}
          <div className="flex items-center gap-1.5">
            {/* Instant 4-Theme Switcher */}
            <div
              className="flex items-center gap-1 rounded-full border border-[var(--border)] bg-[var(--surface-solid)] px-1.5 py-1"
              title="Switch UI Theme"
            >
              {THEMES.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setThemeId(t.id)}
                  title={t.name}
                  className="h-3.5 w-3.5 cursor-pointer rounded-full transition-transform hover:scale-125"
                  style={{
                    background: t.swatch,
                    boxShadow: themeId === t.id ? `0 0 0 2px var(--text)` : 'none',
                  }}
                />
              ))}
            </div>

            <button
              type="button"
              onClick={handleKill}
              className="inline-flex cursor-pointer items-center gap-1 rounded-xl border px-2.5 py-1.5 text-[11px] font-semibold transition hover:brightness-110"
              style={{
                borderColor: 'var(--danger)',
                background: 'var(--danger-soft)',
                color: 'var(--danger)',
              }}
              title="Emergency Stop / Revoke Capability Token"
            >
              <OctagonX size={13} />
              <span className="hidden sm:inline">Kill-Switch</span>
            </button>
          </div>
        </header>

        {/* ALWAYS-VISIBLE PERMISSIONS BAR (never hidden on laptop screens!) */}
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--border)] bg-black/[0.12] px-4 py-1.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-mono-code mr-1 text-[9.5px] font-semibold uppercase tracking-wider text-[var(--text-faint)]">
              Permissions:
            </span>
            {(
              [
                ['Auto-Safe', autoApproveSafe, setAutoApproveSafe, 'Auto-approve safe reversible steps'],
                ['Full PC Access', fullPcAccess, setFullPcAccess, 'Opt-in HostPathGuard access'],
                ['Shell / Apps', allowShell, setAllowShell, 'Opt-in apps, VS Code, browser & shell'],
                ['Live Mouse/KB', allowLiveInput, setAllowLiveInput, 'Opt-in live HID input'],
                ['Screen Vision', attachScreen, setAttachScreen, 'Attach screen in Chat mode'],
              ] as [string, boolean, (v: boolean) => void, string][]
            ).map(([label, on, setter, tip]) => (
              <button
                key={label}
                type="button"
                onClick={() => setter(!on)}
                title={tip}
                className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[10.5px] font-medium transition"
                style={{
                  borderColor: on ? 'var(--border-strong)' : 'var(--border)',
                  background: on ? 'var(--accent-soft)' : 'transparent',
                  color: on ? 'var(--accent-bright)' : 'var(--text-faint)',
                }}
              >
                <span
                  className="h-1.5 w-1.5 rounded-full"
                  style={{ background: on ? 'var(--accent)' : 'var(--text-faint)' }}
                />
                {label}
              </button>
            ))}
          </div>
          <a
            href="/"
            className="font-mono-code text-[10px] text-[var(--text-faint)] underline-offset-2 hover:text-[var(--accent-bright)] hover:underline"
          >
            Classic UI
          </a>
        </div>

        {/* BODY: 3-COLUMN ADAPTIVE LAYOUT */}
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {/* LEFT: MISSIONS (HISTORY) SIDEBAR */}
          <AnimatePresence initial={false}>
            {sidebarOpen && (
              <motion.aside
                initial={{ width: 0, opacity: 0 }}
                animate={{ width: 256, opacity: 1 }}
                exit={{ width: 0, opacity: 0 }}
                transition={{ duration: 0.24, ease: [0.22, 1, 0.36, 1] }}
                className="flex shrink-0 flex-col overflow-hidden border-r border-[var(--border)] bg-black/[0.08]"
              >
                <div className="p-3 pb-2">
                  <div className="mb-2.5 flex items-center justify-between">
                    <span className="text-xs font-semibold tracking-wide text-[var(--text)]">
                      Missions
                    </span>
                    <button
                      type="button"
                      onClick={handleNewChat}
                      className="inline-flex cursor-pointer items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium transition"
                      style={{ background: 'var(--accent-soft)', color: 'var(--accent-bright)' }}
                    >
                      <Plus size={12} /> New
                    </button>
                  </div>
                  <div className="flex items-center gap-2 rounded-xl border border-[var(--border)] bg-[var(--surface-solid)] px-2.5 py-1.5">
                    <Search size={13} className="text-[var(--text-faint)]" />
                    <input
                      value={chatQuery}
                      onChange={(e) => setChatQuery(e.target.value)}
                      placeholder="Search missions…"
                      className="w-full bg-transparent text-xs text-[var(--text)] placeholder-[var(--text-faint)] outline-none"
                    />
                  </div>
                </div>

                <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto px-2.5 pb-3">
                  {chats.length === 0 ? (
                    <div className="px-3 py-8 text-center text-[11.5px] text-[var(--text-faint)]">
                      No saved missions yet.
                    </div>
                  ) : (
                    chats.map((c) => {
                      const active = c.id === appState?.chat_id;
                      return (
                        <div
                          key={c.id}
                          onClick={() => editingChatId !== c.id && void handleLoadChat(c.id)}
                          className="group cursor-pointer rounded-xl border p-2.5 transition"
                          style={{
                            borderColor: active ? 'var(--border-strong)' : 'var(--border)',
                            background: active ? 'var(--accent-soft)' : 'transparent',
                          }}
                        >
                          {editingChatId === c.id ? (
                            <div
                              className="flex items-center gap-1"
                              onClick={(e) => e.stopPropagation()}
                            >
                              <input
                                autoFocus
                                value={editingTitle}
                                onChange={(e) => setEditingTitle(e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') void handleRenameChat(c.id);
                                  if (e.key === 'Escape') setEditingChatId(null);
                                }}
                                className="min-w-0 flex-1 rounded border border-[var(--border-strong)] bg-[var(--surface-solid)] px-1.5 py-0.5 text-xs outline-none"
                              />
                              <button
                                type="button"
                                onClick={() => void handleRenameChat(c.id)}
                                className="cursor-pointer rounded p-1"
                                style={{ color: 'var(--ok)' }}
                              >
                                <Check size={12} />
                              </button>
                            </div>
                          ) : (
                            <>
                              <div className="flex items-start justify-between gap-1.5">
                                <div className="truncate text-[12px] font-medium text-[var(--text)]">
                                  {c.title}
                                </div>
                                <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition group-hover:opacity-100">
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setEditingChatId(c.id);
                                      setEditingTitle(c.title);
                                    }}
                                    className="cursor-pointer rounded p-0.5 text-[var(--text-faint)] hover:text-[var(--text)]"
                                  >
                                    <Pencil size={11} />
                                  </button>
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      void handleDeleteChat(c.id);
                                    }}
                                    className="cursor-pointer rounded p-0.5 text-[var(--text-faint)] hover:text-[var(--danger)]"
                                  >
                                    <Trash2 size={11} />
                                  </button>
                                </div>
                              </div>
                              <div className="font-mono-code mt-1 flex items-center justify-between text-[9.5px] text-[var(--text-faint)]">
                                <span>{c.fsm_state}</span>
                                <span>{c.step_count} steps</span>
                              </div>
                            </>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </motion.aside>
            )}
          </AnimatePresence>

          {/* CENTER: HERO OR LIVE MISSION WORKSPACE */}
          <main className="flex min-w-0 flex-1 flex-col">
            <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
              {steps.length === 0 ? (
                <div className="flex h-full flex-col items-center justify-center text-center">
                  <motion.div
                    initial={{ scale: 0.88, opacity: 0 }}
                    animate={{ scale: 1, opacity: 1 }}
                    transition={{ type: 'spring', stiffness: 180, damping: 20 }}
                  >
                    <VoiceOrb theme={theme} mode={orbMode} size={184} amplitude={micAmp} />
                  </motion.div>
                  <h1 className="mt-2 text-2xl font-semibold tracking-tight text-[var(--text)]">
                    IOIF-Desktop
                  </h1>
                  <p className="mt-1 max-w-md text-[13px] text-[var(--text-muted)]">
                    Hybrid Windows AI agent with episodic memory, native UI Automation,
                    verified safety gates, and multilingual voice control.
                  </p>

                  <div className="mt-6 grid w-full max-w-xl grid-cols-2 gap-2.5">
                    {QUICK_MISSIONS.map((q) => {
                      const Icon = q.icon;
                      return (
                        <button
                          key={q.title}
                          type="button"
                          onClick={() => void handleSend(q.prompt)}
                          className="glass-card group flex cursor-pointer items-start gap-3 rounded-2xl p-3.5 text-left transition hover:-translate-y-0.5"
                          style={{ borderColor: 'var(--border)' }}
                        >
                          <div
                            className="rounded-xl p-2 transition"
                            style={{ background: 'var(--accent-soft)', color: 'var(--accent-bright)' }}
                          >
                            <Icon size={16} />
                          </div>
                          <div className="min-w-0">
                            <div className="text-[12.5px] font-semibold text-[var(--text)]">
                              {q.title}
                            </div>
                            <div className="mt-0.5 truncate text-[11px] text-[var(--text-faint)]">
                              {q.hint}
                            </div>
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ) : (
                <div className="mx-auto flex max-w-3xl flex-col gap-3">
                  {lastHeard && (
                    <VoiceHeardChip heard={lastHeard} onFixWord={handleFixWord} />
                  )}
                  {steps.map((st, idx) => (
                    <StepCard
                      key={`${st.step}-${idx}-${st.status}`}
                      step={st}
                      onSpeak={handleSpeak}
                      speakingText={speakingText}
                    />
                  ))}
                  {appState?.pending_prompt && (
                    <PromptGateCard
                      prompt={appState.pending_prompt}
                      onApprove={(ok) => void api.approve(ok).then(refreshState)}
                      onClarify={(ans) => void api.clarify(ans).then(refreshState)}
                    />
                  )}
                  <div ref={feedEndRef} />
                </div>
              )}
            </div>

            {/* Bottom Floating Voice Composer */}
            <div className="mx-auto w-full max-w-3xl px-5 pb-4 pt-1">
              <VoiceComposer
                theme={theme}
                running={running}
                pendingPrompt={appState?.pending_prompt ?? null}
                autoListenForApproval={lastInputWasVoice}
                whisperReady={Boolean(appState?.voice.whisper_ready)}
                isSpeaking={Boolean(speakingText)}
                orbMode={orbMode}
                autoSpeak={autoSpeak}
                vocab={vocab}
                onToggleAutoSpeak={() => setAutoSpeak((v) => !v)}
                onStopSpeaking={stopSpeaking}
                onSend={(msg, fromVoice) => void handleSend(msg, Boolean(fromVoice))}
                onSteer={(msg) => void handleSteer(msg)}
                onApprove={(ok, fromVoice) => {
                  void api.approve(ok).then(refreshState);
                  showToast(
                    fromVoice
                      ? ok
                        ? 'Voice Approved ✓'
                        : 'Voice Rejected ✕'
                      : ok
                        ? 'Approved ✓'
                        : 'Rejected ✕'
                  );
                }}
                onClarify={(ans) => void api.clarify(ans).then(refreshState)}
                onHeard={setLastHeard}
                onNotice={showToast}
                onAmplitude={setMicAmp}
                onListeningChange={setMicListening}
              />
            </div>
          </main>

          {/* RIGHT: LIVE INSPECTOR PANEL */}
          <aside className="hidden w-[364px] shrink-0 flex-col border-l border-[var(--border)] bg-black/[0.06] md:flex">
            {/* Inspector Tabs */}
            <div className="flex shrink-0 items-center gap-1 border-b border-[var(--border)] p-2">
              {(
                [
                  ['overview', 'Overview', Activity],
                  ['dag', 'DAG', Workflow],
                  ['screen', 'Screen', Eye],
                  ['files', 'Files', FolderOpen],
                ] as [InspectorTab, string, typeof Activity][]
              ).map(([id, label, Icon]) => {
                const active = inspectorTab === id;
                return (
                  <button
                    key={id}
                    type="button"
                    onClick={() => {
                      setInspectorTab(id);
                      if (id === 'files') void refreshFiles();
                      if (id === 'screen') setScreenNonce(Date.now());
                    }}
                    className="inline-flex flex-1 cursor-pointer items-center justify-center gap-1.5 rounded-xl py-1.5 text-[11px] font-medium transition"
                    style={{
                      background: active ? 'var(--accent-soft)' : 'transparent',
                      color: active ? 'var(--accent-bright)' : 'var(--text-muted)',
                    }}
                  >
                    <Icon size={12.5} />
                    {label}
                  </button>
                );
              })}
            </div>

            <div className="min-h-0 flex-1 overflow-y-auto p-3">
              {inspectorTab === 'overview' && (
                <div className="flex flex-col gap-3">
                  {/* Live Screen Mini Card */}
                  <button
                    type="button"
                    onClick={() => setInspectorTab('screen')}
                    className="glass-card group cursor-pointer overflow-hidden rounded-2xl p-2.5 text-left transition hover:border-[var(--border-strong)]"
                  >
                    <div className="mb-2 flex items-center justify-between">
                      <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-[var(--text)]">
                        <Monitor size={12.5} style={{ color: 'var(--accent-bright)' }} />
                        Live Vision
                      </span>
                      <span className="font-mono-code text-[9.5px] text-[var(--text-faint)]">
                        Click to expand
                      </span>
                    </div>
                    <div className="overflow-hidden rounded-xl border border-[var(--border)] bg-black/40">
                      {screenMissing ? (
                        <div className="flex h-36 flex-col items-center justify-center gap-1.5 text-center text-[11px] text-[var(--text-faint)]">
                          <Camera size={20} className="opacity-50" />
                          <span>No screenshot yet — click Capture</span>
                        </div>
                      ) : (
                        <img
                          src={`/api/sandbox/raw?path=screen_latest.png&t=${screenNonce}`}
                          alt="Live screen preview"
                          className="h-36 w-full object-cover object-top transition duration-300 group-hover:scale-[1.02]"
                          onError={() => setScreenMissing(true)}
                          onLoad={() => setScreenMissing(false)}
                        />
                      )}
                    </div>
                  </button>

                  {/* Circular Mission Progress Ring */}
                  <div className="glass-card flex flex-col items-center rounded-2xl p-4">
                    <div className="mb-2 flex w-full items-center justify-between">
                      <span className="text-[11px] font-semibold text-[var(--text)]">
                        Mission Progress
                      </span>
                      <span className="font-mono-code text-[10px] text-[var(--text-faint)]">
                        {Math.round(appState?.wall_time_ms || 0)}ms
                      </span>
                    </div>
                    <ProgressRing
                      percent={progressPct}
                      label={fsm === 'VERIFIED' ? 'Verified' : fsm === 'IDLE' ? 'Ready' : fsm}
                    />
                    {/* 5-Stage IOIF Pipeline Strip */}
                    <div className="mt-3.5 flex w-full items-center justify-between gap-1">
                      {PIPELINE_STAGES.map((stage, i) => {
                        const hot = i <= activeStageIdx;
                        return (
                          <div
                            key={stage}
                            className="font-mono-code flex-1 rounded-lg border py-1 text-center text-[9px] font-semibold transition"
                            style={{
                              borderColor: hot ? 'var(--accent)' : 'var(--border)',
                              background: hot ? 'var(--accent-soft)' : 'transparent',
                              color: hot ? 'var(--accent-bright)' : 'var(--text-faint)',
                            }}
                          >
                            {stage}
                          </div>
                        );
                      })}
                    </div>
                  </div>

                  {/* Active Episodic Memory Chips */}
                  <div className="glass-card rounded-2xl p-3">
                    <div className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold text-[var(--text)]">
                      <Sparkles size={12.5} style={{ color: 'var(--accent-bright)' }} />
                      Active Memory
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {[
                        ['App', mem?.active_app],
                        ['Site', mem?.active_site],
                        ['Browser', mem?.active_browser],
                        ['Query', mem?.last_search_query],
                      ].map(([k, v]) => (
                        <span
                          key={k}
                          className="font-mono-code rounded-full border border-[var(--border)] bg-[var(--surface-solid)] px-2.5 py-1 text-[10px]"
                          style={{ color: v ? 'var(--text)' : 'var(--text-faint)' }}
                        >
                          {k}: {v || '—'}
                        </span>
                      ))}
                    </div>
                    <div className="mt-2.5 grid grid-cols-2 gap-2">
                      <div className="rounded-xl border border-[var(--border)] bg-[var(--surface-solid)] px-2.5 py-1.5">
                        <div className="font-mono-code text-[9px] text-[var(--text-faint)]">TOKENS</div>
                        <div className="font-mono-code text-xs font-semibold">
                          {(appState?.tokens || 0).toLocaleString()}
                        </div>
                      </div>
                      <div className="rounded-xl border border-[var(--border)] bg-[var(--surface-solid)] px-2.5 py-1.5">
                        <div className="font-mono-code text-[9px] text-[var(--text-faint)]">REPLAY STEPS</div>
                        <div className="font-mono-code text-xs font-semibold">
                          {mem?.replay_step_count || 0}
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {inspectorTab === 'dag' && (
                <DagInspector fsmState={fsm} steps={steps} profiler={profiler} />
              )}

              {inspectorTab === 'screen' && (
                <div className="flex flex-col gap-2.5">
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => void handleCapture()}
                      className="inline-flex flex-1 cursor-pointer items-center justify-center gap-1.5 rounded-xl py-2 text-xs font-semibold text-black"
                      style={{ background: 'var(--accent)' }}
                    >
                      <Camera size={13} /> Capture Screen
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setScreenMissing(false);
                        setScreenNonce(Date.now());
                      }}
                      className="cursor-pointer rounded-xl border border-[var(--border)] px-3 py-2 text-xs text-[var(--text-muted)] hover:border-[var(--accent)]"
                    >
                      <RefreshCw size={13} />
                    </button>
                  </div>
                  <div className="overflow-hidden rounded-2xl border border-[var(--border)] bg-black/50">
                    {screenMissing ? (
                      <div className="flex flex-col items-center justify-center gap-2 py-12 text-center text-xs text-[var(--text-faint)]">
                        <Camera size={22} className="opacity-50" />
                        <span>No screenshot yet — click Capture Screen</span>
                      </div>
                    ) : (
                      <img
                        src={`/api/sandbox/raw?path=screen_latest.png&t=${screenNonce}`}
                        alt="Full live screenshot"
                        className="w-full object-contain"
                        onError={() => setScreenMissing(true)}
                        onLoad={() => setScreenMissing(false)}
                      />
                    )}
                  </div>
                </div>
              )}

              {inspectorTab === 'files' && (
                <div className="flex flex-col gap-2">
                  <div className="flex items-center justify-between">
                    <span className="font-mono-code text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                      Sandbox Files ({files.length})
                    </span>
                    <button
                      type="button"
                      onClick={() => void refreshFiles()}
                      className="cursor-pointer rounded-lg p-1 text-[var(--text-muted)] hover:text-[var(--accent-bright)]"
                    >
                      <RefreshCw size={12} />
                    </button>
                  </div>
                  <div className="space-y-1">
                    {files.map((f) => (
                      <button
                        key={f.path}
                        type="button"
                        onClick={async () => {
                          try {
                            const data = await api.readFile(f.path);
                            setPreviewFile(data);
                          } catch (err) {
                            showToast(err instanceof Error ? err.message : String(err));
                          }
                        }}
                        className="flex w-full cursor-pointer items-center justify-between rounded-xl border border-[var(--border)] bg-[var(--surface-solid)] px-2.5 py-2 text-left text-[11.5px] transition hover:border-[var(--accent)]"
                      >
                        <span className="inline-flex min-w-0 items-center gap-2">
                          <FileText size={13} style={{ color: 'var(--accent-bright)' }} />
                          <span className="truncate">{f.path}</span>
                        </span>
                        <span className="font-mono-code ml-2 shrink-0 text-[10px] text-[var(--text-faint)]">
                          {f.bytes}B
                        </span>
                      </button>
                    ))}
                  </div>
                  {previewFile && (
                    <div className="glass-card mt-2 rounded-xl p-2.5">
                      <div className="font-mono-code mb-1 truncate text-[10px] font-semibold text-[var(--accent-bright)]">
                        {previewFile.path}
                      </div>
                      <pre className="font-mono-code max-h-56 overflow-auto whitespace-pre-wrap text-[10.5px] text-[var(--text-muted)]">
                        {previewFile.content}
                      </pre>
                    </div>
                  )}
                </div>
              )}
            </div>
          </aside>
        </div>
      </div>

      {/* Key Modal */}
      <KeyModal
        open={keyModalOpen}
        provider={provider}
        savedStatus={
          appState?.providers ?? { gemini: false, groq: false, openrouter: false, ollama: true }
        }
        onClose={() => setKeyModalOpen(false)}
        onSave={async (p, k) => {
          await api.saveKey(p, k);
          await refreshState();
        }}
      />

      {/* Toast */}
      <AnimatePresence>
        {toast && (
          <motion.div
            initial={{ opacity: 0, y: 18 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 10 }}
            className="glass-panel font-mono-code fixed bottom-6 right-6 z-50 rounded-xl px-4 py-2 text-xs text-[var(--text)]"
            style={{ borderColor: 'var(--accent)' }}
          >
            {toast}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
