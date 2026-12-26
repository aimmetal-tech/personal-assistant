import Fastify from "fastify";
import proxy from "@fastify/http-proxy";
import staticFiles from "@fastify/static";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import process from "node:process";
import { URL } from "node:url";

const policy = [
  "default-src 'self'",
  "img-src 'self' blob:",
  "frame-ancestors 'none'",
  "base-uri 'none'",
  "form-action 'self'",
  "style-src 'self' 'unsafe-inline'",
  "script-src 'self' https://challenges.cloudflare.com",
  "frame-src https://challenges.cloudflare.com",
].join("; ");

export async function createServer(
  env,
  dist = join(import.meta.dirname, "../dist"),
) {
  const origin = new URL(
    env.PUBLIC_ORIGIN || `http://127.0.0.1:${env.PORT || 3000}`,
  );
  const index = await readFile(join(dist, "index.html"));
  const app = Fastify({ trustProxy: env.TRUSTED_PROXY || false });

  app.get("/healthz", async () => ({ ok: true }));

  app.addHook("onRequest", async (request, reply) => {
    if (request.routeOptions.url === "/healthz") return;
    const headers = request.headers;
    if (
      headers.host !== origin.host ||
      (headers.origin !== undefined && headers.origin !== origin.origin)
    ) {
      return reply.code(403).send({ error: "不允许跨站访问" });
    }
    reply.header("X-Content-Type-Options", "nosniff");
    reply.header("Content-Security-Policy", policy);
  });

  app.register(staticFiles, {
    root: join(dist, "assets"),
    prefix: "/assets/",
    index: false,
    immutable: true,
    maxAge: "1y",
  });
  for (const path of ["/", "/login", "/settings"]) {
    app.get(path, async (_request, reply) =>
      reply.type("text/html").header("Cache-Control", "no-store").send(index),
    );
  }

  app.register(proxy, {
    upstream: env.API_ORIGIN || "http://127.0.0.1:8000",
    routes: ["/api", "/api/*", "/readyz"],
    retryMethods: [],
    replyOptions: {
      rewriteRequestHeaders(request, headers) {
        // Fastify resolves the original client only through trusted proxies.
        delete headers.forwarded;
        delete headers["x-forwarded-host"];
        headers.host = origin.host;
        headers["x-real-ip"] = request.ip;
        headers["x-forwarded-for"] = request.ip;
        headers["x-forwarded-proto"] = origin.protocol.slice(0, -1);
        return headers;
      },
      rewriteHeaders(headers) {
        return { ...headers, "cache-control": "no-store" };
      },
      onError(reply) {
        reply
          .code(503)
          .header("Cache-Control", "no-store")
          .send({ error: "服务暂时不可用" });
      },
    },
  });
  return app;
}

if (import.meta.main) {
  const app = await createServer(process.env);
  const address = await app.listen({
    host: process.env.HOST || "127.0.0.1",
    port: Number(process.env.PORT || 3000),
  });
  process.stdout.write(
    `夸夸前端已启动 · ${process.env.PUBLIC_ORIGIN || address}\n`,
  );
}
