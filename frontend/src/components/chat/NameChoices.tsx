import { useState } from "react";
import { Check, PencilLine, X } from "lucide-react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";

export function NameChoices({
  name,
  choose,
}: {
  name: string;
  choose: (value: string) => void;
}) {
  const [custom, edit] = useState(false);
  const [value, type] = useState("");
  return (
    <div
      className="mt-4 max-w-full whitespace-normal"
      role="group"
      aria-label="给助理取名"
    >
      {custom ? (
        <form
          className="flex gap-2 items-center"
          onSubmit={(event) => {
            event.preventDefault();
            if (value.trim()) choose(value.trim());
          }}
        >
          <Input
            autoFocus
            aria-label="助理名字"
            placeholder="输入名字"
            className="min-w-0 rounded-xl"
            value={value}
            onChange={(event) => type(event.target.value)}
            maxLength={24}
          />
          <Button
            type="submit"
            aria-label="确认名字"
            size="icon"
            className="rounded-full"
            disabled={!value.trim()}
          >
            <Check />
          </Button>
          <Button
            type="button"
            aria-label="返回候选名字"
            size="icon"
            variant="ghost"
            onClick={() => edit(false)}
          >
            <X />
          </Button>
        </form>
      ) : (
        <div className="flex flex-wrap gap-2">
          {[...new Set([name, "夸夸", "小满", "小舟"])].map((option) => (
            <Button
              type="button"
              key={option}
              variant="outline"
              className="rounded-full border-primary/25 text-primary hover:bg-accent px-5 h-10"
              onClick={() => choose(option)}
            >
              {option}
            </Button>
          ))}
          <Button
            type="button"
            variant="secondary"
            className="rounded-full h-10"
            onClick={() => edit(true)}
          >
            <PencilLine />
            自己取名
          </Button>
        </div>
      )}
    </div>
  );
}
