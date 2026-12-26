export type User = { uid: string; email: string; enabled: boolean };
export type Group = "LLM" | "EMBEDDING" | "RERANK";
export type LlmProtocol =
  "openai-completions" | "openai-responses" | "anthropic";
export type Provider = {
  id?: string;
  name: string;
  protocol: LlmProtocol;
  url: string;
  models: string[];
  key?: string;
};
export type Catalog = {
  providers: Provider[];
  bindings: Partial<Record<Group, string>>;
};
export type BackfillDomain = { total: number; done: number; ready: boolean };
export type BackfillStatus = {
  total: number;
  done: number;
  pending: number;
  ready: boolean;
  domains: Record<string, BackfillDomain>;
};
export type Service = {
  url: string;
  keySet: boolean;
  site?: boolean;
  siteAvailable?: boolean;
  model: string;
  saved: boolean;
  local?: boolean;
  dim?: number;
  tested?: boolean;
  confirmed?: boolean;
  protocol?: string;
  backfill?: BackfillStatus;
};
export type Fields = Record<
  "assistantName" | "userName" | "background" | "goals" | "communicationStyle",
  string
>;
export type Profile = {
  subscriptions: boolean;
  instance: string;
  fields: Fields;
  step: number;
  tested: boolean;
  embeddingTested: boolean;
  embeddingConfirmed: boolean;
  greeting: boolean;
  completed: boolean;
};
export type Config = {
  profile: Profile;
  user: User | null;
  catalog: Catalog;
  settings: Record<Group, Service>;
};
let uid = "";
let instance = "";
export class ApiError extends Error {
  constructor(
    message: string,
    readonly pending = false,
  ) {
    super(message);
  }
}
export function headers() {
  return {
    "X-Assistant": "web",
    ...(instance ? { "X-Kuakua-Instance": instance } : {}),
    ...(uid ? { "X-Account": uid } : {}),
  };
}

export function subscribe<T>(
  receive: (event: T) => void,
  connection: (online: boolean) => void,
) {
  const controller = new AbortController();
  let retry: number | undefined;
  async function connect() {
    try {
      const response = await fetch("/api/events", {
        headers: { ...headers(), Accept: "text/event-stream" },
        signal: controller.signal,
      });
      if (response.status === 401 || response.status === 409) {
        location.reload();
        return;
      }
      if (
        !response.ok ||
        !response.body ||
        !response.headers.get("content-type")?.startsWith("text/event-stream")
      )
        throw new TypeError("SSE unavailable");
      const reader = response.body
        .pipeThrough(new TextDecoderStream())
        .getReader();
      let buffer = "";
      while (!controller.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += value;
        const lines = buffer.split("\n");
        buffer = lines.pop()!;
        // Each server event is a single JSON data line. Comments are keepalives.
        for (const line of lines)
          if (line.startsWith("data:")) {
            receive(JSON.parse(line.slice(5)));
            connection(true);
          }
      }
    } catch (error) {
      if (!controller.signal.aborted && !(error instanceof TypeError))
        throw error;
    }
    if (!controller.signal.aborted) {
      connection(false);
      retry = window.setTimeout(connect, 2000);
    }
  }
  void connect();
  return () => {
    controller.abort();
    clearTimeout(retry);
  };
}

export async function api<T>(
  path: string,
  data?: unknown,
  method = data === undefined ? "GET" : "POST",
): Promise<T> {
  const response = await fetch("/api/" + path, {
    method,
    headers: {
      ...headers(),
      ...(data && !(data instanceof File)
        ? { "Content-Type": "application/json" }
        : {}),
    },
    body: data instanceof File ? data : data ? JSON.stringify(data) : undefined,
  });
  if (response.status === 401) {
    location.reload();
    throw new ApiError("请重新登录");
  }
  if (!response.headers.get("content-type")?.includes("application/json"))
    throw new ApiError("服务暂时不可用");
  const json = await response.json();
  if (response.status === 409 && json.reset) location.reload();
  if (!response.ok) throw new ApiError(json.error || "请求失败", json.pending);
  return json;
}
export function message(e: unknown) {
  return e instanceof ApiError ? e.message : "无法连接服务，请稍后重试";
}
export async function load(): Promise<Config> {
  const me = await fetch("/api/auth/me");
  if (me.status === 401) {
    location.replace(
      location.pathname === "/settings" ? "/login?next=settings" : "/login",
    );
  }
  if (!me.ok) throw new ApiError("无法读取登录状态");
  const user: User | null = await me.json();
  uid = user?.uid ?? "";
  const profile = await api<Profile>("profile");
  instance = profile.instance;
  const [catalog, settings] = await Promise.all([
    api<Catalog>("providers"),
    api<Config["settings"]>("settings"),
  ]);
  return { user, catalog, settings, profile };
}
