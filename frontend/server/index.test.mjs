import assert from "node:assert/strict";
import { Buffer } from "node:buffer";
import { once } from "node:events";
import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import { createServer as httpServer, get } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { createServer } from "./index.mjs";

const host = "assistant.example.test";
const origin = "https://" + host;
const headers = { host, origin };

async function fixture(t, handler, env = {}) {
  const root = await mkdtemp(join(tmpdir(), "assistant-web-"));
  t.after(() => rm(root, { recursive: true }));
  await mkdir(join(root, "assets"));
  await writeFile(join(root, "index.html"), "<html>Test</html>");
  await writeFile(join(root, "assets/main-HASH.js"), "export {}");
  const api = httpServer(handler).listen(0, "127.0.0.1");
  await once(api, "listening");
  const app = await createServer(
    {
      PUBLIC_ORIGIN: origin,
      API_ORIGIN: "http://127.0.0.1:" + api.address().port,
      ...env,
    },
    root,
  );
  t.after(async () => {
    api.closeAllConnections();
    api.close();
    await app.close();
  });
  return { app, api };
}

test("serves pages and hashed assets without the API or SPA fallthrough", async (t) => {
  const { app, api } = await fixture(t);
  await new Promise((done) => api.close(done));
  assert.equal((await app.inject("/healthz")).statusCode, 200);
  for (const url of ["/", "/settings", "/login?next=settings"]) {
    const page = await app.inject({ url, headers });
    assert.equal(page.statusCode, 200);
    assert.equal(page.body, "<html>Test</html>");
    assert.equal(page.headers["cache-control"], "no-store");
    assert.match(
      page.headers["content-security-policy"],
      /frame-ancestors 'none'/,
    );
  }
  const asset = await app.inject({ url: "/assets/main-HASH.js", headers });
  assert.equal(asset.body, "export {}");
  assert.match(asset.headers["cache-control"], /immutable/);
  for (const url of [
    "/assets/missing.js",
    "/src/main.tsx",
    "/.env",
    "/unknown",
  ]) {
    assert.equal((await app.inject({ url, headers })).statusCode, 404);
  }
  for (const url of ["/api/profile", "/readyz"]) {
    const result = await app.inject({ url, headers });
    assert.equal(result.statusCode, 503);
    assert.deepEqual(result.json(), { error: "服务暂时不可用" });
  }
  for (const extra of [
    { host: "invalid" },
    { origin: "https://another.example" },
  ]) {
    const result = await app.inject({
      url: "/api/profile",
      headers: { ...headers, ...extra },
    });
    assert.equal(result.statusCode, 403);
  }
});

test("forwards cookies, account headers, raw upload and backend conflict exactly once", async (t) => {
  const received = [];
  const { app } = await fixture(t, async (req, res) => {
    const parts = [];
    for await (const part of req) parts.push(part);
    received.push({
      url: req.url,
      headers: req.headers,
      data: Buffer.concat(parts),
    });
    res.writeHead(409, {
      "Content-Type": "application/json",
      "Set-Cookie":
        "__Host-assistant=mock; HttpOnly; Secure; SameSite=lax; Path=/",
    });
    res.end(JSON.stringify({ error: "conflict", pending: true }));
  });
  const url =
    "/api/files?name=%E6%96%87%E6%A1%A3%2Bv1.docx&conversation_id=main";
  const payload = Buffer.alloc(2 * 1024 * 1024, 190);
  const result = await app.inject({
    method: "POST",
    url,
    remoteAddress: "192.0.2.8",
    headers: {
      ...headers,
      cookie: "__Host-assistant=mock",
      "x-assistant": "web",
      "x-account": "user",
      "x-kuakua-instance": "test-instance",
      "x-real-ip": "203.0.113.24",
      "x-forwarded-for": "203.0.113.24",
      "content-type": "application/octet-stream",
    },
    payload,
  });
  assert.equal(received.length, 1);
  const [r] = received;
  assert.equal(r.url, url);
  assert.deepEqual(r.data, payload);
  assert.equal(r.headers.host, host);
  assert.equal(r.headers.origin, origin);
  assert.equal(r.headers.cookie, "__Host-assistant=mock");
  assert.equal(r.headers["x-account"], "user");
  assert.equal(r.headers["x-assistant"], "web");
  assert.equal(r.headers["x-kuakua-instance"], "test-instance");
  assert.equal(r.headers["x-real-ip"], "192.0.2.8");
  assert.equal(r.headers["x-forwarded-for"], "192.0.2.8");
  assert.equal(result.statusCode, 409);
  assert.deepEqual(result.json(), { error: "conflict", pending: true });
  assert.equal(result.headers["cache-control"], "no-store");
  assert.match(
    result.headers["set-cookie"].toString(),
    /HttpOnly; Secure; SameSite=lax/,
  );
});

test(
  "keeps the trusted gateway IP and streams SSE until the browser disconnects",
  { timeout: 5000 },
  async (t) => {
    let clientIP;
    const closed = Promise.withResolvers();
    const { app } = await fixture(
      t,
      (req, res) => {
        clientIP = req.headers["x-real-ip"];
        res.writeHead(200, {
          "Content-Type": "text/event-stream",
          "X-Accel-Buffering": "no",
        });
        res.write('data: {"type":"sync"}\n\n');
        res.once("close", closed.resolve);
      },
      { TRUSTED_PROXY: "127.0.0.1" },
    );
    const address = await app.listen({ host: "127.0.0.1", port: 0 });
    const req = get(address + "/api/events", {
      headers: { ...headers, "x-forwarded-for": "192.0.2.9" },
    });
    t.after(() => req.destroy());
    const [response] = await once(req, "response");
    assert.equal(clientIP, "192.0.2.9");
    assert.equal(response.headers["x-accel-buffering"], "no");
    const [data] = await once(response, "data");
    assert.equal(data.toString(), 'data: {"type":"sync"}\n\n');
    req.destroy();
    await closed.promise;
  },
);
