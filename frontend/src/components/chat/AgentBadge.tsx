import { useEffect, useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import {
  AudioLines,
  Brain,
  CalendarDays,
  CheckCheck,
  ClipboardList,
  Cloud,
  Feather,
  FileText,
  Glasses,
  Hourglass,
  MessagesSquare,
  Orbit,
  PenLine,
  Sparkles,
  Sun,
  Wind,
  Wrench,
  WifiOff,
  Ellipsis,
} from "lucide-react";
import { Avatar } from "../Avatar";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "../ui/dialog";
import { Button } from "../ui/button";
import type { Config } from "@/api/client";
import { cn } from "@/lib/utils";

const work = {
  greeting: [Sparkles, "正在打招呼"],
  naming: [Feather, "记住新名字"],
  queued: [Hourglass, "等待处理"],
  preparing: [Glasses, "读消息中"],
  memory: [Brain, "回忆中"],
  context: [MessagesSquare, "梳理对话"],
  offline: [WifiOff, "重新连接中"],
  waiting: [Ellipsis, "等待模型"],
  tool_input: [Wrench, "准备工具"],
  thinking: [Orbit, "思考中"],
  time: [Hourglass, "查看时间"],
  digest: [MessagesSquare, "生成日报"],
  load: [Glasses, "加载技能"],
  excel: [FileText, "处理表格"],
  ppt: [FileText, "制作幻灯片"],
  history: [Glasses, "回查历史"],
  preview: [Glasses, "查看预览"],
  attachment: [Glasses, "查看附件"],
  word: [FileText, "处理文档"],
  web: [Glasses, "联网检索"],
  rss: [MessagesSquare, "阅读订阅"],
  calendar: [CalendarDays, "处理日程"],
  todo: [ClipboardList, "处理待办"],
  note: [FileText, "处理笔记"],
  reply: [PenLine, "正在回复"],
  title: [Feather, "起标题中"],
  done: [CheckCheck, "回复好了"],
} as const;
export type Activity = keyof typeof work;
const rest = [
  [AudioLines, "等你开口"],
  [Cloud, "发会儿呆"],
  [Sun, "晒晒太阳"],
  [Wind, "伸个懒腰"],
] as const;

export function AgentBadge({
  config,
  activity,
  edit,
}: {
  config: Config;
  activity: Activity | null;
  edit: () => void;
}) {
  const [idle, setIdle] = useState(0);
  const [open, setOpen] = useState(false);
  const reduced = useReducedMotion();
  const {
    assistantName: name,
    userName,
    communicationStyle,
  } = config.profile.fields;
  const { LLM, EMBEDDING } = config.settings;
  const memory = EMBEDDING.keySet || EMBEDDING.local;
  useEffect(() => {
    if (activity || reduced || open) return;
    const timer = setInterval(() => {
      if (!document.hidden) setIdle((i) => (i + 1) % rest.length);
    }, 20000);
    return () => clearInterval(timer);
  }, [activity, reduced, open]);
  const movement =
    activity === "thinking"
      ? { rotate: [0, -9, 6, 0], y: [0, -3, 0] }
      : activity === "reply"
        ? { rotate: [0, 5, 0], y: [0, 2, 0] }
        : activity === "tool_input" ||
            activity === "calendar" ||
            activity === "todo" ||
            activity === "note"
          ? { rotate: [-5, 5, -5], y: 0 }
          : activity === "waiting"
            ? { scale: [1, 0.95, 1], rotate: 0, y: 0 }
            : null;
  const [Icon, label] = activity ? work[activity] : rest[idle];
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <button
          type="button"
          data-activity={label}
          aria-label={"查看" + name + "的简介"}
          className="group absolute top-2 left-1/2 -translate-x-1/2 flex flex-col items-center rounded-3xl"
        >
          <motion.div
            className="rounded-full bg-gradient-to-b from-indigo-100/70 to-muted dark:from-indigo-400/15 ring-2 ring-background"
            animate={
              !reduced && movement
                ? { scale: 1, ...movement }
                : {
                    scale: 1,
                    y: 0,
                    rotate: reduced || activity ? 0 : [0, -7, 6, -4][idle],
                  }
            }
            transition={
              reduced
                ? { duration: 0 }
                : movement
                  ? {
                      duration:
                        activity === "thinking"
                          ? 1.8
                          : activity === "waiting"
                            ? 1.5
                            : 0.8,
                      repeat: Infinity,
                      ease: "easeInOut",
                    }
                  : { duration: 0.4 }
            }
          >
            <Avatar
              alt={name}
              className="size-14 sm:size-16 motion-safe:transition-transform group-hover:scale-105"
            />
          </motion.div>
          <span className="relative -mt-1 flex w-28 flex-col items-center rounded-2xl bg-muted px-2 py-1.5 ring-1 ring-border/60 group-hover:bg-accent transition-colors">
            <span
              className="max-w-full truncate text-sm font-semibold leading-5"
              title={name}
            >
              {name}
            </span>
            <motion.span
              key={label}
              initial={reduced ? false : { opacity: 0, y: 2 }}
              animate={{ opacity: 1, y: 0 }}
              className={cn(
                "flex items-center gap-1 text-[11px] leading-4",
                activity
                  ? "text-indigo-700 dark:text-indigo-300"
                  : "text-muted-foreground",
              )}
            >
              <Icon
                className={cn(
                  "size-3",
                  activity === "thinking" && "motion-safe:animate-spin",
                )}
              />
              {label}
            </motion.span>
          </span>
        </button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-sm rounded-3xl gap-5 max-h-[90dvh] overflow-y-auto">
        <div className="text-center">
          <Avatar alt="" className="mx-auto size-24 rounded-full bg-muted" />
          <DialogTitle className="mt-3 text-xl break-words">{name}</DialogTitle>
          <DialogDescription className="mt-1 break-words">
            {userName ? userName + "的私人助理" : "私人助理"}
          </DialogDescription>
        </div>
        <p className="leading-6">
          我可以陪你讨论想法、比较方案，也能帮你查日程、管理待办和整理笔记。
          {memory ? "在主对话和旁聊里，我都能记住你的偏好。" : ""}
        </p>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-3 rounded-2xl bg-muted p-4 text-sm [&_dt]:text-muted-foreground [&_dd]:break-words [&_dd]:text-right">
          <dt>对话模型</dt>
          <dd>{LLM.model || "未配置"}</dd>
          <dt>长期记忆</dt>
          <dd>{memory ? "已配置" : "未配置"}</dd>
          {communicationStyle && (
            <>
              <dt>沟通风格</dt>
              <dd>{communicationStyle}</dd>
            </>
          )}
        </dl>
        <Button
          variant="outline"
          onClick={() => {
            setOpen(false);
            edit();
          }}
        >
          编辑名字与沟通偏好
        </Button>
      </DialogContent>
    </Dialog>
  );
}
