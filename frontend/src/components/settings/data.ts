import type { Config, Group, Provider } from "@/lib/api";
export const presets: Provider[] = [
  {
    name: "DeepSeek",
    url: "https://api.deepseek.com",
    chatPath: "/anthropic",
    apiPath: "/v1",
    modelsPath: "/models",
    models: ["deepseek-flash"],
  },
  {
    name: "百炼",
    url: "https://dashscope.aliyuncs.com",
    chatPath: "/apps/anthropic",
    apiPath: "/compatible-mode/v1",
    modelsPath: "/compatible-mode/v1/models",
    models: [],
  },
  {
    name: "",
    url: "",
    chatPath: "",
    apiPath: "/v1",
    modelsPath: "/v1/models",
    models: [],
  },
];
export const labels = {
  LLM: "大模型",
  EMBEDDING: "嵌入模型",
  INTENT: "意图识别",
};
export type Binding = { provider: string; model: string; models?: string[] };
export function binding(c: Config, g: Group): Binding {
  return {
    provider: c.settings[g].local ? "ollama" : c.catalog.bindings[g] || "",
    model: c.settings[g].model,
  };
}
export function selectProvider(c: Config, g: Group, id: string) {
  const p = c.catalog.providers.find((p) => p.id === id);
  if (id === binding(c, g).provider) return binding(c, g);
  return {
    provider: id,
    model:
      id === "ollama"
        ? "qwen3-embedding:0.6b"
        : g === "LLM" && p?.url === presets[0].url
          ? "deepseek-flash"
          : g === "INTENT" && p?.url === presets[1].url
            ? "tongyi-intent-detect-v3"
            : "",
  };
}
export function changed(p: Provider, previous?: Provider) {
  return (
    !previous ||
    !!p.key ||
    (
      ["name", "url", "chatPath", "apiPath", "modelsPath", "models"] as const
    ).some((k) => JSON.stringify(previous[k]) !== JSON.stringify(p[k]))
  );
}
