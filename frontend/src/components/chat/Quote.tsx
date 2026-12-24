import { useState, type ReactNode } from "react";
import { Ellipsis, Reply, X } from "lucide-react";
import { Button } from "../ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "../ui/popover";
import { cn } from "@/lib/utils";
import type { Location } from "./pageContext";

export type Quote = Location & { excerpt: string };

export function Message({
  children,
  quote,
  select,
}: {
  children: ReactNode;
  quote?: Quote;
  select: (item: Quote) => void;
}) {
  const [menu, show] = useState(false);
  const user = quote?.role === "user";
  const label = user ? "引用我的消息" : "引用助理消息";
  return (
    <div
      className={cn(
        "group/message relative",
        quote &&
          (user
            ? "pl-11 sm:pl-9 ml-auto w-fit max-w-[94%] [&>div[data-message-role=user]]:max-w-full"
            : "w-fit max-w-[min(100%,calc(var(--reply-width)+var(--action)))] pr-[var(--action)] [--action:2.75rem] sm:[--action:2.25rem]"),
      )}
    >
      {children}
      {quote && (
        <div
          className={cn(
            "absolute",
            user ? "left-0 top-1 sm:top-2" : "right-0 top-0 sm:top-1",
          )}
        >
          <Button
            size="icon"
            variant="ghost"
            aria-label={label}
            title="引用"
            className="hidden sm:inline-flex text-muted-foreground opacity-0 group-hover/message:opacity-100 focus-visible:opacity-100"
            onClick={() => select(quote)}
          >
            <Reply />
          </Button>
          <Popover open={menu} onOpenChange={show}>
            <PopoverTrigger asChild>
              <Button
                className="sm:hidden size-11 text-muted-foreground"
                size="icon-sm"
                variant="ghost"
                aria-label="消息操作"
              >
                <Ellipsis />
              </Button>
            </PopoverTrigger>
            <PopoverContent
              className="w-28 p-1"
              onCloseAutoFocus={(event) => event.preventDefault()}
            >
              <Button
                className="w-full"
                variant="ghost"
                onClick={() => {
                  show(false);
                  select(quote);
                }}
              >
                <Reply />
                引用
              </Button>
            </PopoverContent>
          </Popover>
        </div>
      )}
    </div>
  );
}

export function Quoted({
  item,
  cancel,
  jump,
}: {
  item: Quote;
  cancel?: () => void;
  jump?: (item: Quote) => void;
}) {
  const content = (
    <>
      <Reply className="size-4 shrink-0" />
      <span className="truncate">{item.excerpt}</span>
    </>
  );
  const style =
    "flex items-center gap-2 text-sm text-muted-foreground border-l-2 border-primary/60 pl-3 min-w-0 max-w-full";
  if (jump)
    return (
      <button
        className={cn(style, "ml-auto mb-2 max-w-[85%] hover:text-foreground")}
        aria-label="跳转到引用消息"
        onClick={() => jump(item)}
      >
        {content}
      </button>
    );
  return (
    <div className="flex items-center justify-between gap-2 rounded-xl bg-muted pl-2 mb-2">
      <div className={style}>{content}</div>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        aria-label="取消引用"
        onClick={cancel}
      >
        <X />
      </Button>
    </div>
  );
}
