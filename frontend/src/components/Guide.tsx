import { lazy, Suspense, useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  Eye,
  EyeOff,
  LoaderCircle,
  LogOut,
  Settings2,
} from "lucide-react";
import { api, message, type Config, type Group, type Profile } from "@/lib/api";
import type { Theme } from "@/lib/theme";
import { Avatar } from "./Avatar";
import { fields, ProfileField } from "./ProfileFields";
import { Input } from "./ui/input";
import {
  QIANWEN_EMBEDDING_DIM,
  QIANWEN_EMBEDDING_MODEL,
  QIANWEN_EMBEDDING_URL,
} from "./settings/data";
const Settings = lazy(() =>
  import("./settings/Settings").then((m) => ({ default: m.Settings })),
);
import { Button } from "./ui/button";

const titles = [
  "我该怎么称呼你？",
  "介绍一下自己吧",
  "你最近想实现什么？",
  "你喜欢我怎样与你交流？",
  "选择我的对话模型",
  "配置千问按量嵌入服务",
  "开启主动建议",
];
const groups: Group[] = ["LLM", "EMBEDDING", "INTENT"];

export function Guide({
  config: c,
  update,
  ...mode
}: {
  config: Config;
  update: (c: Config) => void;
  theme: Theme;
  setTheme: (t: Theme) => void;
}) {
  const [daily, setDaily] = useState(true);
  const { step, tested, embeddingTested } = c.profile;
  const [values, change] = useState(c.profile.fields);
  const [editing, edit] = useState(false);
  const [embedKey, setEmbedKey] = useState("");
  const [showEmbedKey, setShowEmbedKey] = useState(false);
  const [embedConfirm, setEmbedConfirm] = useState(
    c.profile.embeddingConfirmed,
  );
  const [error, fail] = useState("");
  const [busy, wait] = useState(false);
  const reduced = useReducedMotion();
  const group = groups[step - 6];
  const service = group && c.settings[group];
  const provider = c.catalog.providers.find(
    (p) => p.id === c.catalog.bindings[group],
  );
  const ready =
    group === "EMBEDDING"
      ? embeddingTested
      : Boolean(service && service.keySet);
  const needsTest = step === 6 && !tested;
  const needsEmbedVerify = step === 7 && !embeddingTested;
  const optional = step === 8;

  async function run(task: () => Promise<void>) {
    wait(true);
    fail("");
    try {
      await task();
    } catch (e) {
      fail(message(e));
    } finally {
      wait(false);
    }
  }
  function move(target: number) {
    void run(async () => {
      const profile = await api<Profile>(
        "profile",
        { step: target, fields: values, guided: true },
        "PUT",
      );
      change(profile.fields);
      update({ ...c, profile });
    });
  }
  function verifyEmbedding() {
    void run(async () => {
      const settings = await api<Config["settings"]>("settings/EMBEDDING", {
        key: embedKey,
        confirm: embedConfirm,
      });
      const profile = await api<Profile>("profile");
      setEmbedKey("");
      update({ ...c, settings, profile });
    });
  }
  function proceed() {
    if (step === 9 && !tested) {
      move(6);
      return;
    }
    if (step === 9 && !embeddingTested) {
      move(7);
      return;
    }
    if (needsEmbedVerify) {
      verifyEmbedding();
      return;
    }
    if (step === 9 || needsTest) {
      void run(async () => {
        const profile = await api<Profile>(
          needsTest ? "settings/LLM/test" : "onboarding/complete",
          { daily },
        );
        update({ ...c, profile });
      });
    } else move(step + 1);
  }
  return (
    <main className="min-h-dvh flex flex-col bg-[radial-gradient(ellipse_at_top,var(--hover),transparent_55%)]">
      <header className="grid grid-cols-[1fr_auto_1fr] items-center h-20 px-4 sm:px-9">
        <div>
          {step > 2 && (
            <Button
              variant="ghost"
              disabled={busy}
              aria-label="上一步"
              onClick={() => move(step - 1)}
            >
              <ArrowLeft />
            </Button>
          )}
        </div>
        <div
          className="flex gap-1.5 items-center"
          role="progressbar"
          aria-label="设置进度"
          aria-valuenow={step - 1}
          aria-valuemin={1}
          aria-valuemax={8}
        >
          {Array.from({ length: 8 }, (_, i) => (
            <span
              key={i}
              className={
                "rounded-full h-1.5 transition-all " +
                (i + 2 === step
                  ? "w-7 bg-primary"
                  : i + 2 < step
                    ? "w-1.5 bg-primary"
                    : "w-1.5 bg-foreground/15")
              }
            />
          ))}
        </div>
        {c.user && (
          <Button
            className="justify-self-end"
            size="icon"
            variant="ghost"
            aria-label="退出登录"
            title="退出登录"
            disabled={busy}
            onClick={() =>
              void run(async () => {
                await api("auth/logout", {});
                location.replace("/login");
              })
            }
          >
            <LogOut />
          </Button>
        )}
      </header>
      <form
        className="m-auto w-full max-w-lg px-6 pt-5 pb-20"
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy) proceed();
        }}
      >
        <Avatar
          className={
            "mx-auto rounded-full object-cover bg-indigo-50 dark:bg-indigo-950/45 shadow-xl shadow-indigo-500/10 ring-4 ring-background " +
            (step === 2 || step === 9 ? "size-32" : "size-20")
          }
          alt={values.assistantName}
        />
        <motion.fieldset
          key={step}
          disabled={busy}
          initial={reduced ? false : { opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          className="min-w-0 grid gap-6 mt-7"
        >
          <h1 className="text-center font-semibold text-2xl sm:text-3xl tracking-tight break-words leading-snug">
            {titles[step - 2] ?? "很高兴认识你，" + values.userName}
          </h1>
          {step <= 5 && (
            <ProfileField
              guide
              field={fields[step - 1]}
              values={values}
              change={change}
            />
          )}
          {step === 7 && (
            <div className="grid gap-4 rounded-2xl border bg-background p-5 text-left">
              <div className="text-xs text-muted-foreground space-y-1">
                <div>
                  固定模型：
                  <strong className="text-foreground">
                    {QIANWEN_EMBEDDING_MODEL}
                  </strong>{" "}
                  （{QIANWEN_EMBEDDING_DIM} 维）
                </div>
                <div className="truncate" title={QIANWEN_EMBEDDING_URL}>
                  北京按量端点：{QIANWEN_EMBEDDING_URL}
                </div>
                <div>
                  禁止使用 Token Plan 密钥和端点，仅填写按量 Embedding Key。
                </div>
              </div>
              <div className="field">
                <label htmlFor="guide-embed-key">千问按量 Embedding Key</label>
                <div className="relative">
                  <Input
                    id="guide-embed-key"
                    className="pr-10"
                    autoComplete="new-password"
                    type={showEmbedKey ? "text" : "password"}
                    placeholder={
                      c.settings.EMBEDDING?.keySet
                        ? "已配置，留空复用当前密钥"
                        : "请输入千问北京地域按量 Embedding Key"
                    }
                    value={embedKey}
                    onChange={(e) => {
                      setEmbedKey(e.target.value);
                      fail("");
                    }}
                  />
                  <button
                    type="button"
                    aria-label={showEmbedKey ? "隐藏密钥" : "显示密钥"}
                    onClick={() => setShowEmbedKey(!showEmbedKey)}
                    className="absolute right-3 top-2.5"
                  >
                    {showEmbedKey ? <EyeOff size={16} /> : <Eye size={16} />}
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
                  我已知晓并同意：验证和保存后自动后台补算会将旧笔记、历史消息、已发布日报与需重建的长期记忆正文发送给千问北京地域按量接口并产生按量费用。
                </span>
              </label>
              {embeddingTested && (
                <span
                  role="status"
                  className="inline-flex items-center gap-1 text-sm text-primary"
                >
                  <Check className="size-4" />
                  千问按量 Embedding 验证通过，已自动开启后台索引补建
                </span>
              )}
            </div>
          )}
          {service && step !== 7 && (
            <>
              <button
                type="button"
                className="flex items-center gap-3 text-left border rounded-2xl p-5 bg-background hover:bg-muted min-w-0"
                onClick={() => {
                  fail("");
                  edit(true);
                }}
              >
                <span className="flex-1 min-w-0">
                  {ready ? (
                    <>
                      <strong className="block truncate text-base">
                        {service.model}
                      </strong>
                      <span className="block truncate text-muted-foreground mt-1">
                        {provider?.name || service.url}
                      </span>
                    </>
                  ) : (
                    "配置" + ["对话模型", "嵌入模型", "意图识别模型"][step - 6]
                  )}
                </span>
                <Settings2 className="size-5 text-muted-foreground" />
              </button>
              <div className="text-center text-muted-foreground leading-6">
                {step === 6 ? (
                  tested ? (
                    <span
                      role="status"
                      className="inline-flex items-center gap-1 text-primary"
                    >
                      <Check className="size-4" />
                      连接成功
                    </span>
                  ) : (
                    "测试会发送两张合成图片，产生一次模型用量。"
                  )
                ) : (
                  "意图识别模型帮我在合适时引用后台整理的建议（可选）。"
                )}
              </div>
            </>
          )}
          {step === 9 && (
            <>
              <dl className="grid gap-4 rounded-2xl border bg-background p-5">
                {fields.slice(1).map(
                  ([key, label], i) =>
                    values[key] && (
                      <div key={key} className="flex gap-4 items-baseline">
                        <dt className="text-muted-foreground w-16 shrink-0">
                          {label}
                        </dt>
                        <dd className="flex-1 min-w-0 whitespace-pre-wrap break-words">
                          {values[key]}
                        </dd>
                        <Button
                          variant="link"
                          type="button"
                          className="h-auto p-0"
                          aria-label={"修改" + label}
                          onClick={() => move(i + 2)}
                        >
                          修改
                        </Button>
                      </div>
                    ),
                )}
              </dl>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={daily}
                  onChange={(e) => setDaily(e.target.checked)}
                />
                按资料自动订阅并发送每日摘要（会消耗模型额度）
              </label>
              <p className="text-center text-muted-foreground">
                每轮对话都会带上这些资料。开场问候和取名后的回复都会调用对话模型，产生用量。
              </p>
            </>
          )}
          {error && (
            <p role="alert" className="text-destructive text-center">
              {error}
            </p>
          )}
          <Button
            className="h-12 rounded-full text-base"
            type="submit"
            disabled={
              busy ||
              (needsTest && !ready) ||
              (needsEmbedVerify &&
                (!embedConfirm ||
                  (!embedKey.trim() && !c.settings.EMBEDDING?.keySet))) ||
              (step === 2 && !values.userName.trim())
            }
          >
            {busy ? <LoaderCircle className="animate-spin" /> : null}
            {step === 9
              ? tested && embeddingTested
                ? "开始聊天"
                : !tested
                  ? "返回测试对话模型"
                  : "返回配置嵌入密钥"
              : needsTest
                ? "测试连接"
                : needsEmbedVerify
                  ? "验证并保存"
                  : optional && !ready
                    ? "稍后开启"
                    : step >= 3 &&
                        step <= 5 &&
                        !values[fields[step - 1][0]].trim()
                      ? "跳过"
                      : "继续"}
            <ArrowRight />
          </Button>
        </motion.fieldset>
      </form>
      {editing && (
        <Suspense fallback={null}>
          <Settings
            {...mode}
            config={c}
            guided={group}
            initial={c.catalog.providers.length ? group : "providers"}
            update={update}
            close={() => edit(false)}
          />
        </Suspense>
      )}
    </main>
  );
}
