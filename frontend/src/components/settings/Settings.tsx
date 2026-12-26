import { Developer } from "../chat/Inspector";
import { Subscriptions } from "./Subscriptions";
import { useEffect, useState } from "react";
import { motion } from "motion/react";
import {
  ArrowUpDown,
  Box,
  Brain,
  Check,
  CircleUser,
  Cloud,
  Cpu,
  Eye,
  EyeOff,
  Layers,
  LoaderCircle,
  LogOut,
  Monitor,
  Moon,
  Network,
  Plus,
  RefreshCw,
  Settings2,
  Sun,
  Trash2,
} from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import { themes, type Theme } from "@/lib/theme";
import {
  api,
  type DTO,
  message,
  type Config,
  type Catalog,
  type Group,
  type LlmProtocol,
  type Provider,
} from "@/api/client";
import {
  QIANWEN_EMBEDDING_DIM,
  QIANWEN_EMBEDDING_MODEL,
  QIANWEN_EMBEDDING_URL,
  binding,
  changed,
  labels,
  llmProtocolLabels,
  llmProtocols,
  presets,
  previewEndpoints,
  rerankProtocols,
  selectProvider,
  type Binding,
} from "./data";
import { ProfileField, fields } from "../ProfileFields";
import { ModelPicker } from "./ModelPicker";

const sections = {
  profile: "个人资料",
  providers: "服务商管理",
  ...labels,
  tavily: "联网搜索",
  subscriptions: "信息订阅",
  worker: "记忆管理",
  theme: "外观",
  developer: "开发者选项",
  account: "账号",
};
export type Tab = keyof typeof sections;
const icons = {
  profile: CircleUser,
  providers: Cloud,
  LLM: Cpu,
  EMBEDDING: Layers,
  RERANK: ArrowUpDown,
  tavily: Network,
  subscriptions: Layers,
  worker: Brain,
  theme: Settings2,
  developer: Settings2,
  account: CircleUser,
};
const tabs = Object.keys(sections) as Tab[];
type Props = {
  config: Config;
  update: (c: Config) => void;
  close: () => void;
  initial: Tab;
  go: (t: Tab) => void;
  visible: boolean;
  guided?: Group;
  theme: Theme;
  setTheme: (t: Theme) => void;
};

function serviceAddress(url: string) {
  return url.trim().replace(/\/+$/, "");
}

