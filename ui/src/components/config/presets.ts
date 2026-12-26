export const MODEL_PRESETS = [
  "openai/gpt-oss-120b",
  "anthropic/claude-sonnet-4",
  "openai/gpt-4o-mini",
  "openai/gpt-4.1",
  "openai/gpt-4.1-mini",
  "google/gemini-2.5-pro",
  "google/gemini-2.5-flash",
  "deepseek/deepseek-r1",
  "deepseek/deepseek-v4.1-flash-1017",
  "minimax/minimax-m3.1-flash",
  "gemma4:e4b",
  "llama3.2:3b",
  "qwen3.8:latest",
];

export const DAEMON_MODEL_PRESETS = [
  "openai/gpt-oss-20b",
  "openai/gpt-4.1-mini",
  "google/gemini-2.5-flash",
  "llama3.2:3b",
  "qwen3.8:latest",
];

export const AUTOCONTINUE_MODEL_PRESETS = [
  "openai/gpt-oss-120b",
  "openai/gpt-oss-20b",
  "openai/gpt-4.1-mini",
  "google/gemini-2.5-flash",
  "llama3.2:3b",
];

export const BASE_URL_PRESETS = [
  { label: "OpenRouter", url: "https://openrouter.ai/api/v1", provider: "openrouter" },
  { label: "Ollama", url: "http://localhost:11434/v1", provider: "ollama" },
  { label: "Ollama (Docker)", url: "http://ollama:11434/v1", provider: "ollama" },
] as const;

