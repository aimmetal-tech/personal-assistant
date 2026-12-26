import { useState, useEffect } from "react";
import { api, type DTO, message } from "@/api/client";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Switch } from "../ui/switch";

type State = DTO["SubscriptionsDTO"];
export function Subscriptions({
  configured,
  done,
}: {
  configured: boolean;
  done: () => void;
}) {
  const [data, set] = useState<State>();
  const [source, choose] = useState("");
  const [note, notify] = useState("");
  const [busy, wait] = useState(false);
  useEffect(() => {
    api<State>("subscriptions")
      .then(set)
      .catch((e) => notify(message(e)));
  }, []);
  async function send(
    ...[method, body]:
      | ["POST", DTO["SubscribeDTO"]]
      | ["PATCH", DTO["ChangeSubscriptionDTO"]]
      | ["PUT", DTO["ScheduleDTO"]]
      | ["digest"]
  ) {
    wait(true);
    notify("");
    try {
      if (method === "digest") {
        const result = await api<DTO["DigestResultDTO"]>(
          "subscriptions/digest",
          {},
        );
        notify(
          result.sent ? "已发送至主对话" : "暂无可推送内容，请检查订阅和模型",
        );
      } else {
        const next = await api<State>("subscriptions", body, method);
        set((old) =>
          method === "PUT" || !old
            ? next
            : {
                ...next,
                enabled: old.enabled,
                fixed: old.fixed,
                focus: old.focus,
              },
        );
        if (method === "PUT") {
          done();
          notify("已保存");
        }
        if (method === "POST") choose("");
      }
    } catch (e) {
      notify(message(e));
    } finally {
      wait(false);
    }
  }
  if (!data) return <p>{note || "加载中…"}</p>;
  return (
    <fieldset disabled={busy} className="grid gap-4 min-w-0">
      <label>
        信息源
        <select
          className="block w-full p-2 border rounded-lg bg-background"
          value={source in data.sources ? source : ""}
          onChange={(e) => choose(e.target.value)}
        >
          <option value="">自定义 RSS / Atom</option>
          {Object.entries(data.sources).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
      </label>
      {!(source in data.sources) && (
        <Input
          aria-label="订阅地址"
          value={source}
          placeholder="https://"
          onChange={(e) => choose(e.target.value)}
        />
      )}
      <Button
        variant="outline"
        disabled={!source}
        onClick={() => send("POST", { source })}
      >
        添加订阅
      </Button>
      {data.feeds.map((row) => (
        <div className="flex gap-2 items-center" key={row.id}>
          <span className="flex-1 min-w-0 break-words">
            {row.title}
            {row.error && (
              <small className="block text-destructive">{row.error}</small>
            )}
          </span>
          <Switch
            aria-label={"启用" + row.title}
            checked={!!row.enabled}
            onCheckedChange={(v) =>
              send("PATCH", { id: row.id, enabled: Number(v) })
            }
          />
          <Button
            variant="ghost"
            onClick={() => {
              if (confirm("取消订阅并清除缓存文章？"))
                void send("PATCH", { id: row.id, enabled: -1 });
            }}
          >
            取消订阅
          </Button>
        </div>
      ))}
      <label className="flex justify-between">
        每日摘要
        <Switch
          checked={data.enabled}
          onCheckedChange={(enabled) => set({ ...data, enabled })}
        />
      </label>
      <p className="text-muted-foreground text-sm">
        自动选源和摘要使用你的模型额度。
        {configured && data.enabled && "预计 " + data.next + "（北京时间）"}
      </p>
      <label>
        推送方式
        <select
          className="bg-background border rounded-lg p-2 ml-3"
          value={data.fixed ? "fixed" : "smart"}
          onChange={(e) =>
            set({ ...data, fixed: e.target.value === "smart" ? "" : "12:00" })
          }
        >
          <option value="smart">智能选时</option>
          <option value="fixed">固定时间</option>
        </select>
      </label>
      {data.fixed && (
        <Input
          type="time"
          aria-label="推送时间"
          value={data.fixed}
          onChange={(e) => set({ ...data, fixed: e.target.value })}
        />
      )}
      <Input
        aria-label="关注方向"
        placeholder="关注方向"
        value={data.focus}
        maxLength={300}
        onChange={(e) => set({ ...data, focus: e.target.value })}
      />
      <div className="flex gap-3">
        <Button
          onClick={() =>
            send("PUT", {
              enabled: data.enabled,
              fixed: data.fixed,
              focus: data.focus,
            })
          }
        >
          保存订阅设置
        </Button>
        <Button
          disabled={!configured}
          variant="outline"
          onClick={() => send("digest")}
        >
          立即生成摘要
        </Button>
      </div>
      {note && <p role="status">{note}</p>}
    </fieldset>
  );
}
