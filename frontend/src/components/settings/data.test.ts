import { it, expect } from "vitest";
import {
  changed,
  labels,
  presets,
  previewEndpoints,
  selectProvider,
} from "./data";
import type { Config } from "@/api/client";

it("does not confuse a blank key with a replacement", () => {
  const p = presets[2];
  expect(changed({ ...p, key: "" }, p)).toBe(false);
  expect(changed({ ...p, key: "new" }, p)).toBe(true);
  expect(changed({ ...p, models: ["other"] }, p)).toBe(true);
  expect(changed({ ...p, protocol: "openai-responses" }, p)).toBe(true);
});

it("resolves standard OpenAI, Anthropic, Qianwen, and DeepSeek endpoints", () => {
  expect(
    previewEndpoints(
      "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode",
      "openai-completions",
    ),
  ).toEqual({
    chat: "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions",
    models:
      "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/models",
  });
  expect(
    previewEndpoints(
      "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1",
      "openai-responses",
    ),
  ).toEqual({
    chat: "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/responses",
    models:
      "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/models",
  });
  expect(previewEndpoints("https://api.anthropic.com/v1", "anthropic")).toEqual(
    {
      chat: "https://api.anthropic.com/v1/messages",
      models: "https://api.anthropic.com/v1/models",
    },
  );
  expect(
    previewEndpoints("https://api.deepseek.com", "openai-completions"),
  ).toEqual({
    chat: "https://api.deepseek.com/chat/completions",
    models: "https://api.deepseek.com/models",
  });
  expect(
    previewEndpoints("https://api.deepseek.com", "openai-responses"),
  ).toEqual({
    chat: "https://api.deepseek.com/responses",
    models: "https://api.deepseek.com/models",
  });
  expect(previewEndpoints("https://api.deepseek.com", "anthropic")).toEqual({
    chat: "https://api.deepseek.com/anthropic/v1/messages",
    models: "https://api.deepseek.com/models",
  });
  expect(
    previewEndpoints(
      "https://open.bigmodel.cn/api/paas/v4",
      "openai-completions",
    ),
  ).toEqual({
    chat: "https://open.bigmodel.cn/api/paas/v4/chat/completions",
    models: "https://open.bigmodel.cn/api/paas/v4/models",
  });
});

it("only exposes the three user configurable model groups", () => {
  expect(Object.keys(labels)).toEqual(["LLM", "EMBEDDING", "RERANK"]);
});
it("selects DeepSeek only for chat and Bailian defaults for rerank", () => {
  const c = {
    settings: { LLM: {}, EMBEDDING: {}, RERANK: {} },
    catalog: {
      providers: [
        { ...presets[2], id: "ds" },
        { ...presets[1], id: "bl" },
      ],
      bindings: {},
    },
  } as unknown as Config;
  expect(selectProvider(c, "LLM", "ds").model).toBe("deepseek-flash");
  expect(selectProvider(c, "EMBEDDING", "ds").model).toBe("");
  expect(selectProvider(c, "RERANK", "bl")).toEqual({
    provider: "bl",
    model: "gte-rerank",
    protocol: "dashscope",
  });
});
