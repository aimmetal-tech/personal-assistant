import { useState } from "react";
import { Download, FileText, ImageIcon } from "lucide-react";
import { headers, message, ApiError } from "@/lib/api";
import { Button } from "../ui/button";
import { Dialog, DialogContent, DialogTitle } from "../ui/dialog";

export type Attachment = {
  id: string;
  cid: string;
  name: string;
  size: number;
  version: number;
  kind: string;
};
export function FileCard({ file }: { file: Attachment }) {
  const [url, setUrl] = useState("");
  const [error, fail] = useState("");
  async function read(preview: boolean) {
    fail("");
    try {
      const response = await fetch(
        "/api/files/" +
          file.id +
          (preview ? "/preview" : "/download") +
          "?conversation_id=" +
          file.cid,
        { headers: headers() },
      );
      if (!response.ok) throw new ApiError("文件暂不可用");
      const href = URL.createObjectURL(await response.blob());
      if (preview) setUrl(href);
      else {
        const a = document.createElement("a");
        a.href = href;
        a.download = file.name;
        a.click();
        setTimeout(() => URL.revokeObjectURL(href), 10000);
      }
    } catch (e) {
      fail(message(e));
    }
  }
  const image = file.kind === "image";
  return (
    <div className="rounded-2xl border p-3 my-2 max-w-sm">
      <div className="flex gap-2 items-center">
        {image ? (
          <ImageIcon className="size-5 shrink-0" />
        ) : (
          <FileText className="size-5 shrink-0" />
        )}
        <span className="min-w-0 flex-1 truncate" title={file.name}>
          {file.name}
          <small className="block text-muted-foreground">
            V{file.version} · {Math.ceil(file.size / 1024)} KB
          </small>
        </span>
        {image && (
          <Button variant="ghost" size="sm" onClick={() => read(true)}>
            预览
          </Button>
        )}
        <Button
          variant="outline"
          size="icon"
          aria-label={"下载" + file.name}
          onClick={() => read(false)}
        >
          <Download />
        </Button>
      </div>
      {error && <p role="alert">{error}</p>}
      <Dialog
        open={!!url}
        onOpenChange={() => {
          URL.revokeObjectURL(url);
          setUrl("");
        }}
      >
        <DialogContent className="sm:max-w-4xl">
          <DialogTitle className="truncate">{file.name}</DialogTitle>
          <img
            src={url || undefined}
            alt={file.name}
            className="max-h-[75dvh] mx-auto object-contain"
          />
        </DialogContent>
      </Dialog>
    </div>
  );
}
