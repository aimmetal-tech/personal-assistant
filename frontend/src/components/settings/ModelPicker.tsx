import { useState } from "react";
import { Check, ChevronsUpDown } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Command,
  CommandEmpty,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import {
  Popover,
  PopoverTrigger,
  PopoverContent,
} from "@/components/ui/popover";
export function ModelPicker({
  value,
  models,
  onChange,
}: {
  value: string;
  models: string[];
  onChange: (s: string) => void;
}) {
  const [open, toggle] = useState(false),
    [search, set] = useState("");
  function pick(model: string) {
    onChange(model);
    toggle(false);
    set("");
  }
  return (
    <Popover
      open={open}
      onOpenChange={(v) => {
        toggle(v);
        set("");
      }}
    >
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          role="combobox"
          aria-label="选择模型"
          aria-expanded={open}
          className="w-full justify-between font-normal"
        >
          <span className="truncate">{value || "选择或输入模型 ID"}</span>
          <ChevronsUpDown className="opacity-50" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="p-0 w-[var(--radix-popover-trigger-width)]"
      >
        <Command>
          <CommandInput
            placeholder="搜索或输入模型 ID…"
            value={search}
            onValueChange={set}
          />
          <CommandList className="max-h-52">
            <CommandEmpty>输入模型 ID 或先检测模型列表</CommandEmpty>
            {models.map((m) => (
              <CommandItem key={m} value={m} onSelect={() => pick(m)}>
                <span className="break-all">{m}</span>
                {value === m && <Check className="ml-auto" />}
              </CommandItem>
            ))}
            {search.trim() && !models.includes(search.trim()) && (
              <CommandItem
                value={search.trim()}
                onSelect={() => pick(search.trim())}
              >
                使用「{search.trim()}」
              </CommandItem>
            )}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
