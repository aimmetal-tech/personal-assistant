import { Trace } from "./Inspector";
import { Message, Quoted, type Quote } from "./Quote";
import {
  visibleMessages,
  type PageContext,
  type PreviewLocation,
} from "./pageContext";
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
  Plus,
  Ellipsis,
  LoaderCircle,
  MessagesSquare,
  MessageSquare,
  Paperclip,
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
import { FileCard, type Attachment } from "./FileCard";
import { Reply } from "./Reply";
import { NameChoices } from "./NameChoices";
import { AgentBadge, type Activity } from "./AgentBadge";
import { Button } from "../ui/button";
import { api, message, ApiError, subscribe, type Config } from "@/lib/api";
import type { Tab } from "../settings/Settings";
import type { Theme } from "@/lib/theme";
import { cn } from "@/lib/utils";
type Turn = {
  quote?: Quote;
  choices?: string[] | null;
  trace_id?: number;
  attachments?: Attachment[];
  outputs?: Attachment[];
  pending_forget?: boolean;
  kind: "greeting" | "chat" | "digest";
  seq: number;
  day: string;
  request: string;
  reply: string | null;
  status: string;
};
type Page = {
  turns: Turn[];
  pending?: boolean;
  pending_forgets?: number;
  next_before?: number | null;
  next_after?: number | null;
};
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
      className="inline-flex items-center justify-center gap-1.5 h-9 px-4 rounded-full bg-[var(--reply)] text-muted-foreground align-middle"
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
  activity?: Activity | null;
  revision?: number;
};
type ChatEvent =
  | { type: "sync"; rows: Conversation[]; history?: string }
  | { type: "phase"; id: string; activity: Activity }
  | { type: "digest"; activity: Activity | null }
  | { type: "index"; pendingForgets?: number }
  | { type: "reset" };
type Retry = {
  attachments: string[];
  text: string;
  request_id: string;
  page_context: PageContext;
};
type Saved = {
  files?: File[];
  retry?: Retry | null;
  preview?: PreviewLocation;
  quote?: Quote;
  draft: string;
  anchor?: number;
  offset: number;
};
// A 44px slot keeps the same center for a 36px mouse or 44px touch target.
const toolbarIcon =
  "size-11 md:size-9 md:mx-1 rounded-xl text-muted-foreground hover:text-foreground";
const navRow =
  "flex items-center h-11 w-full gap-3 px-3 text-left text-sm rounded-xl hover:bg-accent";
