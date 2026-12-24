import { useState, useEffect } from "react";
import { api, message } from "@/lib/api";
import { Dialog, DialogContent, DialogTitle } from "../ui/dialog";
import { Switch } from "../ui/switch";
import { Button } from "../ui/button";

type RetrievalCandidate = {
  id: string | number;
  bm25_rank?: number | null;
  vector_rank?: number | null;
  rrf?: number;
  vector?: number;
  rerank?: number | null;
  exact_reserved?: boolean;
  selected?: boolean;
};

type Event = {
  stage: string;
  name?: string;
  lane?: string;
  mode?: string;
  degraded?: string | null;
  candidates?: RetrievalCandidate[];
  created: number;
  usage?: { input: number; output: number };
  estimated?: number;
  budget?: number;
  requests?: unknown[];
  messages?: unknown[];
  tools?: unknown[];
  page?: object;
  cards?: unknown[];
  previews?: unknown[];
};
type Group = { id: number; cid: string; created: number; events: number };

const laneLabels: Record<string, string> = {
  memory_recall: "长期记忆召回",
  insights: "主动建议",
  history_search: "历史消息检索",
  note_search: "笔记检索",
  digests_interests: "日报兴趣匹配",
};

const modeLabels: Record<string, string> = {
  enhanced: "增强模式（含精排）",
  standard: "标准模式（双路 RRF）",
  lexical_fallback: "词法降级（仅 BM25）",
};

