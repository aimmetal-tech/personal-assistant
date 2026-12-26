import { afterEach, expect, it, vi } from "vitest";
import { load } from "./client";

afterEach(() => {
  vi.unstubAllGlobals();
});

it("requires an explicit null identity for the local profile", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json(null));
  fetch.mockResolvedValueOnce(Response.json({ instance: "" }));
  fetch.mockResolvedValueOnce(Response.json({ providers: [], bindings: {} }));
  fetch.mockResolvedValueOnce(Response.json({}));
  vi.stubGlobal("fetch", fetch);
  expect((await load()).user).toBeNull();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    "/api/auth/me",
    "/api/profile",
    "/api/providers",
    "/api/settings",
  ]);
});

it("does not fall through to the local profile on proxy routing errors", async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 404 }));
  vi.stubGlobal("fetch", fetch);
  await expect(load()).rejects.toThrow("无法读取登录状态");
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("preserves the settings destination on an unauthenticated deep link", async () => {
  const replace = vi.fn();
  vi.stubGlobal("location", { pathname: "/settings", replace });
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(null, { status: 401 })),
  );
  await expect(load()).rejects.toThrow();
  expect(replace).toHaveBeenCalledWith("/login?next=settings");
});
