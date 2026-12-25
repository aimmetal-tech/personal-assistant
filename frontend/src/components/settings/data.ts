import type { Config, Group, LlmProtocol, Provider } from "@/lib/api";

export const QIANWEN_EMBEDDING_URL =
  "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/embeddings";
export const QIANWEN_EMBEDDING_MODEL = "qwen3.7-text-embedding-flash";
export const QIANWEN_EMBEDDING_DIM = 1024;

export const llmProtocols: ReadonlyArray<[LlmProtocol, string, string]> = [
  [
    "openai-completions",
    "OpenAI Chat Completions",
    "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode",
  ],
  ["openai-responses", "OpenAI Responses", "https://api.openai.com"],
  ["anthropic", "Anthropic Messages", "https://api.anthropic.com"],
];

export const llmProtocolLabels: Record<LlmProtocol, string> = {
  "openai-completions": "OpenAI Chat Completions",
  "openai-responses": "OpenAI Responses",
  anthropic: "Anthropic Messages",
};

export const rerankProtocols = [
  ["auto", "自动识别"],
  ["dashscope", "百炼 gte-rerank"],
  ["bge", "BGE / OpenAI 兼容"],
  ["cohere", "Cohere"],
  ["jina", "Jina"],
] as const;

export const presets: Provider[] = [
  {
    name: "千问",
    protocol: "openai-completions",
    url: "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode",
    models: [],
  },
  {
    name: "百炼",
    protocol: "openai-completions",
    url: "https://dashscope.aliyuncs.com/compatible-mode",
    models: [],
  },
  {
    name: "DeepSeek",
    protocol: "anthropic",
    url: "https://api.deepseek.com/anthropic",
    models: ["deepseek-flash"],
  },
  {
    name: "OpenAI",
    protocol: "openai-responses",
    url: "https://api.openai.com",
    models: [],
  },
  {
    name: "Anthropic",
    protocol: "anthropic",
    url: "https://api.anthropic.com",
    models: [],
  },
  {
    name: "",
    protocol: "openai-completions",
    url: "",
    models: [],
  },
];

export const labels = {
  LLM: "大模型",
  EMBEDDING: "嵌入模型",
  INTENT: "意图识别",
  RERANK: "重排模型",
};

export type Binding = {
  provider: string;
  model: string;
  models?: string[];
  protocol?: string;
};

const VERSION_SUFFIX = /\/v\d+(?:(?:alpha|beta)\d*)?(?:\/openai)?$/i;
const OPENAI_LEAVES = [
  "/chat/completions",
  "/responses",
  "/embeddings",
  "/models",
];
const ANTHROPIC_LEAVES = ["/messages", "/models"];

function stripSuffixes(base: string, suffixes: string[]): string {
  const value = base.replace(/\/+$/, "");
  const lower = value.toLowerCase();
  for (const suffix of suffixes) {
    if (lower.endsWith(suffix)) {
      return value.slice(0, -suffix.length).replace(/\/+$/, "");
    }
  }
  return value;
}

export function previewEndpoints(
  rawUrl: string,
  protocol: LlmProtocol,
): { chat: string; models: string } | null {
  const trimmed = rawUrl.trim();
  if (!trimmed) return null;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (
    !["http:", "https:"].includes(parsed.protocol) ||
    !parsed.hostname ||
    parsed.username ||
    parsed.password ||
    parsed.search ||
    parsed.hash
  ) {
    return null;
  }
  const clean = parsed.toString().replace(/\/+$/, "");
  const isDeepSeek =
    parsed.hostname.toLowerCase() === "api.deepseek.com" && !parsed.port;

  if (protocol === "anthropic") {
    let base = stripSuffixes(clean, ANTHROPIC_LEAVES);
    const p1 = new URL(base);
    if (p1.pathname.replace(/\/+$/, "").toLowerCase().endsWith("/v1")) {
      base = base.slice(0, -3).replace(/\/+$/, "");
    }
    const p2 = new URL(base);
    const path = p2.pathname.replace(/\/+$/, "");
    if (isDeepSeek && !path) {
      base = `${p2.protocol}//api.deepseek.com/anthropic`;
    }
    return {
      chat: `${base}/v1/messages`,
      models: isDeepSeek
        ? `${p2.protocol}//api.deepseek.com/models`
        : `${base}/v1/models`,
    };
  }

  let base = stripSuffixes(clean, OPENAI_LEAVES);
  const p = new URL(base);
  const path = p.pathname.replace(/\/+$/, "");
  if (isDeepSeek) {
    if (path === "" || path.toLowerCase() === "/anthropic") {
      base = `${p.protocol}//api.deepseek.com`;
    }
  } else if (!VERSION_SUFFIX.test(path)) {
    base = `${base}/v1`;
  }
  return {
    chat:
      protocol === "openai-responses"
        ? `${base}/responses`
        : `${base}/chat/completions`,
    models: isDeepSeek
      ? `${p.protocol}//api.deepseek.com/models`
      : `${base}/models`,
  };
}

export function binding(c: Config, g: Group): Binding {
  return {
    provider: c.catalog.bindings[g] || "",
    model: c.settings[g]?.model || "",
    ...(g === "RERANK" ? { protocol: c.settings[g]?.protocol || "auto" } : {}),
  };
}

export function selectProvider(c: Config, g: Group, id: string): Binding {
  const p = c.catalog.providers.find((p) => p.id === id);
  if (id === binding(c, g).provider) return binding(c, g);
  let host = "";
  try {
    host = p?.url ? new URL(p.url).hostname.toLowerCase() : "";
  } catch {
    host = "";
  }
  const isDeepSeek = host === "api.deepseek.com";
  const isBailian = host === "dashscope.aliyuncs.com";
  return {
    provider: id,
    model:
      g === "LLM" && isDeepSeek
        ? "deepseek-flash"
        : g === "INTENT" && isBailian
          ? "tongyi-intent-detect-v3"
          : g === "RERANK" && isBailian
            ? "gte-rerank"
            : "",
    ...(g === "RERANK" ? { protocol: isBailian ? "dashscope" : "auto" } : {}),
  };
}

export function changed(p: Provider, previous?: Provider) {
  return (
    !previous ||
    !!p.key ||
    (["name", "protocol", "url", "models"] as const).some(
      (k) => JSON.stringify(previous[k]) !== JSON.stringify(p[k]),
    )
  );
}