export function Trace({ id, close }: { id: number; close: () => void }) {
  const [items, set] = useState<Event[]>([]);
  const [error, fail] = useState("");
  useEffect(() => {
    api<Event[]>("context/traces/" + id)
      .then(set)
      .catch((e) => fail(message(e)));
  }, [id]);
  return (
    <Dialog
      open
      onOpenChange={(v) => {
        if (!v) close();
      }}
    >
      <DialogContent
        aria-describedby={undefined}
        className="sm:max-w-3xl max-h-[88dvh] overflow-auto"
      >
        <DialogTitle>上下文检查器</DialogTitle>
        {error && <p role="alert">{error}</p>}
        {items.map(
          (
            {
              stage,
              created,
              usage,
              requests,
              messages,
              tools,
              page,
              cards,
              previews,
              lane,
              mode,
              degraded,
              candidates,
              ...other
            },
            i,
          ) => (
            <details key={i} className="min-w-0 rounded-xl bg-muted p-3">
              <summary className="cursor-pointer">
                {i + 1}.{" "}
                {stage === "context"
                  ? "上下文"
                  : stage === "tool"
                    ? "工具调用"
                    : stage === "retrieval"
                      ? "混合检索" +
                        (lane ? " · " + (laneLabels[lane] ?? lane) : "")
                      : stage}{" "}
                {other.name} · {new Date(created * 1000).toLocaleTimeString()}{" "}
                {mode && " · " + (modeLabels[mode] ?? mode)}
                {degraded && " · 降级：" + degraded}
                {usage &&
                  " · 输入 " +
                    usage.input +
                    " / 输出 " +
                    usage.output +
                    " tokens"}
                {other.estimated !== undefined &&
                  " · 估算 " + other.estimated + " / " + other.budget}
              </summary>
              {stage === "retrieval" && candidates && (
                <div className="mt-3 overflow-x-auto">
                  <div className="text-xs text-muted-foreground mb-2">
                    模式：{modeLabels[mode ?? ""] ?? mode ?? "-"}
                    {degraded ? ` · 实际降级状态：${degraded}` : " · 正常"}
                  </div>
                  <table className="w-full text-xs border-collapse">
                    <thead>
                      <tr className="border-b text-left text-muted-foreground">
                        <th className="py-1 pr-2">候选</th>
                        <th className="py-1 pr-2">BM25 排名</th>
                        <th className="py-1 pr-2">向量排名</th>
                        <th className="py-1 pr-2">RRF 分</th>
                        <th className="py-1 pr-2">向量分</th>
                        <th className="py-1 pr-2">重排分</th>
                        <th className="py-1">状态</th>
                      </tr>
                    </thead>
                    <tbody>
                      {candidates.map((c, idx) => (
                        <tr key={idx} className="border-b border-border/50">
                          <td className="py-1 pr-2 font-mono">
                            {String(c.id)}
                          </td>
                          <td className="py-1 pr-2">{c.bm25_rank ?? "-"}</td>
                          <td className="py-1 pr-2">{c.vector_rank ?? "-"}</td>
                          <td className="py-1 pr-2 font-mono">
                            {c.rrf !== undefined ? c.rrf.toFixed(4) : "-"}
                          </td>
                          <td className="py-1 pr-2 font-mono">
                            {c.vector !== undefined ? c.vector.toFixed(3) : "-"}
                          </td>
                          <td className="py-1 pr-2 font-mono">
                            {c.rerank !== null && c.rerank !== undefined
                              ? c.rerank.toFixed(3)
                              : "-"}
                          </td>
                          <td className="py-1">
                            {c.selected ? "入选" : "淘汰"}
                            {c.exact_reserved ? "（专名保留）" : ""}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {Object.entries({
                发送时的页面: page,
                自动附带的内容: cards?.length ? cards : undefined,
                已读取的预览: previews?.length ? previews : undefined,
                实际请求: requests,
                逻辑消息: messages,
                工具定义: tools,
                详情: { ...other, usage, lane, mode, degraded },
              }).map(
                ([title, value]) =>
                  value && (
                    <details
                      key={title}
                      className="mt-3"
                      open={
                        title === "实际请求" ||
                        (!requests && stage !== "retrieval")
                      }
                    >
                      <summary className="cursor-pointer">{title}</summary>
                      <pre className="text-xs whitespace-pre-wrap break-all my-2">
                        {JSON.stringify(value, null, 2)}
                      </pre>
                    </details>
                  ),
              )}
            </details>
          ),
        )}
      </DialogContent>
    </Dialog>
  );
}

export function Developer() {
  const [enabled, set] = useState(false),
    [rows, list] = useState<Group[]>([]),
    [error, fail] = useState(""),
    [id, select] = useState<number>();
  useEffect(() => {
    api<{ enabled: boolean }>("settings/inspector")
      .then((v) => set(v.enabled))
      .catch((e) => fail(message(e)));
    api<Group[]>("context/traces")
      .then(list)
      .catch((e) => fail(message(e)));
  }, []);
  return (
    <>
      <label className="flex items-center justify-between">
        上下文检查器
        <Switch
          checked={enabled}
          onCheckedChange={(v) =>
            api<{ enabled: boolean }>(
              "settings/inspector",
              { enabled: v },
              "PUT",
            )
              .then((r) => set(r.enabled))
              .catch((e) => fail(message(e)))
          }
        />
      </label>
      <p className="text-sm text-muted-foreground">
        开启后记录后续请求的脱敏消息、检索双路排名与工具结果，仍可能包含个人信息。最多保留
        7 天、100 组。
      </p>
      {error && <p role="alert">{error}</p>}
      {rows.length > 0 && (
        <Button
          variant="outline"
          onClick={() => {
            if (confirm("永久清空全部上下文检查记录？聊天记录将保留。"))
              void api("context/traces", undefined, "DELETE")
                .then(() => list([]))
                .catch((e) => fail(message(e)));
          }}
        >
          清空检查记录
        </Button>
      )}
      {rows.map((r) => (
        <button className="text-left" key={r.id} onClick={() => select(r.id)}>
          {new Date(r.created * 1000).toLocaleString()} ·{" "}
          {r.cid === "main" ? "主对话" : "旁聊"} · {r.events} 项
        </button>
      ))}
      {id !== undefined && <Trace id={id} close={() => select(undefined)} />}
    </>
  );
}
