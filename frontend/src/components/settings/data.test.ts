import { it, expect } from "vitest";
import { changed, presets, selectProvider } from "./data";
import type { Config } from "@/lib/api";
it("does not confuse a blank key with a replacement", () => {
  const p = presets[0];
  expect(changed({ ...p, key: "" }, p)).toBe(false);
  expect(changed({ ...p, key: "new" }, p)).toBe(true);
  expect(changed({ ...p, models: ["other"] }, p)).toBe(true);
});
it("selects DeepSeek only for chat", () => {
  const c = {
    settings: { LLM: {}, EMBEDDING: {} },
    catalog: { providers: [{ ...presets[0], id: "ds" }], bindings: {} },
  } as Config;
  expect(selectProvider(c, "LLM", "ds").model).toBe("deepseek-flash");
  expect(selectProvider(c, "EMBEDDING", "ds").model).toBe("");
});