// Extend the scrollport under both controls while keeping its logical viewport unchanged.
const overlap = 112;
const main = { id: "main", title: "主对话", pending: false, titling: false };
type Action = { kind: "rename" | "delete"; row: Conversation };
export function Chat(props: Props) {
  const [rows, setRows] = useState<Conversation[]>([main]);
  const [current, select] = useState("main");
  const [running, setRunning] = useState<string[]>([]);
  const [sidebar, toggle] = useState(() => innerWidth >= 768);
  const [saved, setSaved] = useState<Record<string, Saved>>({});
  const discarded = useRef(new Set<string>());
  const [error, fail] = useState("");
  const [digest, setDigest] = useState<Activity | null>(null);
  const [online, connected] = useState(true);

  useEffect(
    () =>
      subscribe<ChatEvent>((event) => {
        if (event.type === "reset") {
          location.reload();
          return;
        }
        if (event.type === "index") {
          setRows((old) =>
            old.map((row) => ({
              ...row,
              revision: (row.revision ?? 0) + 1,
            })),
          );
          return;
        }
        if (event.type === "digest") {
          setDigest(event.activity);
          return;
        }
        if (event.type === "phase") {
          setRows((old) =>
            old.map((r) =>
              r.id === event.id
                ? { ...r, pending: true, activity: event.activity }
                : r,
            ),
          );
          return;
        }
        setRows((old) => {
          const revisions = new Map(old.map((r) => [r.id, r.revision ?? 0]));
          return event.rows.map((r) => ({
            ...r,
            revision:
              (revisions.get(r.id) ?? 0) +
              Number(event.history === "*" || event.history === r.id),
          }));
        });
        select((id) => (event.rows.some((r) => r.id === id) ? id : "main"));
      }, connected),
    [],
  );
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

      setRows((old) =>
        old.some((r) => r.id === id)
          ? old
          : [old[0], { ...main, id, title: "新旁聊" }, ...old.slice(1)],
      );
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
        await api(path, undefined, "DELETE");
        if (current === row.id) discarded.current.add(row.id);
        setSaved((old) => {
          const copy = { ...old };
          delete copy[row.id];
          return copy;
        });
        if (current === row.id) change("main");
      }
      setAction(null);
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
          "flex h-11 items-center rounded-xl hover:bg-accent transition-colors",
          current === row.id && "bg-accent font-medium text-primary",
        )}
      >
        <button
          aria-current={current === row.id ? "page" : undefined}
          className="flex flex-1 min-w-0 h-full gap-3 items-center pl-[13px] pr-2 text-sm rounded-xl"
          onClick={() => change(row.id)}
        >
          {primary ? (
            <MessagesSquare className="size-[18px] shrink-0" />
          ) : (
            <MessageSquare className="size-[18px] shrink-0" />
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
                className={toolbarIcon}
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
      <div className="flex justify-between items-center mt-4 pl-3 h-11 shrink-0 text-xs font-medium text-muted-foreground">
        旁聊
        <Button
          disabled={working || props.config.profile.greeting}
          variant="ghost"
          size="icon"
          className={toolbarIcon}
          aria-label="新建旁聊"
          onClick={create}
        >
          <Plus />
        </Button>
      </div>
      <div className="overflow-y-auto -mr-3">
        <div className="w-[240px] space-y-0.5">{rows.slice(1).map(item)}</div>
      </div>
    </nav>
  );
  return (
    <>
      {rows
        .filter((r) => r.id === current || running.includes(r.id))
        .map((row) => (
          <div key={row.id} hidden={row.id !== current}>
            <Pane
              {...props}
              row={row}
              digest={row.id === "main" ? digest : null}
              online={online}
              activePane={row.id === current}
              sidebar={sidebar}
              toggle={toggle}
              navigation={navigation}
              saved={saved[row.id]}
              save={(v) => {
                if (!discarded.current.delete(row.id))
                  setSaved((prev) => ({ ...prev, [row.id]: v }));
              }}
              onSend={(start) => {
                setRunning((prev) =>
                  start
                    ? [...prev, row.id]
                    : prev.filter((id) => id !== row.id),
                );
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
            {action?.kind === "rename" ? "重命名旁聊" : "删除旁聊？"}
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
              {"「" +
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
              {action?.kind === "rename" ? "保存" : "确认删除"}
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
  digest,
  online,
  activePane,
  sidebar,
  toggle,
  navigation,
  saved,
  save,
  onSend,
}: Props & {
  row: Conversation;
  digest: Activity | null;
  online: boolean;
  activePane: boolean;
  sidebar: boolean;
  toggle: (v: boolean) => void;
  navigation: React.ReactNode;
  saved?: Saved;
  save: (v: Saved) => void;
  onSend: (start: boolean) => void;
}) {
  const cid = row.id;
  const query = cid === "main" ? "" : "?conversation_id=" + cid;
  const initial = useRef(saved);
  const [quote, setQuote] = useState<Quote | undefined>(saved?.quote);
  const jumpTarget = useRef<Quote | null>(null);
  const lastPreview = useRef(saved?.preview);
  const rememberPreview = useCallback((location: PreviewLocation) => {
    lastPreview.current = location;
  }, []);
  const [trace, inspect] = useState<number>();
  const [page, setPage] = useState<Page>({ turns: [] });
  const picker = useRef<HTMLInputElement>(null);
  const [files, attach] = useState<File[]>(saved?.files ?? []);
  function add(items: FileList) {
    if (sending) return;
    if (files.length + items.length > 5) {
      notify("每次最多 5 个附件");
      return;
    }
    retry.current = null;
    const selected = Array.from(items);
    attach((old) => [...old, ...selected]);
  }
  const [text, type] = useState(saved?.draft ?? ""),
    [sending, send] = useState(false),
    [ready, init] = useState(false);
  const [notice, notify] = useState(""),
    [away, detach] = useState(false);
  const [greetError, failedGreeting] = useState("");
  const [skipGreeting, setSkipGreeting] = useState(false);
  const greeting =
    cid === "main" &&
    config.profile.greeting &&
    config.profile.tested &&
    config.profile.embeddingTested;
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
  const [historyError, setHistoryError] = useState("");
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
    loading = useRef(false);
  const target = useRef<number | null>(null);
  const { turns } = page;
  const list = useVirtualizer({
    count: turns.length + (pending ? 1 : 0),
    getScrollElement: () => scroller.current,
    estimateSize: () => 180,
    overscan: 4,
    getItemKey: (i) => turns[i]?.seq ?? "pending",
    anchorTo: "end",
    paddingStart: overlap,
    paddingEnd: overlap,
    scrollPaddingStart: overlap,
    scrollPaddingEnd: overlap,
  });
  const relative = useRef(0);
  useLayoutEffect(() => {
    const log = scroller.current!;
    let previousHeight = log.clientHeight;
    const resize = new ResizeObserver(() => {
      const height = log.clientHeight;
      if (
        height &&
        height < previousHeight &&
        log.scrollHeight - log.scrollTop <= previousHeight + 1
      ) {
        list.scrollToEnd();
      }
      previousHeight = height;
    });
    resize.observe(log);
    return () => resize.disconnect();
  }, [list]);
  const latest = useCallback(
    async (anchor?: number, preserve = false, sent = false) => {
      let offset = !ready ? (initial.current?.offset ?? 0) : 0;
      if (preserve) {
        const position = (list.scrollOffset ?? 0) + overlap;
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
          ((greeted.current && tail.kind === "greeting") ||
            (tail.seq === last?.seq && last.status === "running") ||
            ((sent || page.pending) && tail.seq !== last?.seq))
        ) {
          setReveal(tail.seq);
        }
        greeted.current = false;
        if (sent) echo("");
        setHistoryError("");
        setPage(result);
        init(true);
        // A reload can read the old profile while the naming reply is still being generated.
        if (
          (!ready || page.pending) &&
          !result.pending &&
          result.turns.at(-2)?.kind === "greeting"
        ) {
          const profile = await api<Config["profile"]>("profile");
          if (ticket.current === id) setProfile(profile);
        }
      } catch (e) {
        if (ticket.current === id) setHistoryError(message(e));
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
  useEffect(() => {
    if (!ready && !greeting) {
      void latest(initial.current?.anchor);
    }
  }, [latest, ready, greeting]);
  const revision = row.revision ?? 0;
  const handled = useRef(revision);
  useEffect(() => {
    if (handled.current === revision || !ready) return;
    handled.current = revision;
    if (!greeting && !sending) void latest(undefined, true);
  }, [revision, ready, greeting, sending, latest]);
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
          const dest = jumpTarget.current;
          if (dest && i >= 0 && turns[i].seq === dest.seq) {
            const node = scroller.current?.querySelector<HTMLElement>(
              `[data-seq="${dest.seq}"] [data-message-role="${dest.role}"]`,
            );
            node?.scrollIntoView({ block: "center" });
            if (!reduced)
              node?.animate(
                [
                  { backgroundColor: "var(--accent)" },
                  { backgroundColor: "transparent" },
                ],
                { duration: 900 },
              );
            jumpTarget.current = null;
          }
        },
      });
      detach(true);
    }
    target.current = null;
  }, [page, list, pending, turns, reduced]);
  function jumpToQuote(item: Quote) {
    jumpTarget.current = item;
    void latest(item.seq);
  }
  function selectQuote(item?: Quote) {
    retry.current = null;
    setQuote(item);
    input.current?.focus();
  }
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
    const value = choice ?? (text.trim() || (files.length ? "请查看附件" : ""));
    const invitation =
      !page.next_after && turns.at(-1)?.kind === "greeting"
        ? turns.at(-1)
        : undefined;
    if (!value || sending || !ready || page.pending) return;
    if (!config.settings.LLM.keySet) {
      open(config.catalog.providers.length ? "LLM" : "providers");
      return;
    }
    if (!config.profile.tested || !config.profile.embeddingTested) {
      open(config.profile.tested ? "EMBEDDING" : "LLM");
      return;
    }
    const log = scroller.current!;
    const pageContext: PageContext = {
      visible_messages: visibleMessages(log, overlap),
      quoted_message:
        !choice && quote ? { seq: quote.seq, role: quote.role } : undefined,
      last_preview: lastPreview.current,
      activity:
        log.closest("main")!.querySelector<HTMLElement>("[data-activity]")
          ?.dataset.activity ?? "",
      at_latest: !page.next_after && list.isAtEnd(90),
      sidebar,
      welcome: empty && ready && !page.pending,
      shortcuts: empty,
      naming: !!invitation,
    };
    onSend(true);
    send(true);
    notify("");
    if (!choice) type("");
    ++ticket.current;
    const data =
      !choice &&
      retry.current?.text === value &&
      retry.current.page_context.quoted_message?.seq === quote?.seq &&
      retry.current.page_context.quoted_message?.role === quote?.role
        ? retry.current
        : {
            text: value,
            request_id: crypto.randomUUID(),
            page_context: pageContext,
            attachments: [] as string[],
          };
    if (page.next_after) await latest();
    echo(value);
    try {
      if (!choice)
        for (const file of files.slice(data.attachments.length)) {
          const entry = await api<Attachment>(
            "files?conversation_id=" +
              cid +
              "&name=" +
              encodeURIComponent(file.name),
            file,
          );
          data.attachments.push(entry.id);
        }
      const answer = await api<{
        forgotten?: boolean;
        forget_pending?: boolean;
        profile?: Config["profile"];
      }>("chat", {
        ...data,
        conversation_id: cid,
        ...(choice ? { naming: invitation?.seq } : {}),
      });
      if (lastPreview.current === data.page_context.last_preview)
        lastPreview.current = undefined;
      if (!choice) {
        attach([]);
        setQuote((current) => (current === quote ? undefined : current));
      }
      if (answer.profile) setProfile(answer.profile);
      if (answer.forgotten) {
        setPage({ turns: [], pending_forgets: answer.forget_pending ? 1 : 0 });
        if (!answer.forget_pending) notify("已处理遗忘请求");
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
  const snapshot = useRef<Saved>({ draft: "", offset: 0 });
  useLayoutEffect(() => {
    const pos = (list.scrollOffset ?? 0) + overlap;
    const first = list.getVirtualItems().find((i) => i.end > pos);
    snapshot.current = {
      retry: retry.current,
      files,
      draft: text,
      quote,
      anchor: away && first ? turns[first.index]?.seq : undefined,
      offset: away && first ? pos - first.start : 0,
    };
  });
  const persist = useRef(save);
  useLayoutEffect(
    () => () =>
      persist.current({ ...snapshot.current, preview: lastPreview.current }),
    [],
  );
  const empty = !turns.length && !pending;
  const llm = config.settings.LLM;
  const name = config.profile.fields.assistantName;
  const activity: Activity | null = !online
    ? "offline"
    : greeting && !greetError
      ? "greeting"
      : sending || page.pending || row.pending || last?.status === "running"
        ? (row.activity ?? "preparing")
        : reveal !== undefined
          ? "done"
          : row.titling
            ? "title"
            : digest;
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
          className="absolute right-0 inset-y-0 w-[264px] bg-muted shadow-[inset_-1px_0_var(--line)] flex flex-col"
        >
          <div className="flex h-16 shrink-0 items-center justify-between pl-6 pr-3">
            <div className="flex items-center text-lg font-semibold tracking-tight">
              <span className="max-w-36 truncate">{name}</span>
            </div>
            <Button
              variant="ghost"
              size="icon"
              className={toolbarIcon}
              aria-label="收起侧栏"
              onClick={() => toggle(false)}
            >
              <PanelLeft className="size-[18px]" />
            </Button>
          </div>
          {activePane && navigation}
          <div className="border-t mx-3 py-3">
            <button
              className={cn(navRow, "pl-[13px]")}
              onClick={() => {
                mobileClose();
                open("providers");
              }}
            >
              <Gear className="size-[18px] shrink-0" />
              设置
            </button>
            <button
              className={cn(navRow, "pl-1.5 gap-[5px]")}
              onClick={() => {
                mobileClose();
                open(config.user ? "account" : "theme");
              }}
            >
              <span className="grid place-items-center rounded-full size-8 bg-accent shrink-0">
                <UserRound size={18} />
              </span>
              <span className="truncate">
                {config.user?.email || "本机模式"}
              </span>
            </button>
          </div>
        </aside>
      </motion.div>
      <main
        className={cn(
          "@container relative flex flex-col flex-1 min-w-0",
          !empty && "chat-timeline",
        )}
        style={{ "--overlap": overlap + "px" } as React.CSSProperties}
      >
        <header className="relative grid grid-cols-2 items-start px-3 h-[120px] sm:h-32 shrink-0">
          <div className="flex items-center h-16 min-w-0 pr-[60px] sm:pr-16">
            <motion.div
              aria-hidden={sidebar}
              className="flex items-center h-16 shrink-0 overflow-clip"
              initial={false}
              animate={{ width: sidebar ? 0 : 44, opacity: sidebar ? 0 : 1 }}
              transition={slide}
            >
              <Button
                variant="ghost"
                size="icon"
                className={toolbarIcon}
                disabled={sidebar}
                aria-label="打开侧栏"
                onClick={() => toggle(true)}
              >
                <PanelLeft className="size-[18px]" />
              </Button>
            </motion.div>
            <span
              className="font-semibold text-base truncate pl-3 leading-6"
              title={row.title}
            >
              {row.title}
            </span>
          </div>
          {activePane && (
            <AgentBadge
              config={config}
              activity={activity}
              edit={() => open("profile")}
            />
          )}
          <div className="flex h-16 items-center justify-end">
            <Button
              variant="ghost"
              size="icon"
              className={toolbarIcon}
              aria-label="切换主题"
              onClick={() =>
                setTheme(
                  document.documentElement.classList.contains("dark")
                    ? "light"
                    : "dark",
                )
              }
            >
              <Sun className="size-[18px] dark:hidden" />
              <Moon className="hidden size-[18px] dark:block" />
            </Button>
          </div>
        </header>
        <div
          ref={scroller}
          aria-label="对话记录"
          role="log"
          className={cn(
            "overflow-y-auto min-h-0 [scrollbar-gutter:stable_both-edges]",
            empty ? "h-0" : "flex-1",
          )}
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
            className="chat-column mx-auto relative"
          >
            {items.map(({ index, key, start }) => {
              const t = turns[index];
              return (
                <article
                  key={key}
                  ref={list.measureElement}
                  data-index={index}
                  data-seq={t?.seq}
                  className="absolute inset-x-0 top-0 pb-7"
                  style={{ transform: "translateY(" + start + "px)" }}
                >
                  {t && turns[index - 1]?.day !== t.day && (
                    <div className="text-center pt-2 mb-6 text-xs tabular-nums text-muted-foreground">
                      {t.day}
                    </div>
                  )}
                  {t?.quote && <Quoted item={t.quote} jump={jumpToQuote} />}
                  <Message
                    select={selectQuote}
                    quote={
                      t?.status === "done" && t.request
                        ? {
                            seq: t.seq,
                            role: "user",
                            excerpt: t.request.slice(0, 100),
                          }
                        : undefined
                    }
                  >
                    {t?.attachments?.map((f) => (
                      <FileCard
                        key={f.id}
                        file={f}
                        origin="user"
                        remember={rememberPreview}
                      />
                    ))}
                    {(t?.request ?? pending) && (
                      <motion.div
                        data-message-role={
                          t?.status === "done" ? "user" : undefined
                        }
                        initial={t || reduced ? false : { opacity: 0, y: 5 }}
                        animate={{ opacity: 1, y: 0 }}
                        className="ml-auto w-fit max-w-[85%] rounded-[20px] rounded-br-md bg-accent px-5 py-3 whitespace-pre-wrap break-words leading-7 text-[15px]"
                      >
                        {t?.request ?? pending}
                      </motion.div>
                    )}
                  </Message>
                  {(!t || t.reply || t.status === "running") && (
                    <div
                      data-message-role={
                        t?.status === "done" ? "assistant" : undefined
                      }
                      className="mt-4 text-[15px] min-w-0"
                    >
                      <Message
                        select={selectQuote}
                        quote={
                          t?.status === "done" && t.reply
                            ? {
                                seq: t.seq,
                                role: "assistant",
                                excerpt: t.reply.slice(0, 100),
                              }
                            : undefined
                        }
                      >
                        {t?.reply ? (
                          <Reply text={t.reply} fresh={t.seq === reveal}>
                            <TypingBubble />
                          </Reply>
                        ) : (
                          <TypingBubble />
                        )}
                      </Message>
                      {t?.kind === "greeting" &&
                        index === turns.length - 1 &&
                        !page.next_after &&
                        !sending &&
                        !page.pending && (
                          <NameChoices
                            options={
                              t.choices ?? [
                                ...new Set([name, "夸夸", "小满", "小舟"]),
                              ]
                            }
                            choose={(v) => void submit(v)}
                          />
                        )}
                    </div>
                  )}
                  {t?.pending_forget && (
                    <div
                      role="status"
                      className="text-xs text-amber-700 dark:text-amber-400 mt-1.5"
                    >
                      待遗忘核验（助理不可见，你仍可手动翻看）
                    </div>
                  )}
                  {t?.trace_id && (
                    <button
                      className="text-xs text-muted-foreground mt-2 hover:underline"
                      onClick={() => inspect(t.trace_id)}
                    >
                      查看上下文
                    </button>
                  )}
                  {t?.outputs?.map((f) => (
                    <FileCard
                      key={f.id}
                      file={f}
                      origin="assistant"
                      remember={rememberPreview}
                    />
                  ))}
                </article>
              );
            })}
          </div>
        </div>
        <div
          className={cn(
            "mx-auto pb-6 relative",
            empty
              ? "w-full max-w-3xl px-4 my-auto overflow-y-auto pt-3 sm:pb-24"
              : "chat-column chat-composer",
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
          {historyError && (
            <div role="alert" className="mb-2 text-sm text-muted-foreground">
              {historyError}{" "}
              <Button
                variant="outline"
                size="sm"
                onClick={() => void latest(undefined, true)}
              >
                重新加载对话
              </Button>
            </div>
          )}
          {(page.pending_forgets ?? 0) > 0 && (
            <div
              role="status"
              className="mb-2 rounded-xl border bg-muted/60 px-3 py-2 text-xs text-muted-foreground"
            >
              部分记录仍在核验。你可以翻看，助理暂时不能引用。
            </div>
          )}
          {!config.profile.embeddingTested && (
            <div
              role="status"
              className="mb-2 rounded-xl border bg-muted/60 px-3 py-2 text-xs text-muted-foreground flex items-center justify-between gap-2"
            >
              <span>
                {config.settings.EMBEDDING.site
                  ? "验证统一向量模型后即可聊天。"
                  : "请先配置千问按量 Embedding Key 以继续聊天，旧记录仍可正常浏览。"}
              </span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => open("EMBEDDING")}
              >
                去配置
              </Button>
            </div>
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
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              add(e.dataTransfer.files);
            }}
            onPaste={(e) => {
              if (e.clipboardData.files.length) {
                e.preventDefault();
                add(e.clipboardData.files);
              }
            }}
            onSubmit={(e) => {
              e.preventDefault();
              void submit();
            }}
            className="rounded-[26px] border bg-background p-3 shadow-[0_4px_20px_rgba(33,44,92,.09)] focus-within:border-indigo-400/70"
          >
            {quote && !sending && (
              <Quoted item={quote} cancel={() => selectQuote()} />
            )}
            <input
              hidden
              type="file"
              multiple
              ref={picker}
              aria-label="上传附件"
              accept=".png,.jpg,.jpeg,.webp,.docx,.pptx,.xlsx"
              onChange={(e) => {
                if (e.target.files) add(e.target.files);
                e.target.value = "";
              }}
            />
            {files.map((f, i) => (
              <button
                key={i}
                type="button"
                disabled={sending}
                className="bg-muted rounded-lg px-2 py-1 truncate max-w-full"
                onClick={() => {
                  retry.current = null;
                  attach(files.filter((_, j) => i !== j));
                }}
              >
                {f.name} ×
              </button>
            ))}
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
            <div className="flex items-center gap-1">
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="size-11 md:size-9 rounded-xl text-muted-foreground"
                aria-label="添加附件"
                disabled={sending}
                onClick={() => picker.current?.click()}
              >
                <Paperclip className="size-[18px]" />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="min-w-0 h-11 md:h-9 mr-auto rounded-xl text-muted-foreground"
                onClick={() => open("LLM")}
              >
                <span className="truncate">{llm.model || "配置大模型"}</span>
                <ChevronDown />
              </Button>
              <Button
                type="submit"
                size="icon"
                aria-label="发送"
                disabled={
                  !ready ||
                  sending ||
                  page.pending ||
                  (!files.length && !text.trim())
                }
                className="rounded-full size-11 md:size-9"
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
        {trace !== undefined && (
          <Trace id={trace} close={() => inspect(undefined)} />
        )}
      </main>
    </div>
  );
}
