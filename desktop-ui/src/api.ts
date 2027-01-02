import type { AppStateResponse, ChatSummary, ProviderId, SandboxFile, VoiceVocab } from './types';

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const data = (await res.json()) as { error?: string };
      if (data.error) msg = data.error;
    } catch {
      /* ignore parse failure */
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export const api = {
  getState: () => req<AppStateResponse>('/api/state'),
  listChats: (query = '') =>
    req<{ active_id: string; directory: string; chats: ChatSummary[] }>(
      `/api/chats?q=${encodeURIComponent(query)}`
    ),
  loadChat: (id: string) =>
    req<{ ok: boolean }>('/api/chats/load', { method: 'POST', body: JSON.stringify({ id }) }),
  renameChat: (id: string, title: string) =>
    req<{ ok: boolean }>('/api/chats/rename', {
      method: 'POST',
      body: JSON.stringify({ id, title }),
    }),
  deleteChat: (id: string) =>
    req<{ ok: boolean }>('/api/chats/delete', { method: 'POST', body: JSON.stringify({ id }) }),
  clearChat: () => req<{ ok: boolean }>('/api/clear', { method: 'POST', body: '{}' }),
  runTask: (payload: {
    provider: ProviderId;
    model_id: string;
    mode: string;
    instruction: string;
    attach_screen: boolean;
    auto_approve_safe: boolean;
    full_pc_access: boolean;
    allow_shell: boolean;
    allow_live_input: boolean;
  }) => req<{ ok: boolean }>('/api/run', { method: 'POST', body: JSON.stringify(payload) }),
  steer: (note: string) =>
    req<{ ok: boolean }>('/api/steer', { method: 'POST', body: JSON.stringify({ note }) }),
  kill: () => req<{ ok: boolean }>('/api/kill', { method: 'POST', body: '{}' }),
  clarify: (answer: string) =>
    req<{ ok: boolean }>('/api/clarify', { method: 'POST', body: JSON.stringify({ answer }) }),
  approve: (approved: boolean) =>
    req<{ ok: boolean }>('/api/approve', { method: 'POST', body: JSON.stringify({ approved }) }),
  capture: () =>
    req<{ path: string; width: number; height: number }>('/api/capture', {
      method: 'POST',
      body: '{}',
    }),
  testBrain: (provider: ProviderId, model_id: string) =>
    req<{ ok: boolean; model_id: string; reply: string; latency_ms: number }>('/api/test-brain', {
      method: 'POST',
      body: JSON.stringify({ provider, model_id }),
    }),
  saveKey: (provider: ProviderId, api_key: string) =>
    req<{ ok: boolean; env_var: string; providers: Record<ProviderId, boolean> }>('/api/save-key', {
      method: 'POST',
      body: JSON.stringify({ provider, api_key }),
    }),
  listFiles: () => req<{ root: string; files: SandboxFile[] }>('/api/sandbox/files'),
  readFile: (path: string) =>
    req<{ path: string; content: string }>(`/api/sandbox/file?path=${encodeURIComponent(path)}`),
  getVoiceVocab: () => req<VoiceVocab>('/api/voice/vocab'),
  updateVoiceVocab: (payload: { term?: string; wrong?: string; right?: string }) =>
    req<VoiceVocab>('/api/voice/vocab', { method: 'POST', body: JSON.stringify(payload) }),
  speak: async (text: string): Promise<Blob> => {
    const res = await fetch('/api/voice/speak', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    if (!res.ok) throw new Error(`TTS HTTP ${res.status}`);
    return await res.blob();
  },
  transcribe: (audio_b64: string, mime_type: string, language?: string) =>
    req<{ ok: boolean; text: string; filtered: boolean; reason: string }>(
      '/api/voice/transcribe',
      {
        method: 'POST',
        body: JSON.stringify({ audio_b64, mime_type, language, noise_mode: 'balanced' }),
      }
    ),
};
