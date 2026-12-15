import { api } from './client';

export type GeminiModelInfo = { id: string; label: string; version: number };
export type OpenRouterModelInfo = { id: string; label: string; context_length: number };
export type DeepSeekModelInfo = { id: string; label: string };
export type OmniRouteModelInfo = { id: string; label: string };
export type PromptDefault = { system_role: string; format_spec: string };

type LiteLLMSettings = { base_url: string; model: string; has_key: boolean };
type LiteLLMConnection = { base_url: string; api_key?: string };

export const llmApi = {
  getLiteLLM: () => api.get<LiteLLMSettings>('/settings/litellm'),
  listLiteLLMModels: (body: LiteLLMConnection) => api.post<string[]>('/settings/litellm/models', body),
  saveLiteLLM: (body: LiteLLMConnection & { model: string }) => api.put<LiteLLMSettings>('/settings/litellm', body),
  test: () => api.post<{ ok: boolean; provider: string; model: string; error?: string | null }>('/llm/test'),
  regenerateAll: () => api.post<{ started: boolean }>('/llm/regenerate-all'),
  listGeminiModels: () => api.get<GeminiModelInfo[]>('/llm/gemini/models'),
  listOpenRouterModels: () => api.get<OpenRouterModelInfo[]>('/llm/openrouter/models'),
  listDeepSeekModels: () => api.get<DeepSeekModelInfo[]>('/llm/deepseek/models'),
  listOmniRouteModels: () => api.get<OmniRouteModelInfo[]>('/llm/omniroute/models'),
  getPromptDefault: () => api.get<PromptDefault>('/llm/prompt-default'),
};
