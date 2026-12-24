import { useEffect, useState, useRef } from "react";
import { Download, FileText, ImageIcon, Maximize } from "lucide-react";
import { api, headers, message, ApiError } from "@/lib/api";
import { Button } from "../ui/button";
import { visiblePage, type PreviewLocation } from "./pageContext";
type Remember = (location: PreviewLocation) => void;
import { Dialog, DialogContent, DialogTitle } from "../ui/dialog";

export type Attachment = {
  id: string;
  cid: string;
  name: string;
  size: number;
  version: number;
  kind: string;
};
type Grid = {
  names: string[];
  height: number;
  width: number;
  rows: string[][];
};
function route(file: Attachment, action: string) {
  return "files/" + file.id + "/" + action + "?conversation_id=" + file.cid;
}
async function blob(file: Attachment, query: string, signal?: AbortSignal) {
  const response = await fetch(
    "/api/" +
      route(file, query === "download" ? "download" : "preview") +
      (query === "download" ? "" : query),
    { headers: headers(), signal },
  );
  if (!response.ok) throw new ApiError("文件暂不可用");
  return URL.createObjectURL(await response.blob());
}
function Page({
  file,
  index,
  thumb = false,
}: {
  file: Attachment;
  index: number;
  thumb?: boolean;
}) {
  const el = useRef<HTMLDivElement>(null);
  const [url, set] = useState("");
  const [error, fail] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let href = "";
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      observer.disconnect();
      void blob(
        file,
        file.kind === "image"
          ? ""
          : "&page=" + index + (thumb ? "&thumb=1" : ""),
        controller.signal,
      )
        .then((v) => {
          if (controller.signal.aborted) {
            URL.revokeObjectURL(v);
            return;
          }
          href = v;
          set(v);
        })
        .catch((e) => {
          if (!controller.signal.aborted) fail(message(e));
        });
    });
    observer.observe(el.current!);
    return () => {
      controller.abort();
      observer.disconnect();
      if (href) URL.revokeObjectURL(href);
    };
  }, [file, index, thumb]);
  return (
    <div ref={el} className={thumb ? "min-h-12" : "min-h-32 mx-auto"}>
      {url ? (
        <img
          data-page={thumb ? undefined : index + 1}
          src={url}
          alt={file.kind === "image" ? file.name : "第 " + (index + 1) + " 页"}
          className="mx-auto object-contain max-w-full"
        />
      ) : (
        error || "…"
      )}
    </div>
  );
}
function Sheet({ file, remember }: { file: Attachment; remember: Remember }) {
  const [sheet, select] = useState(0),
    [start, scroll] = useState(0),
    [col, move] = useState(0);
  const [grid, set] = useState<Grid>();
  const [error, fail] = useState("");
  useEffect(() => {
    let active = true;
    api<Grid>(
      route(file, "preview") +
        "&sheet=" +
        sheet +
        "&start=" +
        start +
        "&col=" +
        col,
    )
      .then((r) => {
        if (active) {
          set(r);
          remember({
            file_id: file.id,
            version: file.version,
            sheet: sheet + 1,
            start: start + 1,
            col: col + 1,
          });
        }
      })
      .catch((e) => {
        if (active) fail(message(e));
      });
    return () => {
      active = false;
    };
  }, [file, sheet, start, col, remember]);
  if (error) return <p role="alert">{error}</p>;
  if (!grid) return <p>读取表格…</p>;
  return (
    <div className="min-w-0">
      <div className="flex gap-1 flex-wrap mb-3">
        <select
          aria-label="工作表"
          className="bg-background max-w-full"
          value={sheet}
          onChange={(e) => {
            select(Number(e.target.value));
            move(0);
            scroll(0);
          }}
        >
          {grid.names.map((n, i) => (
            <option key={n} value={i}>
              {n}
            </option>
          ))}
        </select>
        <Button
          size="sm"
          variant="outline"
          disabled={!start}
          onClick={() => scroll(start - 50)}
        >
          上页
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={start + 50 >= grid.height}
          onClick={() => scroll(start + 50)}
        >
          下页
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={!col}
          onClick={() => move(col - 20)}
        >
          前 20 列
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={col + 20 >= grid.width}
          onClick={() => move(col + 20)}
        >
          后 20 列
        </Button>
      </div>
      <div className="overflow-auto max-h-[58dvh]">
        <table className="border-collapse text-sm">
          <tbody>
            {grid.rows.map((r, i) => (
              <tr key={start + i}>
                <th className="p-2 bg-muted">{start + i + 1}</th>
                {r.map((v, j) => (
                  <td
                    className="border min-w-24 max-w-64 break-words p-2"
                    key={col + j}
                  >
                    {v}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
export function FileCard({
  file,
  remember,
  origin,
}: {
  file: Attachment;
  remember: Remember;
  origin: "user" | "assistant";
}) {
  const [open, show] = useState(false),
    [error, fail] = useState(""),
    [versions, setVersions] = useState([file]);
  const [selected, choose] = useState(file),
    [pages, count] = useState(0),
    [slide, jump] = useState(0),
    [table, toggle] = useState(file.kind === "xlsx");
  const image = file.kind === "image";
  const slides = file.kind === "pptx";
  const panel = useRef<HTMLDivElement>(null);
  function rememberPage() {
    if (!panel.current || table) return;
    const page = visiblePage(panel.current);
    if (page)
      remember({
        file_id: selected.id,
        version: selected.version,
        ...(image ? {} : { page }),
      });
  }
  useEffect(() => {
    if (!open || image) return;
    let active = true;
    api<Attachment[]>(route(file, "versions"))
      .then((r) => {
        if (active) setVersions(r);
      })
      .catch((e) => {
        if (active) fail(message(e));
      });
    if (!table)
      api<{ pages: number }>(route(selected, "preview"))
        .then((r) => {
          if (active) count(r.pages);
        })
        .catch((e) => {
          if (active) fail(message(e));
        });
    return () => {
      active = false;
    };
  }, [file, selected, open, image, table]);
  async function download(row: Attachment) {
    try {
      const href = await blob(row, "download");
      const a = document.createElement("a");
      a.href = href;
      a.download = row.name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(href), 10000);
    } catch (e) {
      fail(message(e));
    }
  }
  return (
    <div
      data-message-role={origin}
      className="rounded-2xl border p-3 my-2 max-w-sm"
    >
      <div className="flex gap-2 items-center">
        {image ? (
          <ImageIcon className="size-[18px] shrink-0" />
        ) : (
          <FileText className="size-[18px] shrink-0" />
        )}
        <span className="min-w-0 flex-1 truncate" title={file.name}>
          {file.name}
          <small className="block text-muted-foreground">
            V{file.version} · {Math.ceil(file.size / 1024)} KB
          </small>
        </span>
        <Button
          variant="ghost"
          size="sm"
          className="h-11 md:h-9 rounded-xl"
          onClick={() => {
            choose(file);
            jump(0);
            fail("");
            count(0);
            show(true);
          }}
        >
          预览
        </Button>
        <Button
          variant="outline"
          size="icon"
          className="size-11 md:size-9 rounded-xl"
          aria-label={"下载" + file.name}
          onClick={() => download(file)}
        >
          <Download />
        </Button>
      </div>
      {error && !open && <p role="alert">{error}</p>}
      <Dialog
        open={open}
        onOpenChange={(next) => {
          if (!next) rememberPage();
          show(next);
        }}
      >
        <DialogContent className="sm:max-w-5xl max-h-[94dvh] overflow-auto min-w-0">
          <DialogTitle className="truncate pr-7">{selected.name}</DialogTitle>
          <div className="flex gap-2 flex-wrap">
            {!image && (
              <select
                className="bg-background"
                aria-label="文件版本"
                value={selected.id}
                onChange={(e) => {
                  choose(versions.find((v) => v.id === e.target.value)!);
                  count(0);
                  jump(0);
                  fail("");
                }}
              >
                {versions.map((v) => (
                  <option key={v.id} value={v.id}>
                    V{v.version}
                  </option>
                ))}
              </select>
            )}
            {file.kind === "xlsx" && (
              <Button
                variant="outline"
                onClick={() => {
                  toggle(!table);
                  fail("");
                }}
              >
                {table ? "打印与图表预览" : "工作表"}
              </Button>
            )}
            <Button variant="outline" onClick={() => download(selected)}>
              下载
            </Button>
            <Button
              variant="ghost"
              size="icon"
              aria-label="全屏"
              onClick={() => panel.current?.requestFullscreen()}
            >
              <Maximize />
            </Button>
          </div>
          {error && <p role="alert">{error}</p>}
          <div
            ref={panel}
            onLoadCapture={rememberPage}
            onScroll={rememberPage}
            className="min-w-0 overflow-auto max-h-[70dvh] bg-muted rounded-xl p-2 fullscreen:max-h-screen"
            key={selected.id}
          >
            {table ? (
              <Sheet file={selected} remember={remember} />
            ) : image ? (
              <Page file={file} index={0} />
            ) : slides ? (
              <>
                <div className="flex gap-2 overflow-auto mb-3">
                  {Array.from({ length: pages }, (_, i) => (
                    <button
                      key={i}
                      className="w-24 shrink-0"
                      aria-label={"跳至第 " + (i + 1) + " 页"}
                      onClick={() => jump(i)}
                    >
                      <Page file={selected} index={i} thumb />
                      {i + 1}
                    </button>
                  ))}
                </div>
                {pages > 0 && (
                  <Page key={slide} file={selected} index={slide} />
                )}
              </>
            ) : (
              Array.from({ length: pages }, (_, i) => (
                <div key={i} className="mb-3">
                  <Page file={selected} index={i} />
                </div>
              ))
            )}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
