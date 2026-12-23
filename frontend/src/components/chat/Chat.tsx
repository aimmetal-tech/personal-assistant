import {
  useRef,
  useState,
  useEffect,
  useLayoutEffect,
  useCallback,
} from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { motion, AnimatePresence } from "motion/react";
import {
  ArrowDown,
  ArrowUp,
  CalendarDays,
  ChevronDown,
  ClipboardList,
  FileText,
  History,
  Menu,
  PanelLeft,
  Settings as Gear,
  Sun,
  Moon,
  UserRound,
  X,
} from "lucide-react";
import { NameChoices } from "./NameChoices";
import portrait from "../../kuakua.jpg";
import { Button } from "../ui/button";
import { api, message, ApiError, type Config } from "@/lib/api";
import type { Tab } from "../settings/Settings";
import type { Theme } from "@/lib/theme";
import { cn } from "@/lib/utils";
type Turn = {
  seq: number;
  day: string;
  request: string;
  reply: string | null;
  status: string;
};
type Page = {
  turns: Turn[];
  pending?: boolean;
  next_before?: number | null;
  next_after?: number | null;
};
type Day = { seq: number; day: string; title: string };
type Dates = { days: Day[]; next_before: string | null };
const shortcuts = [
  { icon: CalendarDays, label: "今日日程", text: "查看我今天的日程" },
  { icon: ClipboardList, label: "待办事项", text: "列出我的待办事项" },
  { icon: FileText, label: "查找笔记", text: "帮我查找笔记：" },
];
function TypingBubble() {
  return (
    <span
      role="status"
      aria-label="正在输入"
      className="inline-flex items-center justify-center gap-1.5 h-9 px-4 rounded-2xl rounded-tl-sm bg-muted text-muted-foreground align-middle"
    >
      {[0, 1, 2].map((i) => (
        <span
          aria-hidden="true"
          key={i}
          className="size-1.5 rounded-full bg-current motion-safe:animate-bounce"
          style={{ animationDelay: i * 150 + "ms" }}
        />
      ))}
    </span>
  );
}
function Welcome() {
  return (
    <div className="text-center mt-auto pb-7">
      <svg
        className="mx-auto w-48 mb-4"
        viewBox="0 0 220 118"
        fill="none"
        aria-hidden="true"
      >
        <circle cx="122" cy="57" r="50" fill="var(--hover)" />
        <path
          d="M8 95C42 105 69 69 47 64 22 58 45 128 97 75"
          stroke="#929bea"
          strokeWidth="2"
          strokeDasharray="4 6"
          strokeLinecap="round"
        />
        <g stroke="#4957ce" strokeWidth="2.2" strokeLinejoin="round">
          <path d="m63 52 107-35-33 83-25-22-18 13-4-26Z" fill="#aab4ff" />
          <path d="M63 52 170 17 90 65Z" fill="white" />
          <path d="m94 91 8-21 68-53-58 61Z" fill="#5361e7" />
          <path d="m102 70 68-53-33 83Z" fill="#e6ebff" />
        </g>
        <path
          d="M68 15q1 12 12 13-11 1-12 13-1-12-12-13 11-1 12-13M183 65q1 8 9 9-8 1-9 9-1-8-9-9 8-1 9-9"
          fill="#f5b847"
        />
        <circle cx="194" cy="46" r="3" fill="#97a3fa" />
      </svg>
      <h1 className="text-[26px] sm:text-[32px] font-semibold tracking-tight">
        今天想做些什么？
      </h1>
    </div>
  );
}
function Archive({
  dates,
  more,
  jump,
  active,
}: {
  dates: Dates;
  more: () => void;
  jump: (seq: number) => void;
  active: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const list = useVirtualizer({
    count: dates.days.length,
    getScrollElement: () => ref.current,
    estimateSize: () => 68,
    getItemKey: (i) => dates.days[i].day,
  });
  return (
    <div
      ref={ref}
      className="flex-1 overflow-y-auto px-3"
      aria-label="历史记录"
      onScroll={(e) => {
        const el = e.currentTarget;
        if (el.scrollHeight - el.scrollTop - el.clientHeight < 100) more();
      }}
    >
      <div className="relative" style={{ height: list.getTotalSize() }}>
        {list.getVirtualItems().map((item) => {
          const d = dates.days[item.index];
          return (
            <button
              key={item.key}
              className={cn(
                "absolute inset-x-0 top-0 text-left px-3 py-2.5 rounded-xl hover:bg-accent",
                active === d.day && "bg-accent",
              )}
              style={{ transform: "translateY(" + item.start + "px)" }}
              onClick={() => jump(d.seq)}
            >
              <time className="text-xs text-muted-foreground">{d.day}</time>
              <div className="truncate mt-1">{d.title}</div>
            </button>
          );
        })}
      </div>
      {!dates.days.length && (
        <div className="p-3 text-muted-foreground text-sm">暂无历史记录</div>
      )}
    </div>
  );
}
export function Chat({
  config,
  setProfile,
  open,
  setTheme,
}: {
  config: Config;
  setProfile: (p: Config["profile"]) => void;
  open: (tab: Tab) => void;
  setTheme: (t: Theme) => void;
}) {
  const [sidebar, toggle] = useState(() => innerWidth >= 768);
  const [page, setPage] = useState<Page>({ turns: [] });
  const [dates, setDates] = useState<Dates>({ days: [], next_before: null });
  const [text, type] = useState(""),
    [sending, send] = useState(false),
    [ready, init] = useState(false);
  const [notice, notify] = useState(""),
    [away, detach] = useState(false);
  const [greetError, failedGreeting] = useState("");
  const [skipGreeting, setSkipGreeting] = useState(false);
  const greeting = config.profile.greeting;
  useEffect(() => {
    if (!greeting || greetError) return;
    let active = true;
    api<Config["profile"]>("onboarding/greeting", { skip: skipGreeting })
      .then((p) => {
        if (active) setProfile(p);
      })
      .catch((e) => {
        if (active) failedGreeting(message(e));
      });
    return () => {
      active = false;
    };
  }, [greeting, greetError, setProfile, skipGreeting]);
  const [pending, echo] = useState("");
  const input = useRef<HTMLTextAreaElement>(null),
    scroller = useRef<HTMLDivElement>(null);
  const retry = useRef<{ text: string; request_id: string } | null>(null);
  const ticket = useRef(0),
    loading = useRef(false),
    dateTicket = useRef(0),
    dateBusy = useRef(false);
  const target = useRef<number | null>(null);
  const { turns } = page;
  const list = useVirtualizer({
    count: turns.length + (pending ? 1 : 0),
    getScrollElement: () => scroller.current,
    estimateSize: () => 180,
    overscan: 4,
    getItemKey: (i) => turns[i]?.seq ?? "pending",
    anchorTo: "end",
  });
  const relative = useRef(0);
  const latest = useCallback(
    async (anchor?: number, preserve = false) => {
      let offset = 0;
      if (preserve) {
        const position = list.scrollOffset ?? 0;
        const row = list.getVirtualItems().find((v) => v.end > position);
        if (
          row &&
          typeof row.key === "number" &&
          (page.next_after || !list.isAtEnd(90))
        ) {
          anchor = row.key;
          offset = position - row.start;
        }
      }
      const id = ++ticket.current;
      loading.current = true;
      try {
        const result = await api<Page>(
          "history" + (anchor ? "?anchor=" + anchor : ""),
        );
        if (ticket.current !== id) return;
        relative.current = offset;
        target.current = anchor ?? -1;
        setPage(result);
        init(true);
        // A reload can read the old profile while the naming reply is still being generated.
        if (
          (!ready || page.pending) &&
          !result.pending &&
          result.turns.at(-2)?.request === ""
        ) {
          const profile = await api<Config["profile"]>("profile");
          if (ticket.current === id) setProfile(profile);
        }
      } catch (e) {
        notify(message(e));
      } finally {
        if (ticket.current === id) loading.current = false;
      }
    },
    [list, page.next_after, ready, page.pending, setProfile],
  );
  const archive = useCallback(async (before?: string | null) => {
    if (before && dateBusy.current) return;
    const id = ++dateTicket.current;
    dateBusy.current = true;
    try {
      const r = await api<Dates>(
        "history/dates" + (before ? "?before=" + before : ""),
      );
      if (id === dateTicket.current)
        setDates((d) => (before ? { ...r, days: [...d.days, ...r.days] } : r));
    } catch (e) {
      notify(message(e));
    } finally {
      if (id === dateTicket.current) dateBusy.current = false;
    }
  }, []);
  useEffect(() => {
    if (!ready && !greeting) {
      void latest();
      void archive();
    }
  }, [latest, archive, ready, greeting]);
  useEffect(() => {
    if (greeting) return;
    const refresh = () => {
      if (!sending && !loading.current) {
        void latest(undefined, true);
        void archive();
      }
    };
    const timer =
      (page.pending || turns.some((t) => t.status === "running")) && !sending
        ? setInterval(refresh, 1500)
        : undefined;
    window.addEventListener("focus", refresh);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [page.pending, turns, sending, away, latest, archive, greeting]);
  useLayoutEffect(() => {
    if (pending || target.current === -1) {
      list.scrollToEnd();
      detach(false);
    } else if (target.current !== null) {
      const i = turns.findIndex((t) => t.seq === target.current);
      const offset = relative.current;
      list.scrollToIndex(Math.max(0, i), {
        align: "start",
        onSettled: () => {
          if (i >= 0 && offset > 0) list.scrollBy(offset);
        },
      });
      detach(true);
    }
    target.current = null;
  }, [page, list, pending, turns]);
  async function extend(back: boolean) {
    const cursor = back ? page.next_before : page.next_after;
    if (!cursor || loading.current || sending) return;
    const id = ++ticket.current;
    loading.current = true;
    try {
      const r = await api<Page>(
        "history?" + (back ? "before" : "after") + "=" + cursor,
      );
      if (ticket.current === id)
        setPage((prev) =>
          back
            ? {
                ...prev,
                next_before: r.next_before,
                turns: [...r.turns, ...prev.turns],
              }
            : {
                ...prev,
                next_after: r.next_after,
                turns: [...prev.turns, ...r.turns],
              },
        );
    } catch (e) {
      notify(message(e));
    } finally {
      if (ticket.current === id) loading.current = false;
    }
  }
  async function submit(choice?: string) {
    const value = choice ?? text.trim();
    const invitation =
      !page.next_after && turns.at(-1)?.request === ""
        ? turns.at(-1)
        : undefined;
    if (!value || sending || !ready || page.pending) return;
    if (!config.settings.LLM.keySet) {
      open(config.catalog.providers.length ? "LLM" : "providers");
      return;
    }
    send(true);
    notify("");
    if (!choice) type("");
    ++ticket.current;
    const data =
      retry.current?.text === value
        ? retry.current
        : { text: value, request_id: crypto.randomUUID() };
    if (page.next_after) await latest();
    echo(value);
    try {
      const answer = await api<{
        forgotten?: boolean;
        profile?: Config["profile"];
      }>("chat", choice ? { ...data, naming: invitation?.seq } : data);
      if (answer.profile) setProfile(answer.profile);
      if (answer.forgotten) {
        setPage({ turns: [] });
        notify("已处理遗忘请求");
      }
      retry.current = null;
    } catch (e) {
      retry.current =
        e instanceof TypeError || (e instanceof ApiError && e.pending)
          ? data
          : null;
      notify(message(e));
      if (!choice) type((old) => old || value);
    } finally {
      await latest(undefined, true);
      echo("");
      send(false);
      void archive();
      input.current?.focus();
    }
  }
  function mobileClose() {
    if (innerWidth < 768) toggle(false);
  }
  const items = list.getVirtualItems();
  const active =
    turns[items.find((i) => i.end > (list.scrollOffset ?? 0))?.index ?? 0]?.day;
  const empty = !turns.length && !pending;
  const llm = config.settings.LLM;
  const name = config.profile.fields.assistantName;
  return (
    <div className="flex h-dvh overflow-hidden">
      <AnimatePresence>
        {sidebar && (
          <motion.div
            initial={{ opacity: 0, x: -12 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x: -12 }}
            className="absolute md:relative z-30 h-full shrink-0"
          >
            <button
              className="fixed inset-0 bg-black/30 md:hidden"
              aria-label="关闭侧栏"
              onClick={() => toggle(false)}
            />
            <aside className="relative w-[264px] bg-muted border-r h-full flex flex-col">
              <div className="flex items-center justify-between p-5">
                <div className="flex items-center gap-2 text-xl font-semibold">
                  <img
                    src={portrait}
                    className="size-9 rounded-full object-cover"
                    alt=""
                  />
                  <span className="max-w-36 truncate">{name}</span>
                </div>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="收起侧栏"
                  onClick={() => toggle(false)}
                >
                  <PanelLeft />
                </Button>
              </div>
              <div className="flex items-center gap-2 px-6 mt-3 mb-2 text-muted-foreground text-xs">
                <History size={15} />
                历史记录
              </div>
              <Archive
                active={active}
                dates={dates}
                more={() => dates.next_before && archive(dates.next_before)}
                jump={(n) => {
                  if (!sending) {
                    mobileClose();
                    void latest(n);
                  }
                }}
              />
              <div className="border-t p-3 space-y-1">
                <Button
                  variant="ghost"
                  className="w-full justify-start"
                  onClick={() => {
                    mobileClose();
                    open("providers");
                  }}
                >
                  <Gear />
                  设置
                </Button>
                <button
                  className="flex gap-2.5 w-full items-center text-left p-2 hover:bg-accent rounded-xl"
                  onClick={() => {
                    mobileClose();
                    open(config.user ? "account" : "theme");
                  }}
                >
                  <span className="grid place-items-center rounded-full size-8 bg-accent shrink-0">
                    <UserRound size={16} />
                  </span>
                  <span className="truncate">
                    {config.user?.email || "本机模式"}
                  </span>
                </button>
              </div>
            </aside>
          </motion.div>
        )}
      </AnimatePresence>
      <main className="relative flex flex-col flex-1 min-w-0">
        <header className="flex items-center gap-2 px-4 sm:px-7 h-16 shrink-0">
          {!sidebar && (
            <Button
              variant="ghost"
              size="icon"
              aria-label="打开侧栏"
              onClick={() => toggle(true)}
            >
              <Menu />
            </Button>
          )}
          <span className="font-semibold text-base truncate">{name}</span>
          <Button
            className="ml-auto"
            variant="ghost"
            size="icon"
            aria-label="切换主题"
            onClick={() =>
              setTheme(
                document.documentElement.classList.contains("dark")
                  ? "light"
                  : "dark",
              )
            }
          >
            <Sun className="dark:hidden" />
            <Moon className="hidden dark:block" />
          </Button>
        </header>
        <div
          ref={scroller}
          aria-label="对话记录"
          role="log"
          className={cn("overflow-y-auto min-h-0", empty ? "h-0" : "flex-1")}
          onScroll={(e) => {
            const el = e.currentTarget,
              remaining = el.scrollHeight - el.scrollTop - el.clientHeight;
            detach(!!page.next_after || remaining > 90);
            if (el.scrollTop < 120) void extend(true);
            else if (remaining < 120) void extend(false);
          }}
        >
          <div
            style={{ height: list.getTotalSize() }}
            className="max-w-3xl mx-auto relative"
          >
            {items.map(({ index, key, start }) => {
              const t = turns[index];
              return (
                <article
                  key={key}
                  ref={list.measureElement}
                  data-index={index}
                  data-seq={t?.seq}
                  className="absolute inset-x-0 top-0 px-5 pb-7"
                  style={{ transform: "translateY(" + start + "px)" }}
                >
                  {t && turns[index - 1]?.day !== t.day && (
                    <div className="text-center mb-6 text-xs text-muted-foreground">
                      {t.day}
                    </div>
                  )}
                  {(t?.request ?? pending) && (
                    <motion.div
                      initial={t ? false : { opacity: 0, y: 5 }}
                      animate={{ opacity: 1, y: 0 }}
                      className="ml-auto w-fit max-w-[85%] rounded-[20px] rounded-br-md bg-accent px-5 py-3 whitespace-pre-wrap break-words leading-7 text-[15px]"
                    >
                      {t?.request ?? pending}
                    </motion.div>
                  )}
                  {(!t || t.reply || t.status === "running") && (
                    <div className="flex gap-3 mt-6">
                      <div>
                        <img
                          src={portrait}
                          alt={name}
                          className="size-8 shrink-0 object-cover rounded-full"
                        />
                      </div>
                      <div className="text-[15px] leading-7 whitespace-pre-wrap break-words min-w-0">
                        {t?.reply || <TypingBubble />}
                        {t?.request === "" &&
                          index === turns.length - 1 &&
                          !page.next_after &&
                          !sending &&
                          !page.pending && (
                            <NameChoices
                              name={name}
                              choose={(v) => void submit(v)}
                            />
                          )}
                      </div>
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        </div>
        <div
          className={cn(
            "w-full max-w-3xl mx-auto px-4 pb-6 relative",
            empty && "my-auto overflow-y-auto pt-3 sm:pb-24",
          )}
        >
          {greeting && (
            <div
              role="status"
              className="flex flex-wrap items-center gap-3 mb-5"
            >
              <img
                src={portrait}
                alt=""
                className="rounded-full object-cover size-9"
              />
              {greetError ? (
                <>
                  {greetError}
                  <Button variant="outline" onClick={() => failedGreeting("")}>
                    重试
                  </Button>
                  <Button
                    variant="outline"
                    onClick={() => {
                      setSkipGreeting(true);
                      failedGreeting("");
                    }}
                  >
                    跳过问候
                  </Button>
                </>
              ) : (
                <TypingBubble />
              )}
            </div>
          )}
          {empty && ready && !page.pending && <Welcome />}
          {page.pending &&
            !sending &&
            !turns.some((t) => t.status === "running") && (
              <div className="flex items-center gap-3 mb-5">
                <img
                  src={portrait}
                  alt=""
                  className="size-8 rounded-full object-cover"
                />
                <TypingBubble />
              </div>
            )}
          {away && !empty && !sending && (
            <Button
              variant="outline"
              className="absolute left-1/2 -translate-x-1/2 -top-12 rounded-full bg-background shadow"
              onClick={() => latest()}
            >
              <ArrowDown />
              回到最新
            </Button>
          )}
          {notice && (
            <div
              role="alert"
              className="mb-2 text-sm text-muted-foreground flex items-center gap-2"
            >
              {notice}
              <button aria-label="关闭提示" onClick={() => notify("")}>
                <X size={14} />
              </button>
            </div>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void submit();
            }}
            className="rounded-[24px] border bg-background p-3 shadow-[0_6px_30px_rgba(33,44,92,.07)] focus-within:border-indigo-400/70"
          >
            <textarea
              aria-label="消息"
              placeholder={"给" + name + "发消息…"}
              ref={input}
              rows={2}
              className="w-full resize-none outline-none p-2 field-sizing-content max-h-40 text-base leading-6"
              value={text}
              onChange={(e) => type(e.target.value)}
              onKeyDown={(e) => {
                if (
                  e.key === "Enter" &&
                  !e.shiftKey &&
                  !e.nativeEvent.isComposing
                ) {
                  e.preventDefault();
                  void submit();
                }
              }}
            />
            <div className="flex items-center justify-between">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="max-w-[80%] text-muted-foreground"
                onClick={() => open("LLM")}
              >
                <span className="truncate">{llm.model || "配置大模型"}</span>
                <ChevronDown />
              </Button>
              <Button
                type="submit"
                size="icon"
                aria-label="发送"
                disabled={!ready || sending || page.pending || !text.trim()}
                className="rounded-full size-10"
              >
                <ArrowUp className="size-5" />
              </Button>
            </div>
          </form>
          {empty && (
            <div className="flex flex-wrap gap-2 sm:gap-3 mt-5 justify-center">
              {shortcuts.map((s) => (
                <Button
                  key={s.label}
                  size="sm"
                  variant="outline"
                  className="rounded-full text-muted-foreground font-normal"
                  onClick={() => {
                    type(s.text);
                    input.current?.focus();
                  }}
                >
                  <s.icon />
                  {s.label}
                </Button>
              ))}
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
