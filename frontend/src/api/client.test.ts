import { afterEach, expect, it, vi } from "vitest";
import { api, load, subscribe } from "./client";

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

it("returns stale settings tabs to onboarding only on a reset conflict", async () => {
  const replace = vi.fn();
  vi.stubGlobal("location", { pathname: "/settings", replace });
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  fetch.mockResolvedValueOnce(
    Response.json({ error: "busy" }, { status: 409 }),
  );
  await expect(api("profile")).rejects.toThrow("busy");
  expect(replace).not.toHaveBeenCalled();
  fetch.mockResolvedValueOnce(
    Response.json({ error: "reset", reset: true }, { status: 409 }),
  );
  await expect(api("profile")).rejects.toThrow("reset");
  expect(replace).toHaveBeenCalledWith("/");
  replace.mockClear();
  fetch.mockResolvedValueOnce(Response.json({ reset: true }, { status: 409 }));
  const stop = subscribe(vi.fn(), vi.fn());
  await vi.waitFor(() => expect(replace).toHaveBeenCalledWith("/"));
  stop();
});
