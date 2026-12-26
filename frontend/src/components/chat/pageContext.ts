import type { DTO } from "@/api/client";
export type Location = DTO["Location"];
export type PreviewLocation = DTO["Preview"];
export type PageContext = DTO["PageContext"];

export function visibleMessages(log: HTMLElement, overlap: number) {
  const { top, bottom } = log.getBoundingClientRect();
  const seen = new Map<string, Location>();
  for (const element of log.querySelectorAll<HTMLElement>(
    "[data-message-role]",
  )) {
    const seq = Number(element.closest<HTMLElement>("[data-seq]")?.dataset.seq);
    const box = element.getBoundingClientRect();
    if (
      !seq ||
      !box.height ||
      box.bottom <= top + overlap ||
      box.top >= bottom - overlap
    )
      continue;
    const role = element.dataset.messageRole as Location["role"];
    seen.set(seq + role, { seq, role });
  }
  return [...seen.values()].slice(-32);
}

export function visiblePage(panel: HTMLElement) {
  const frame = panel.getBoundingClientRect();
  let area = 0,
    page = 0;
  for (const img of panel.querySelectorAll<HTMLImageElement>(
    "img[data-page]",
  )) {
    if (!img.naturalWidth) continue;
    const box = img.getBoundingClientRect();
    const height = Math.max(
      0,
      Math.min(frame.bottom, box.bottom, innerHeight) -
        Math.max(frame.top, box.top, 0),
    );
    const width = Math.max(
      0,
      Math.min(frame.right, box.right, innerWidth) -
        Math.max(frame.left, box.left, 0),
    );
    if (height * width > area) {
      area = height * width;
      page = Number(img.dataset.page);
    }
  }
  return page;
}
