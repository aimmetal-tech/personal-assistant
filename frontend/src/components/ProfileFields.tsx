import type { Fields } from "@/api/client";
import { Input } from "./ui/input";
import { Button } from "./ui/button";

export const fields = [
  ["assistantName", "助理名字", 24, "夸夸"],
  ["userName", "你的称呼", 32, "昵称或名字"],
  ["background", "个人背景", 400, "你的工作、兴趣，或平时喜欢做的事…"],
  ["goals", "近期目标", 400, "比如，准备一次面试、坚持每周跑步…"],
  ["communicationStyle", "沟通偏好", 200, "还希望我怎样回复你？"],
] as const;

export function ProfileField({
  field,
  values,
  change,
  guide = false,
}: {
  field: (typeof fields)[number];
  values: Fields;
  change: (v: Fields) => void;
  guide?: boolean;
}) {
  const [key, label, limit, placeholder] = field;
  const value = values[key];
  const set = (text: string) => change({ ...values, [key]: text });
  const props = {
    "aria-label": label,
    placeholder,
    value,
    maxLength: limit,
    autoFocus: guide && limit < 100,
  };
  const parts = value.split("、").filter(Boolean);
  return (
    <div className="grid gap-3 min-w-0">
      {!guide && <span>{label}</span>}
      {key === "communicationStyle" && (
        <div className="flex gap-2 flex-wrap">
          {["简洁直接", "耐心详细", "轻松自然", "理性严谨", "主动提出建议"].map(
            (style) => {
              const active = parts.includes(style);
              return (
                <Button
                  key={style}
                  type="button"
                  className="rounded-full"
                  aria-pressed={active}
                  variant={active ? "default" : "outline"}
                  disabled={!active && value.length + style.length + 1 > limit}
                  onClick={() =>
                    set(
                      (active
                        ? parts.filter((p) => p !== style)
                        : [...parts, style]
                      ).join("、"),
                    )
                  }
                >
                  {style}
                </Button>
              );
            },
          )}
        </div>
      )}
      {limit < 100 ? (
        <Input
          {...props}
          className={
            guide ? "h-14 rounded-2xl text-center text-lg md:text-lg" : ""
          }
          onChange={(e) => set(e.target.value)}
        />
      ) : (
        <textarea
          {...props}
          className="min-h-28 resize-y rounded-2xl border bg-background p-4 text-base focus:outline-primary"
          onChange={(e) => set(e.target.value)}
        />
      )}
    </div>
  );
}