export function Settings({
  config: c,
  update,
  close,
  initial: tab,
  go,
  visible,
  guided,
  theme,
  setTheme,
}: Props) {
  const [confirmReset, askReset] = useState(false);
  if (!visible && confirmReset) askReset(false);

  const [searchKey, inputSearchKey] = useState("");
  const [searchOn, setSearchOn] = useState(false);
  const [embedKey, setEmbedKey] = useState("");
  const [confirmation, setEmbedConfirm] = useState<boolean>();
  const embedConfirm = confirmation ?? c.profile.embeddingConfirmed;
  useEffect(() => {
    if (tab === "tavily")
      void api<DTO["IntegrationDTO"]>("tavily")
        .then((r) => setSearchOn(r.enabled))
        .catch((e) => fail(message(e)));
  }, [tab]);
  const [profileDraft, change] = useState<Config["profile"]["fields"]>();
  const values = profileDraft ?? c.profile.fields;

  const [providerDrafts, setProviderDrafts] = useState<
    Record<string, Provider>
  >({});
  const [subscriptionsVisited, visitSubscriptions] = useState(
    tab === "subscriptions",
  );
  const [base, setBase] = useState<Provider | null>(null);
  const draftKey = base?.id ?? "new:" + base?.name;
  const draft = base && (providerDrafts[draftKey] ?? base);
  function edit(next: Provider) {
    setProviderDrafts({ ...providerDrafts, [draftKey]: next });
  }
  function discardProvider() {
    const next = { ...providerDrafts };
    delete next[draftKey];
    setProviderDrafts(next);
  }
  const [showKey, show] = useState(false);
  const [selected, choose] = useState<Partial<Record<Group, string>>>({});
  const [modelDrafts, setModelDrafts] = useState<
    Partial<Record<Group, Record<string, Binding>>>
  >({});
  function activeModel(g: Group) {
    const id = selected[g] ?? c.catalog.bindings[g] ?? "";
    return modelDrafts[g]?.[id] ?? selectProvider(c, g, id);
  }
  function revise(g: Group, next: Binding) {
    setModelDrafts({
      ...modelDrafts,
      [g]: { ...modelDrafts[g], [next.provider]: next },
    });
  }
  function clearModel(g: Group) {
    const next = { ...modelDrafts[g] };
    delete next[activeModel(g).provider];
    setModelDrafts({ ...modelDrafts, [g]: next });
    choose({ ...selected, [g]: undefined });
  }
  const [worker, enable] = useState(!!c.user?.enabled);
  const [working, wait] = useState(false),
    [error, fail] = useState(""),
    [status, note] = useState("");
  const { providers } = c.catalog;
  const group = tab in labels ? (tab as Group) : null;
  const model = group ? activeModel(group) : null;
  const current = providers.find((p) => p.id === model?.provider);
  const endpointPreview = draft
    ? previewEndpoints(draft.url, draft.protocol)
    : null;
  const urlPlaceholder =
    llmProtocols.find(([id]) => id === draft?.protocol)?.[2] ??
    "https://api.example.com";
  function dirty(t: Tab) {
    if (t === "profile")
      return fields.some(([k]) => values[k] !== c.profile.fields[k]);
    if (t === "providers") return !!draft && !!base && changed(draft, base);
    if (t === "worker") return !!c.user && worker !== c.user.enabled;
    if (t === "EMBEDDING") {
      return !!embedKey.trim() || embedConfirm !== c.profile.embeddingConfirmed;
    }
    if (t in labels) {
      const g = t as Group,
        v = activeModel(g),
        b = binding(c, g);
      return (
        v.model !== b.model ||
        v.provider !== b.provider ||
        (g === "RERANK" && (v.protocol ?? "auto") !== (b.protocol ?? "auto")) ||
        (!!v.models &&
          JSON.stringify(v.models) !==
            JSON.stringify(providers.find((p) => p.id === v.provider)?.models))
      );
    }
    return false;
  }
  const unsaved =
    tabs.some(dirty) || Object.keys(providerDrafts).some((k) => k !== draftKey);
  useEffect(() => {
    if (!visible) return;
    function escape(e: KeyboardEvent) {
      if (
        e.key === "Escape" &&
        !e.defaultPrevented &&
        !confirmReset &&
        !working
      )
        close();
    }
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [visible, close, confirmReset, working]);
  function select(t: Tab) {
    if (t === "subscriptions" || tab === "subscriptions")
      visitSubscriptions(true);
    go(t);
    fail("");
    note("");
    show(false);
  }
  function open(p: Provider | null) {
    setBase(p);
    show(false);
    note("");
    fail("");
  }
  function reset() {
    if (tab === "profile") change(undefined);
    if (tab === "providers") {
      discardProvider();
      open(base?.id ? base : null);
    }
    if (tab === "EMBEDDING") {
      setEmbedKey("");
      setEmbedConfirm(undefined);
    } else if (group) clearModel(group);
    if (tab === "worker") enable(!!c.user?.enabled);
    note("");
    fail("");
  }
  async function run(task: () => Promise<void>) {
    wait(true);
    fail("");
    note("");
    try {
      await task();
    } catch (e) {
      fail(message(e));
    } finally {
      wait(false);
    }
  }
  async function refresh(catalog: Catalog) {
    const settings = await api<Config["settings"]>("settings");
    update({
      ...c,
      catalog,
      settings,
      profile: await api<Config["profile"]>("profile"),
    });
  }
  function saveProfile(clear = false) {
    return run(async () => {
      const profile = await api<Config["profile"]>(
        "profile",
        {
          step: c.profile.step,
          fields: clear
            ? {
                assistantName: "夸夸",
                userName: "",
                background: "",
                goals: "",
                communicationStyle: "",
              }
            : values,
        },
        "PUT",
      );
      update({ ...c, profile });
      change(undefined);
      note("已保存");
    });
  }
  function save(clear = false) {
    if (tab === "profile") return saveProfile();
    return run(async () => {
      if (tab === "providers" && draft) {
        const path = "providers" + (draft.id ? "/" + draft.id : "");
        const catalog = await api<Catalog>(
          path,
          clear ? undefined : draft,
          clear ? "DELETE" : draft.id ? "PUT" : "POST",
        );
        const id = draft.id;
        if (
          id &&
          !clear &&
          (draft.key ||
            draft.protocol !== base?.protocol ||
            serviceAddress(draft.url) !== base?.url)
        ) {
          const next = { ...modelDrafts };
          for (const purpose of Object.keys(next) as Group[]) {
            const cached = next[purpose]?.[id];
            if (cached?.models) {
              next[purpose] = {
                ...next[purpose],
                [id]: { ...cached, models: undefined },
              };
            }
          }
          setModelDrafts(next);
        }
        update({ ...c, catalog });
        discardProvider();
        open(null);
        try {
          await refresh(catalog);
          if (guided && !clear) {
            const id =
              draft.id ??
              catalog.providers.find(
                (p) => !providers.some((old) => old.id === p.id),
              )?.id;
            if (id) choose({ ...selected, [guided]: id });
            select(guided);
          }
        } catch {
          fail("服务商已更新，请刷新页面同步配置");
        }
      } else if (group === "EMBEDDING") {
        const settings =
          !clear && !embedKey.trim() && c.settings.EMBEDDING.site
            ? (
                await api<DTO["EmbeddingResultDTO"]>(
                  "settings/EMBEDDING/test",
                  {
                    confirm: embedConfirm,
                  },
                )
              ).settings
            : await api<Config["settings"]>(
                "settings/EMBEDDING",
                clear
                  ? { reset: true, confirm: embedConfirm }
                  : { key: embedKey, confirm: embedConfirm },
              );
        const profile = await api<Config["profile"]>("profile");
        setEmbedKey("");
        setEmbedConfirm(undefined);
        update({ ...c, settings, profile });
        if (guided && !clear) close();
      } else if (group && model) {
        const data = clear ? { reset: true } : model;
        const settings = await api<Config["settings"]>(
          "settings/" + group,
          data,
        );
        const bindings = { ...c.catalog.bindings };
        if (clear) delete bindings[group];
        else bindings[group] = model.provider;
        const rows = providers.map((p) =>
          model.models && !clear && p.id === model.provider
            ? { ...p, models: model.models }
            : p,
        );
        update({
          ...c,
          settings,
          catalog: { providers: rows, bindings },
          profile: await api<Config["profile"]>("profile"),
        });
        clearModel(group);
        if (guided && !clear && !dirty("providers")) close();
      } else if (tab === "worker" && c.user) {
        await api("settings/worker", { enabled: worker });
        update({ ...c, user: { ...c.user, enabled: worker } });
      }
      note(
        clear
          ? group && c.settings[group].siteAvailable
            ? "已恢复统一模型"
            : "已清除"
          : "已保存",
      );
    });
  }
  function detect(p: Provider) {
    return run(async () => {
      const { models } = await api<DTO["ProviderModelsDTO"]>(
        "providers/detect",
        p,
      );
      if (tab === "providers") edit({ ...p, models });
      else if (group && model) revise(group, { ...model, models });
      note("发现 " + models.length + " 个模型");
    });
  }
  function remove() {
    if (
      confirm(
        tab === "providers"
          ? "将删除此服务商、密钥及模型列表。确定删除吗？"
          : group && c.settings[group].siteAvailable
            ? group === "LLM"
              ? "解除绑定并恢复统一模型？将发送两张合成图片验证，产生模型用量。"
              : group === "EMBEDDING"
                ? "清除个人密钥并恢复统一向量模型？已确认的后台补建将使用统一模型。"
                : "解除绑定并恢复统一模型？"
            : c.user
              ? "将清除当前模型绑定，保留服务商。继续吗？"
              : "将清除绑定并恢复本机默认设置。继续吗？",
      )
    )
      void save(true);
  }
  function field(k: "name" | "url", title: string, placeholder = "") {
    return (
      draft && (
        <label className="field">
          {title}
          <Input
            value={draft[k] ?? ""}
            placeholder={placeholder}
            onChange={(e) => {
              const addressChanged =
                k === "url" &&
                serviceAddress(e.target.value) !== serviceAddress(draft.url);
              edit({
                ...draft,
                [k]: e.target.value,

                ...(addressChanged && { models: [] }),
              });
              note("");
            }}
          />
        </label>
      )
    );
  }
  function detectButton(p: Provider) {
    return (
      <Button variant="outline" onClick={() => detect(p)}>
        <RefreshCw />
        检测模型列表
      </Button>
    );
  }
  return (
    <main
      hidden={!visible}
      aria-label="设置"
      className={
        visible
          ? "flex flex-col sm:flex-row mx-auto max-w-6xl h-dvh overflow-hidden"
          : "hidden"
      }
    >
      <aside className="bg-muted shrink-0 sm:overflow-y-auto sm:w-48 p-3 sm:p-4 border-b sm:border-r sm:border-b-0">
        <div className="flex items-center justify-between mb-2 sm:mb-6">
          <h1 className="text-lg font-semibold p-2">设置</h1>
          <Button variant="ghost" onClick={close}>
            {guided ? "返回引导" : "返回聊天"}
          </Button>
        </div>
        <nav className="flex sm:flex-col gap-1 overflow-x-auto">
          {tabs
            .filter((t) =>
              guided
                ? t === "providers" || t === guided
                : c.user || !["account", "worker"].includes(t),
            )
            .map((t) => {
              const Icon = icons[t];
              return (
                <button
                  key={t}
                  disabled={working}
                  aria-current={tab === t ? "page" : undefined}
                  onClick={(e) => {
                    select(t);
                    e.currentTarget.scrollIntoView({
                      inline: "nearest",
                      block: "nearest",
                    });
                  }}
                  className={cn(
                    "relative flex items-center gap-2.5 px-3 py-2.5 rounded-xl shrink-0 text-muted-foreground hover:bg-accent",
                    tab === t && "text-foreground font-medium",
                  )}
                >
                  {tab === t && (
                    <motion.span
                      layoutId="settings-active"
                      className="absolute inset-0 bg-background rounded-xl shadow-sm"
                    />
                  )}
                  <Icon className="relative size-4" />
                  <span className="relative">{sections[t]}</span>
                  {dirty(t) && (
                    <span
                      className="relative size-1.5 rounded-full bg-amber-500"
                      aria-label="有未保存的更改"
                    />
                  )}
                </button>
              );
            })}
        </nav>
      </aside>
      <section className="flex flex-col flex-1 min-h-0 min-w-0">
        <div className="flex items-center gap-3 px-6 sm:px-8 py-5 sm:pt-7">
          <h2 className="font-semibold text-lg">{sections[tab]}</h2>
          {group && (
            <span className="text-xs text-muted-foreground">
              {c.settings[group].site
                ? "统一模型"
                : c.settings[group].saved
                  ? "自定义"
                  : c.settings[group].keySet || c.settings[group].local
                    ? "已配置"
                    : "未配置"}
            </span>
          )}
        </div>
        <motion.div
          initial={{ opacity: 0, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          className="overflow-auto flex-1 px-6 sm:px-8 pb-4"
        >
          <fieldset disabled={working} className="grid gap-5 min-w-0">
            {tab === "providers" &&
              (!draft ? (
                <>
                  {providers.map((p) => (
                    <button
                      key={p.id}
                      onClick={() => open(p)}
                      className="border rounded-xl flex gap-3 items-center p-4 text-left hover:bg-muted min-w-0"
                    >
                      <Box className="size-5 shrink-0" />
                      <div className="flex-1 truncate">
                        <div className="flex items-center gap-2 min-w-0">
                          <b className="truncate">{p.name}</b>
                          <span className="text-[11px] px-1.5 py-0.5 rounded bg-muted text-muted-foreground shrink-0">
                            {llmProtocolLabels[p.protocol] ?? p.protocol}
                          </span>
                        </div>
                        <div className="truncate text-xs mt-1 text-muted-foreground">
                          {p.url}
                        </div>
                      </div>
                      <span className="text-xs text-muted-foreground">
                        {p.models.length || "已配置"}
                        {p.models.length ? " 个模型" : ""}
                      </span>
                    </button>
                  ))}
                  <div className="grid gap-3">
                    <h3 className="text-muted-foreground text-xs">
                      添加服务商
                    </h3>
                    <div className="flex flex-wrap gap-2">
                      {presets.map((p) => (
                        <Button
                          variant="outline"
                          key={p.name}
                          onClick={() => open(p)}
                        >
                          <Plus />
                          {p.name || "自定义"}
                        </Button>
                      ))}
                    </div>
                  </div>
                </>
              ) : (
                <>
                  <div className="flex justify-between">
                    <Button
                      variant="ghost"
                      onClick={() => {
                        open(null);
                      }}
                    >
                      ‹ 服务商列表
                    </Button>
                    {draft.id && (
                      <Button
                        variant="ghost"
                        className="text-destructive"
                        onClick={remove}
                      >
                        <Trash2 />
                        删除
                      </Button>
                    )}
                  </div>
                  {field("name", "服务商名称")}
                  <label className="field">
                    接口协议
                    <select
                      className="border h-10 px-3 rounded-lg bg-background"
                      value={draft.protocol}
                      onChange={(e) => {
                        edit({
                          ...draft,
                          protocol: e.target.value as LlmProtocol,
                          models: [],
                        });
                        note("");
                      }}
                    >
                      {llmProtocols.map(([id, label]) => (
                        <option value={id} key={id}>
                          {label}
                        </option>
                      ))}
                    </select>
                  </label>
                  {field("url", "API 地址", urlPlaceholder)}
                  {endpointPreview && (
                    <div className="rounded-xl border bg-muted/40 p-3 text-xs text-muted-foreground space-y-1">
                      <div className="break-all">
                        对话接口：
                        <code className="text-foreground">
                          {endpointPreview.chat}
                        </code>
                      </div>
                      <div className="break-all">
                        模型列表：
                        <code className="text-foreground">
                          {endpointPreview.models}
                        </code>
                      </div>
                    </div>
                  )}
                  <div className="field">
                    <label htmlFor="api-key">API Key</label>
                    <div className="relative">
                      <Input
                        id="api-key"
                        className="pr-10"
                        autoComplete="new-password"
                        placeholder={
                          draft.id && serviceAddress(draft.url) === base?.url
                            ? "已配置，留空保留"
                            : "输入密钥"
                        }
                        value={draft.key ?? ""}
                        type={visible && showKey ? "text" : "password"}
                        onChange={(e) => {
                          edit({ ...draft, key: e.target.value, models: [] });
                          note("");
                        }}
                      />
                      <button
                        aria-label={showKey ? "隐藏密钥" : "显示密钥"}
                        onClick={() => show(!showKey)}
                        className="absolute right-3 top-2.5"
                      >
                        {showKey ? <EyeOff size={16} /> : <Eye size={16} />}
                      </button>
                    </div>
                  </div>
                  <div className="flex items-center gap-3">
                    {detectButton(draft)}
                    <span className="text-muted-foreground text-xs">
                      {draft.models.length > 0
                        ? draft.models.length + " 个模型"
                        : ""}
                    </span>
                  </div>
                </>
              ))}
            {group === "EMBEDDING" && (
              <>
                <div className="rounded-xl border bg-muted/40 p-4 text-xs text-muted-foreground space-y-1.5">
                  <div>
                    固定服务：千问 AI 平台北京地域按量 Embedding（
                    <strong className="text-foreground">
                      {QIANWEN_EMBEDDING_MODEL}
                    </strong>
                    ，{QIANWEN_EMBEDDING_DIM} 维）
                  </div>
                  <div className="break-all">
                    固定地址：{QIANWEN_EMBEDDING_URL}
                  </div>
                  <div>
                    禁止使用 Token Plan 密钥和端点。仅填写按量 Embedding Key。
                  </div>
                </div>
                <div className="field">
                  <label htmlFor="settings-embed-key">
                    千问按量 Embedding Key
                  </label>
                  <div className="relative">
                    <Input
                      id="settings-embed-key"
                      className="pr-10"
                      autoComplete="new-password"
                      type={visible && showKey ? "text" : "password"}
                      placeholder={
                        c.settings.EMBEDDING.site
                          ? "留空使用统一模型"
                          : c.settings.EMBEDDING?.keySet
                            ? "已配置，留空复用同地址密钥"
                            : "输入千问北京地域按量 Embedding Key"
                      }
                      value={embedKey}
                      onChange={(e) => {
                        setEmbedKey(e.target.value);
                        note("");
                      }}
                    />
                    <button
                      type="button"
                      aria-label={showKey ? "隐藏密钥" : "显示密钥"}
                      onClick={() => show(!showKey)}
                      className="absolute right-3 top-2.5"
                    >
                      {showKey ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                </div>
                <label className="flex items-start gap-2 text-xs text-muted-foreground leading-5">
                  <input
                    type="checkbox"
                    className="mt-0.5"
                    checked={embedConfirm}
                    onChange={(e) => setEmbedConfirm(e.target.checked)}
                  />
                  <span>
                    我已知晓并同意：验证与保存后自动后台补算会将旧笔记、历史消息、已发布日报与需重建的长期记忆正文发送至千问并按量计费。
                  </span>
                </label>
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    disabled={
                      !embedConfirm ||
                      (!embedKey.trim() && !c.settings.EMBEDDING?.keySet)
                    }
                    onClick={() => void save()}
                  >
                    验证并保存
                  </Button>
                  {c.settings.EMBEDDING?.saved && (
                    <Button variant="ghost" onClick={remove}>
                      {c.settings.EMBEDDING.siteAvailable
                        ? "恢复统一模型"
                        : "清除密钥"}
                    </Button>
                  )}
                </div>
                {c.settings.EMBEDDING?.backfill && (
                  <div className="text-xs text-muted-foreground">
                    {c.settings.EMBEDDING.backfill.ready
                      ? `索引状态：已就绪（共 ${c.settings.EMBEDDING.backfill.total} 项）`
                      : `后台分批补建中：已完成 ${c.settings.EMBEDDING.backfill.done} / ${c.settings.EMBEDDING.backfill.total} 项`}
                  </div>
                )}
              </>
            )}
            {group && group !== "EMBEDDING" && model && (
              <>
                <label className="field">
                  服务商
                  <select
                    className="border h-10 px-3 rounded-lg bg-background"
                    value={model.provider}
                    onChange={(e) => {
                      const id = e.target.value;
                      choose({ ...selected, [group]: id });
                      note("");
                      fail("");
                    }}
                  >
                    <option value="" disabled={!c.settings[group].site}>
                      {c.settings[group].site
                        ? "统一模型"
                        : c.settings[group]?.keySet
                          ? "当前使用本机配置"
                          : "选择服务商"}
                    </option>
                    {providers.map((p) => (
                      <option value={p.id} key={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                </label>
                {group === "LLM" && (
                  <>
                    <p className="text-xs text-muted-foreground">
                      保存时发送两张合成图片验证识图能力，产生一次模型用量。
                    </p>
                    {c.settings.LLM.keySet &&
                      !c.profile.tested &&
                      !dirty("LLM") && (
                        <Button
                          onClick={() =>
                            run(async () => {
                              const profile = await api<Config["profile"]>(
                                "settings/LLM/test",
                                {},
                              );
                              update({ ...c, profile });
                              note("识图测试通过");
                            })
                          }
                        >
                          验证当前模型
                        </Button>
                      )}
                  </>
                )}
                {group === "RERANK" && (
                  <>
                    <p className="text-xs text-muted-foreground">
                      可选。对检索结果再次排序，超时保留原排序。
                    </p>
                    <label className="field">
                      重排协议
                      <select
                        className="border h-10 px-3 rounded-lg bg-background"
                        disabled={!current}
                        value={model.protocol ?? "auto"}
                        onChange={(e) => {
                          revise(group, { ...model, protocol: e.target.value });
                          note("");
                        }}
                      >
                        {rerankProtocols.map(([id, label]) => (
                          <option value={id} key={id}>
                            {label}
                          </option>
                        ))}
                      </select>
                    </label>
                  </>
                )}
                {!current && (
                  <Button variant="outline" onClick={() => select("providers")}>
                    <Plus />
                    管理服务商
                  </Button>
                )}
                <div className="field">
                  模型
                  {current ? (
                    <ModelPicker
                      value={model.model}
                      models={model.models ?? current.models}
                      onChange={(v) => {
                        revise(group, { ...model, model: v });
                        note("");
                      }}
                    />
                  ) : (
                    <span className="text-muted-foreground">
                      {model.model || "未选择"}
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap gap-2">
                    {current && detectButton(current)}
                    {group === "RERANK" &&
                      (current || c.settings.RERANK?.keySet) && (
                        <Button
                          variant="outline"
                          onClick={() =>
                            run(async () => {
                              await api(
                                "settings/RERANK/test",
                                !current
                                  ? {}
                                  : {
                                      provider: model.provider || undefined,
                                      model: model.model,
                                      protocol: model.protocol ?? "auto",
                                    },
                              );
                              note("重排服务测试通过");
                            })
                          }
                        >
                          测试重排连接
                        </Button>
                      )}
                  </div>
                  {c.settings[group]?.saved && (
                    <Button variant="ghost" onClick={remove}>
                      {c.settings[group].siteAvailable
                        ? "恢复统一模型"
                        : c.user
                          ? "解除绑定"
                          : "恢复默认"}
                    </Button>
                  )}
                </div>
              </>
            )}
            {tab === "profile" && (
              <>
                {fields.map((field) => (
                  <ProfileField
                    key={field[0]}
                    field={field}
                    values={values}
                    change={change}
                  />
                ))}
                <Button
                  variant="ghost"
                  className="text-destructive"
                  onClick={() => {
                    if (
                      confirm(
                        "清空个人资料并恢复默认助理名字？历史对话和长期记忆将保留。",
                      )
                    )
                      void saveProfile(true);
                  }}
                >
                  清空个人资料
                </Button>
                <div className="border-t pt-5">
                  <Button
                    variant="outline"
                    className="text-destructive hover:text-destructive"
                    onClick={() => {
                      fail("");
                      askReset(true);
                    }}
                  >
                    重置夸夸
                  </Button>
                </div>
                <Dialog
                  open={confirmReset}
                  onOpenChange={(v) => {
                    if (!working) askReset(v);
                  }}
                >
                  <DialogContent className="sm:max-w-sm">
                    <DialogTitle>重置夸夸？</DialogTitle>
                    <DialogDescription>
                      将永久删除所有对话、附件、记忆、个人资料、日程、待办、笔记、订阅和
                      Tavily 配置，重置夸夸的名字和沟通偏好。
                      {!c.user && "本机终端共用的助理资料也会删除。"}
                      此操作无法撤销。{c.user && "登录账号、"}
                      模型配置、服务商和模型密钥会保留。重置后将重新进入引导。
                    </DialogDescription>
                    {error && (
                      <p role="alert" className="text-destructive">
                        {error}
                      </p>
                    )}
                    <DialogFooter>
                      <Button
                        variant="outline"
                        disabled={working}
                        onClick={() => askReset(false)}
                      >
                        取消
                      </Button>
                      <Button
                        variant="destructive"
                        disabled={working}
                        onClick={() =>
                          void run(async () => {
                            await api("assistant/reset", { confirm: true });
                            location.replace("/");
                          })
                        }
                      >
                        确认重置
                      </Button>
                    </DialogFooter>
                  </DialogContent>
                </Dialog>
              </>
            )}
            {tab === "tavily" && (
              <>
                {searchKey && (
                  <Button variant="ghost" onClick={() => inputSearchKey("")}>
                    放弃更改
                  </Button>
                )}
                <label className="field">
                  Tavily API Key
                  <Input
                    type="password"
                    value={searchKey}
                    placeholder={searchOn ? "已启用，留空保留" : "tvly-…"}
                    onChange={(e) => inputSearchKey(e.target.value)}
                  />
                </label>
                <Button
                  onClick={() =>
                    run(async () => {
                      await api(
                        "tavily",
                        { key: searchKey, enabled: true },
                        "PUT",
                      );
                      setSearchOn(true);
                      inputSearchKey("");
                      note("连接成功，已启用");
                    })
                  }
                >
                  测试并启用
                </Button>
                {searchOn && (
                  <Button
                    variant="outline"
                    onClick={() =>
                      run(async () => {
                        if (confirm("停用联网搜索并移除已保存的密钥？")) {
                          await api("tavily", { enabled: false }, "PUT");
                          setSearchOn(false);
                          inputSearchKey("");
                        }
                      })
                    }
                  >
                    停用并移除密钥
                  </Button>
                )}
              </>
            )}
            {(subscriptionsVisited || tab === "subscriptions") && (
              <div hidden={tab !== "subscriptions"}>
                <Subscriptions
                  configured={c.profile.subscriptions}
                  done={() =>
                    update({
                      ...c,
                      profile: { ...c.profile, subscriptions: true },
                    })
                  }
                />
              </div>
            )}
            {tab === "worker" && (
              <div className="flex items-center justify-between">
                <label htmlFor="worker">
                  后台整理记忆
                  <div className="text-xs text-muted-foreground mt-2">
                    开启后会额外调用你的模型并产生费用。
                  </div>
                </label>
                <Switch
                  id="worker"
                  checked={worker}
                  onCheckedChange={(v) => {
                    enable(v);
                    note("");
                  }}
                />
              </div>
            )}
            {tab === "theme" && (
              <div className="flex flex-wrap gap-2">
                {[Sun, Moon, Monitor].map((Icon, i) => {
                  const t = (Object.keys(themes) as Theme[])[i];
                  return (
                    <Button
                      key={t}
                      aria-pressed={theme === t}
                      variant={theme === t ? "default" : "outline"}
                      onClick={() => setTheme(t)}
                    >
                      <Icon />
                      {themes[t]}
                    </Button>
                  );
                })}
              </div>
            )}
            {tab === "developer" && <Developer />}
            {tab === "account" && (
              <>
                <div className="break-all">{c.user?.email}</div>
                <Button
                  variant="outline"
                  onClick={() => {
                    if (!working)
                      void run(async () => {
                        await api("auth/logout", {});
                        location.replace("/login");
                      });
                  }}
                >
                  <LogOut />
                  退出登录
                </Button>
              </>
            )}
          </fieldset>
        </motion.div>
        <footer className="flex flex-wrap items-center gap-2 border-t px-6 py-4 min-h-16">
          {error && (
            <span className="text-destructive w-full text-sm" role="alert">
              {error}
            </span>
          )}
          {working ? (
            <LoaderCircle className="animate-spin size-4" />
          ) : (
            status && (
              <motion.span
                role="status"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                className="flex items-center gap-1 text-xs text-muted-foreground"
              >
                <Check size={14} />
                {status}
              </motion.span>
            )
          )}
          {unsaved && (
            <span className="text-amber-700 dark:text-amber-400 text-xs">
              有未保存的更改
            </span>
          )}
          {tab === "providers" &&
            draft?.id &&
            draft.id === c.catalog.bindings.LLM &&
            dirty(tab) && (
              <p className="text-xs text-muted-foreground">
                修改密钥、协议或对话地址会重新发送两张合成图片测试，产生模型用量。
              </p>
            )}
          {dirty(tab) && (
            <>
              <Button
                disabled={working}
                className="ml-auto"
                variant="outline"
                onClick={reset}
              >
                放弃更改
              </Button>
              <Button disabled={working} onClick={() => save()}>
                保存
              </Button>
            </>
          )}
        </footer>
      </section>
    </main>
  );
}
