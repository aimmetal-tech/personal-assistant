import type { Config, Group, Provider } from "@/lib/api";

export const QIANWEN_EMBEDDING_URL =
  "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/embeddings";
export const QIANWEN_EMBEDDING_MODEL = "qwen3.7-text-embedding-flash";
export const QIANWEN_EMBEDDING_DIM = 1024;

export const rerankProtocols = [
  ["auto", "自动识别"],
  ["dashscope", "百炼 gte-rerank"],
  ["bge", "BGE / OpenAI 兼容"],
  ["cohere", "Cohere"],
  ["jina", "Jina"],
] as const;

export const presets: Provider[] = [
  {
    name: "DeepSeek",
    url: "https://api.deepseek.com",
    chatPath: "/anthropic",
    apiPath: "/v1",
    modelsPath: "/models",
    rerankPath: "/v1/rerank",
    models: ["deepseek-flash"],
  },
  {
    name: "百炼",
    url: "https://dashscope.aliyuncs.com",
    chatPath: "/apps/anthropic",
    apiPath: "/compatible-mode/v1",
    modelsPath: "/compatible-mode/v1/models",
    rerankPath: "/api/v1/services/rerank/text-rerank/text-rerank",
    models: [],
  },
  {
    name: "",
    url: "",
    chatPath: "",
    apiPath: "/v1",
    modelsPath: "/v1/models",
    rerankPath: "/v1/rerank",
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
  return {
    provider: id,
    model:
      g === "LLM" && p?.url === presets[0].url
        ? "deepseek-flash"
        : g === "INTENT" && p?.url === presets[1].url
          ? "tongyi-intent-detect-v3"
          : g === "RERANK" && p?.url === presets[1].url
            ? "gte-rerank"
            : "",
    ...(g === "RERANK"
      ? { protocol: p?.url === presets[1].url ? "dashscope" : "auto" }
      : {}),
  };
}
export function changed(p: Provider, previous?: Provider) {
  return (
    !previous ||
    !!p.key ||
    (
      [
        "name",
        "url",
        "chatPath",
        "apiPath",
        "modelsPath",
        "rerankPath",
        "models",
      ] as const
    ).some((k) => JSON.stringify(previous[k]) !== JSON.stringify(p[k]))
  );
}
