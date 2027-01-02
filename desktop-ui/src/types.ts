export type ThemeId = 'solar-amber' | 'emerald-obsidian' | 'pearl-sage' | 'titanium-crimson';

export type ProviderId = 'gemini' | 'groq' | 'openrouter' | 'ollama';

export type RunModeId = 'auto' | 'chat' | 'ioif' | 'standard';

export type InspectorTab = 'overview' | 'dag' | 'screen' | 'files';

export interface ThemeMeta {
  id: ThemeId;
  name: string;
  swatch: string;
  isLight?: boolean;
  orbPrimary: [number, number, number];
  orbSecondary: [number, number, number];
  orbAccent: [number, number, number];
  orbCore: [number, number, number];
}

export const THEMES: ThemeMeta[] = [
  {
    id: 'solar-amber',
    name: 'Solar Amber',
    swatch: '#f59e0b',
    orbPrimary: [245, 158, 11],
    orbSecondary: [251, 191, 36],
    orbAccent: [217, 119, 6],
    orbCore: [255, 244, 214],
  },
  {
    id: 'emerald-obsidian',
    name: 'Emerald Obsidian',
    swatch: '#10b981',
    orbPrimary: [16, 185, 129],
    orbSecondary: [52, 211, 153],
    orbAccent: [5, 150, 105],
    orbCore: [220, 252, 238],
  },
  {
    id: 'pearl-sage',
    name: 'Pearl Daylight',
    swatch: '#2f7d6d',
    isLight: true,
    orbPrimary: [47, 125, 109],
    orbSecondary: [94, 179, 158],
    orbAccent: [224, 109, 83],
    orbCore: [248, 252, 250],
  },
  {
    id: 'titanium-crimson',
    name: 'Titanium Crimson',
    swatch: '#ef4444',
    orbPrimary: [239, 68, 68],
    orbSecondary: [250, 250, 250],
    orbAccent: [161, 161, 170],
    orbCore: [255, 235, 235],
  },
];

export const DEFAULT_MODELS: Record<ProviderId, string> = {
  gemini: 'gemini-3.5-flash-lite',
  groq: 'openai/gpt-oss-120b',
  openrouter: 'nvidia/nemotron-3.5-super-vl:free',
  ollama: 'qwen2.5:1.5b',
};

export interface StepItem {
  step: number;
  status: string;
  thought: string;
  backend?: string | null;
  action?: string | null;
  params?: Record<string, unknown>;
  risk_tier?: string;
  ok?: boolean | null;
  output?: Record<string, unknown>;
  error?: string | null;
  latency_ms?: number;
  screenshot_rel_path?: string | null;
}

export interface PendingPrompt {
  kind: 'clarify' | 'approve';
  data: {
    question?: string;
    options?: string[];
    action?: string;
    thought?: string;
    params?: Record<string, unknown>;
    risk_tier?: string;
  };
}

export interface MemorySummary {
  active_app: string;
  active_site: string;
  active_browser: string;
  last_search_query: string;
  last_search_site: string;
  replay_step_count: number;
  episode_count: number;
}

export interface ProfilerSummary {
  total_steps: number;
  ok_rate: number;
  fast_path_rate: number;
  anchor_cache_hit_rate: number;
  p50_ms: number;
  p95_ms: number;
  total_tokens: number;
}

export interface AppStateResponse {
  running: boolean;
  fsm_state: string;
  pending_prompt: PendingPrompt | null;
  steps: StepItem[];
  tokens: number;
  wall_time_ms: number;
  chat_id: string;
  chat_title: string;
  chat_count: number;
  memory: MemorySummary;
  providers: Record<ProviderId, boolean>;
  security: {
    active_capabilities: string[];
    broker: { total: number; allowed: number; denied: number; revoked_tokens: number };
    profiler: ProfilerSummary;
  };
  voice: {
    whisper_ready: boolean;
    tts_ready: boolean;
    default_tts_voice: string;
    elevenlabs_clone_ready: boolean;
  };
}

export interface ChatSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  provider: string;
  model_id: string;
  fsm_state: string;
  tokens: number;
  message_count: number;
  step_count: number;
}

export interface SandboxFile {
  path: string;
  bytes: number;
}

export interface VoiceVocab {
  terms: string[];
  replacements: Record<string, string>;
}
