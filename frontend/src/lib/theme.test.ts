import { expect, it } from "vitest";
import { themeValue } from "./theme";
it("keeps explicit choices and follows the system by default", () => {
  expect([null, "dark", "light", "unknown"].map(themeValue)).toEqual([
    "system",
    "dark",
    "light",
    "system",
  ]);
});
