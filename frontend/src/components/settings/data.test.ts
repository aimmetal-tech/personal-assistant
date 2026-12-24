import { it, expect } from "vitest";
import { changed, presets, selectProvider } from "./data";
import type { Config } from "@/lib/api";

it("does not confuse a blank key with a replacement", () => {
  const p = presets[0];
  expect(changed({ ...p, key: "" }, p)).toBe(false);
  expect(changed({ ...p, key: "new" }, p)).toBe(true);
  expect(changed({ ...p, models: ["other"] }, p)).toBe(true);
  expect(changed({ ...p, rerankPath: "/rerank" }, p)).toBe(true);
});

it("selects DeepSeek only for chat and Bailian defaults for intent and rerank", () => {
  const c = {
    settings: { LLM: {}, EMBEDDING: {}, INTENT: {}, RERANK: {} },
    catalog: {
      providers: [
        { ...presets[0], id: "ds" },
        { ...presets[1], id: "bl" },
      ],
      bindings: {},
    },
  } as unknown as Config;
  expect(selectProvider(c, "LLM", "ds").model).toBe("deepseek-flash");
  expect(selectProvider(c, "EMBEDDING", "ds").model).toBe("");
  expect(selectProvider(c, "INTENT", "bl").model).toBe(
    "tongyi-intent-detect-v3",
  );
  expect(selectProvider(c, "RERANK", "bl")).toEqual({
    provider: "bl",
    model: "gte-rerank",
    protocol: "dashscope",
  });
});
