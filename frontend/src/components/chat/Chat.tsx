import {
  useRef,
  useState,
  useEffect,
  useLayoutEffect,
  useCallback,
} from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { motion, useReducedMotion } from "motion/react";
import {
  ArrowDown,
  ArrowUp,
  CalendarDays,
  ChevronDown,
  ClipboardList,
  FileText,
  History,
  Plus,
  Ellipsis,
  Trash2,
  LoaderCircle,
  MessagesSquare,
  MessageSquare,
  Menu,
  PanelLeft,
  Settings as Gear,
  Sun,
  Moon,
  UserRound,
  X,
} from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "../ui/dialog";
import { Popover, PopoverTrigger, PopoverContent } from "../ui/popover";
import { Reply } from "./Reply";
import { NameChoices } from "./NameChoices";
import { Avatar } from "../Avatar";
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
type Props = {
  config: Config;
  setProfile: (p: Config["profile"]) => void;
  open: (tab: Tab) => void;
  setTheme: (t: Theme) => void;
};
type Conversation = {
  id: string;
  title: string;
  pending: boolean;
  titling: boolean;
};
type Retry = { text: string; request_id: string };
type Saved = {
  retry?: Retry | null;
  draft: string;
  anchor?: number;
  offset: number;
};
const main = { id: "main", title: "主对话", pending: false, titling: false };
type Action = { kind: "rename" | "delete" | "clear"; row: Conversation };
export function Chat(props: Props) {
  const [rows, setRows] = useState([main]);
  const [current, select] = useState("main");
  const [running, setRunning] = useState<string[]>([]);
  const [version, reset] = useState(0);
  const [sidebar, toggle] = useState(() => innerWidth >= 768);
  const [saved, setSaved] = useState<Record<string, Saved>>({});
  const discarded = useRef(new Set<string>());
  const [error, fail] = useState("");
  const seq = useRef(0);
  const refresh = useCallback(async () => {
    const n = ++seq.current;
    try {
      const result = await api<Conversation[]>("conversations");
      if (n === seq.current) {
        setRows(result);
        select((id) => (result.some((r) => r.id === id) ? id : "main"));
      }
    } catch (e) {
      fail(message(e));
    }
  }, []);
  useEffect(() => {
    void refresh();
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [refresh]);
  const polling =
    running.length > 0 || rows.some((r) => r.pending || r.titling);
  useEffect(() => {
    if (polling) {
      const timer = setInterval(refresh, 1500);
      return () => clearInterval(timer);
    }
  }, [polling, refresh]);
  const [action, setAction] = useState<Action | null>(null);
  const [menu, showMenu] = useState("");
  const [title, setTitle] = useState("");
  const [working, work] = useState(false);
  function change(id: string) {
    select(id);
    if (innerWidth < 768) toggle(false);
  }
  async function create() {
    work(true);
    try {
      const { id } = await api<{ id: string }>("conversations", {});
      ++seq.current;
      setRows((old) => [
        main,
        { ...main, id, title: "新旁聊" },
        ...old.slice(1),
      ]);
      change(id);
    } catch (e) {
      fail(message(e));
    } finally {
      work(false);
    }
  }
  async function confirm() {
    if (!action) return;
    work(true);
    const { kind, row } = action;
    try {
      const path = "conversations/" + row.id;
      if (kind === "rename") await api(path, { title }, "PATCH");
      else {
        await api(
          path + (kind === "clear" ? "/history" : ""),
          undefined,
          "DELETE",
        );
        if (current === row.id) discarded.current.add(row.id);
        setSaved((old) => {
          const copy = { ...old };
          delete copy[row.id];
          return copy;
        });
        if (kind === "clear") reset((v) => v + 1);
        else if (current === row.id) change("main");
      }
      setAction(null);
      await refresh();
    } catch (e) {
      fail(message(e));
    } finally {
      work(false);
    }
  }
  function item(row: Conversation) {
    const primary = row.id === "main";
    const busy = row.pending || running.includes(row.id);
    return (
      <div
        key={row.id}
        className={cn(
          "flex items-center rounded-xl hover:bg-accent",
          current === row.id && "bg-accent",
        )}
      >
        <button
          aria-current={current === row.id ? "page" : undefined}
          className="flex flex-1 min-w-0 gap-2.5 items-center px-3 py-3 text-sm"
          onClick={() => change(row.id)}
        >
          {primary ? (
            <MessagesSquare size={17} />
          ) : (
            <MessageSquare size={16} className="shrink-0" />
          )}
          <span className="truncate">{row.title}</span>
          {busy && (
            <LoaderCircle
              aria-label="生成中"
              className="ml-auto size-4 animate-spin shrink-0"
            />
          )}
        </button>
        {!primary && (
          <Popover
            open={menu === row.id}
            onOpenChange={(v) => showMenu(v ? row.id : "")}
          >
            <PopoverTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                aria-label={"管理" + row.title}
              >
                <Ellipsis />
              </Button>
            </PopoverTrigger>
            <PopoverContent className="w-36 p-1">
              <Button
                variant="ghost"
                className="w-full"
                onClick={() => {
                  showMenu("");
                  setTitle(row.title);
                  setAction({ kind: "rename", row });
                }}
              >
                重命名
              </Button>
              <Button
                disabled={busy}
                variant="ghost"
                className="w-full text-destructive"
                onClick={() => {
                  showMenu("");
                  setAction({ kind: "delete", row });
                }}
              >
                删除旁聊
              </Button>
            </PopoverContent>
          </Popover>
        )}
      </div>
    );
  }
  const navigation = (
    <nav className="px-3 flex flex-col flex-1 min-h-0" aria-label="对话导航">
      {item(rows[0])}
      <div className="flex justify-between items-center mt-5 mb-1 pl-3 text-sm text-muted-foreground">
        旁聊
        <Button
          disabled={working || props.config.profile.greeting}
          variant="ghost"
          size="icon"
          aria-label="新建旁聊"
          onClick={create}
        >
          <Plus />
        </Button>
      </div>
      <div className="overflow-y-auto">{rows.slice(1).map(item)}</div>
    </nav>
  );
  return (
    <>
      {rows
        .filter((r) => r.id === current || running.includes(r.id))
        .map((row) => (
          <div
            key={row.id + (row.id === "main" ? version : "")}
            hidden={row.id !== current}
          >
            <Pane
              {...props}
              row={row}
              activePane={row.id === current}
              sidebar={sidebar}
              toggle={toggle}
              navigation={navigation}
              saved={saved[row.id]}
              save={(v) => {
                if (!discarded.current.delete(row.id))
                  setSaved((prev) => ({ ...prev, [row.id]: v }));
              }}
              onClear={() => setAction({ kind: "clear", row })}
              onSend={(start) => {
                setRunning((prev) =>
                  start
                    ? [...prev, row.id]
                    : prev.filter((id) => id !== row.id),
                );
                if (!start) void refresh();
              }}
            />
          </div>
        ))}
      {error && !action && (
        <button
          className="fixed z-50 top-3 left-1/2 bg-background p-3 text-destructive"
          role="alert"
          onClick={() => fail("")}
        >
          {error} ×
        </button>
      )}
      <Dialog
        open={!!action}
        onOpenChange={(v) => {
          if (!v && !working) {
            setAction(null);
            fail("");
          }
        }}
      >
        <DialogContent className="sm:max-w-sm">
          <DialogTitle>
            {action?.kind === "rename"
              ? "重命名旁聊"
              : action?.kind === "clear"
                ? "清空主对话的聊天记录？"
                : "删除旁聊？"}
          </DialogTitle>
          {action?.kind === "rename" ? (
            <>
              <DialogDescription className="sr-only">
                修改旁聊标题
              </DialogDescription>
              <input
                className="border rounded-xl px-3 py-2"
                aria-label="旁聊标题"
                value={title}
                maxLength={64}
                onChange={(e) => setTitle(e.target.value)}
              />
            </>
          ) : (
            <DialogDescription className="break-words">
              {action?.kind === "clear"
                ? "所有主对话消息将被永久删除，且无法恢复。旁聊、个人记忆、个人资料、日程、待办和笔记将保留。"
                : "「" +
                  action?.row.title +
                  "」的聊天记录将永久删除，无法恢复。已形成的记忆将保留。"}
            </DialogDescription>
          )}
          {error && (
            <p role="alert" className="text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button
              variant="outline"
              disabled={working}
              onClick={() => {
                setAction(null);
                fail("");
              }}
            >
              取消
            </Button>
            <Button
              variant={action?.kind === "rename" ? "default" : "destructive"}
              disabled={working || (action?.kind === "rename" && !title.trim())}
              onClick={confirm}
            >
              {action?.kind === "rename"
                ? "保存"
                : action?.kind === "clear"
                  ? "清空记录"
                  : "确认删除"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
function Pane({
  config,
  setProfile,
  open,
  setTheme,
  row,
  activePane,
  sidebar,
  toggle,
  navigation,
  saved,
  save,
  onClear,
  onSend,
}: Props & {
  row: Conversation;
  activePane: boolean;
  sidebar: boolean;
  toggle: (v: boolean) => void;
  navigation: React.ReactNode;
  saved?: Saved;
  save: (v: Saved) => void;
  onClear: () => void;
  onSend: (start: boolean) => void;
}) {
  const [details, show] = useState(false);
  const cid = row.id;
  const query = cid === "main" ? "" : "?conversation_id=" + cid;
  const initial = useRef(saved);
  const [page, setPage] = useState<Page>({ turns: [] });
  const [dates, setDates] = useState<Dates>({ days: [], next_before: null });
  const [text, type] = useState(saved?.draft ?? ""),
    [sending, send] = useState(false),
    [ready, init] = useState(false);
  const [notice, notify] = useState(""),
    [away, detach] = useState(false);
  const [greetError, failedGreeting] = useState("");
  const [skipGreeting, setSkipGreeting] = useState(false);
  const greeting = cid === "main" && config.profile.greeting;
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
  const reduced = useReducedMotion();
  const slide = {
    duration: reduced ? 0 : 0.26,
    ease: [0.32, 0.72, 0, 1] as const,
  };
  const [reveal, setReveal] = useState<number>();
  const greeted = useRef(greeting);
  const last = page.turns.at(-1);
  const input = useRef<HTMLTextAreaElement>(null),
    scroller = useRef<HTMLDivElement>(null);
  const retry = useRef<Retry | null>(saved?.retry ?? null);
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
    async (anchor?: number, preserve = false, sent = false) => {
      let offset = !ready ? (initial.current?.offset ?? 0) : 0;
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
          "history" +
            query +
            (anchor ? (query ? "&" : "?") + "anchor=" + anchor : ""),
        );
        if (ticket.current !== id) return;
        relative.current = offset;
        target.current = anchor ?? -1;
        const tail = result.turns.at(-1);
        if (
          !anchor &&
          tail?.reply &&
          activePane &&
          ((greeted.current && tail.request === "") ||
            (tail.seq === last?.seq && last.status === "running") ||
            ((sent || page.pending) && tail.seq !== last?.seq))
        ) {
          setReveal(tail.seq);
        }
        greeted.current = false;
        if (sent) echo("");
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
    [
      query,
      list,
      page.next_after,
      ready,
      page.pending,
      setProfile,
      last,
      activePane,
    ],
  );
  const archive = useCallback(
    async (before?: string | null) => {
      if (before && dateBusy.current) return;
      const id = ++dateTicket.current;
      dateBusy.current = true;
      try {
        const r = await api<Dates>(
          "history/dates" +
            query +
            (before ? (query ? "&" : "?") + "before=" + before : ""),
        );
        if (id === dateTicket.current)
          setDates((d) =>
            before ? { ...r, days: [...d.days, ...r.days] } : r,
          );
      } catch (e) {
        notify(message(e));
      } finally {
        if (id === dateTicket.current) dateBusy.current = false;
      }
    },
    [query],
  );
  useEffect(() => {
    if (!ready && !greeting) {
      void latest(initial.current?.anchor);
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
        "history" +
          (query ? query + "&" : "?") +
          (back ? "before" : "after") +
          "=" +
          cursor,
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
    onSend(true);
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
      }>("chat", {
        ...data,
        conversation_id: cid,
        ...(choice ? { naming: invitation?.seq } : {}),
      });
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
      await latest(undefined, true, true);
      echo("");
      send(false);
      onSend(false);
      void archive();
      input.current?.focus();
    }
  }
  function mobileClose() {
    if (innerWidth < 768) toggle(false);
  }
  useEffect(() => {
    if (reveal === undefined) return;
    const timer = setTimeout(() => setReveal(undefined), 480);
    return () => clearTimeout(timer);
  }, [reveal]);
  const items = list.getVirtualItems();
  const active =
    turns[items.find((i) => i.end > (list.scrollOffset ?? 0))?.index ?? 0]?.day;
  const snapshot = useRef<Saved>({ draft: "", offset: 0 });
  useLayoutEffect(() => {
    const pos = list.scrollOffset ?? 0;
    const first = list.getVirtualItems().find((i) => i.end > pos);
    snapshot.current = {
      retry: retry.current,
      draft: text,
      anchor: away && first ? turns[first.index]?.seq : undefined,
      offset: away && first ? pos - first.start : 0,
    };
  });
  const persist = useRef(save);
  useLayoutEffect(() => () => persist.current(snapshot.current), []);
  const empty = !turns.length && !pending;
  const llm = config.settings.LLM;
  const name = config.profile.fields.assistantName;
  return (
    <div className="flex h-dvh overflow-hidden">
      <motion.div
        initial={false}
        animate={{ width: sidebar ? 264 : 0 }}
        transition={slide}
        aria-hidden={!sidebar}
        className="absolute md:relative z-30 h-full shrink-0 overflow-clip"
      >
        <motion.button
          initial={false}
          animate={{ opacity: sidebar ? 1 : 0 }}
          transition={slide}
          disabled={!sidebar}
          className="fixed inset-0 bg-black/30 md:hidden disabled:pointer-events-none"
          aria-label="关闭侧栏"
          onClick={() => toggle(false)}
        />
        <aside
          inert={!sidebar}
          className="absolute right-0 inset-y-0 w-[264px] bg-muted border-r flex flex-col"
        >
          <div className="flex items-center justify-between p-5">
            <div className="flex items-center gap-2 text-xl font-semibold">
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
          {activePane && navigation}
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
      <main className="relative flex flex-col flex-1 min-w-0">
        <header className="relative grid grid-cols-2 items-center px-3 sm:px-7 h-20 shrink-0">
          <div className="flex items-center min-w-0 pr-10 sm:pr-12">
            <motion.div
              aria-hidden={sidebar}
              className="shrink-0 overflow-clip"
              initial={false}
              animate={{ width: sidebar ? 0 : 44, opacity: sidebar ? 0 : 1 }}
              transition={slide}
            >
              <Button
                variant="ghost"
                size="icon"
                disabled={sidebar}
                aria-label="打开侧栏"
                onClick={() => toggle(true)}
              >
                <Menu />
              </Button>
            </motion.div>
            <span
              className="font-semibold text-base truncate"
              title={row.title}
            >
              {row.title}
            </span>
          </div>
          <Avatar
            alt={name}
            className="absolute left-1/2 -translate-x-1/2 size-16 sm:size-[72px]"
          />
          <div className="flex items-center justify-end sm:gap-2">
            <Button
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
            <Button
              variant="ghost"
              size="icon"
              aria-label="对话详情"
              aria-expanded={details}
              onClick={() => show(!details)}
            >
              <History />
            </Button>
          </div>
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
                      initial={t || reduced ? false : { opacity: 0, y: 5 }}
                      animate={{ opacity: 1, y: 0 }}
                      className="ml-auto w-fit max-w-[85%] rounded-[20px] rounded-br-md bg-accent px-5 py-3 whitespace-pre-wrap break-words leading-7 text-[15px]"
                    >
                      {t?.request ?? pending}
                    </motion.div>
                  )}
                  {(!t || t.reply || t.status === "running") && (
                    <div className="mt-6 text-[15px] leading-7 min-w-0">
                      {t?.reply ? (
                        <Reply text={t.reply} fresh={t.seq === reveal}>
                          <TypingBubble />
                        </Reply>
                      ) : (
                        <TypingBubble />
                      )}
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
      {details && activePane && (
        <>
          <button
            className="fixed inset-0 bg-black/30 z-30 lg:hidden"
            aria-label="关闭详情"
            onClick={() => show(false)}
          />
          <aside className="absolute right-0 lg:relative z-30 flex flex-col shrink-0 bg-background border-l h-full w-[270px]">
            <div className="flex justify-between items-center p-4 font-semibold">
              历史记录
              <Button
                variant="ghost"
                size="icon"
                aria-label="收起详情"
                onClick={() => show(false)}
              >
                <X />
              </Button>
            </div>
            <Archive
              active={active}
              dates={dates}
              more={() => dates.next_before && archive(dates.next_before)}
              jump={(n) => {
                if (!sending) {
                  if (innerWidth < 1024) show(false);
                  void latest(n);
                }
              }}
            />
            {cid === "main" && (
              <div className="p-3 border-t">
                <Button
                  disabled={sending || page.pending || greeting || empty}
                  className="text-destructive hover:text-destructive w-full justify-start"
                  variant="ghost"
                  onClick={onClear}
                >
                  <Trash2 />
                  清空聊天记录
                </Button>
              </div>
            )}
          </aside>
        </>
      )}
    </div>
  );
}
