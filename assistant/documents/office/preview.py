"""Isolated LibreOffice conversion and serialized PDFium rendering."""

import io
import os
import threading

import httpx
import pypdfium2 as pdfium

from assistant import AssistantError
from assistant.documents import files

LOCK = threading.Lock()
CONVERT = threading.Lock()


def render(root, row, page=None, small=False):
    path = files.path(root, row)
    pdf = root / "files" / "previews" / (row["id"] + ".pdf")
    if not pdf.exists():
        with CONVERT:
            if not pdf.exists():
                url = os.environ.get("OFFICE_RENDER_URL")
                if not url:
                    raise AssistantError("文档预览服务未配置，仍可下载源文件")
                try:
                    with (
                        httpx.Client(trust_env=False, timeout=65) as client,
                        path.open("rb") as stream,
                    ):
                        response = client.post(
                            url.rstrip("/") + "/forms/libreoffice/convert",
                            files={"files": ("input." + row["kind"], stream)},
                            data={"singlePageSheets": "true"} if row["kind"] == "xlsx" else {},
                        )
                        response.raise_for_status()
                except httpx.HTTPError as exc:
                    raise AssistantError("文档转换失败，请下载原件或稍后重试") from exc
                if not response.content.startswith(b"%PDF-"):
                    raise AssistantError("预览结果无效")
                try:
                    with LOCK, pdfium.PdfDocument(response.content) as validated:
                        if not len(validated):
                            raise AssistantError("预览没有可用页面")
                except pdfium.PdfiumError as exc:
                    raise AssistantError("文档预览不完整") from exc
                if not path.exists():
                    raise AssistantError("文件已删除")
                pdf.parent.mkdir(parents=True, exist_ok=True)
                tmp = pdf.with_suffix(".tmp")
                tmp.write_bytes(response.content)
                tmp.replace(pdf)
    with LOCK, pdfium.PdfDocument(pdf) as doc:
        if page is not None:
            if not 0 <= page < len(doc):
                raise AssistantError("页码超出范围")
            sheet = doc[page]
            size = 280 if small else 1540
            bitmap = sheet.render(scale=min(2.0, size / max(sheet.get_size())))
            out = io.BytesIO()
            bitmap.to_pil().convert("RGB").save(out, "JPEG", quality=88)
            return out.getvalue()
        blank = []
        errors = []
        for i in range(min(100, len(doc))):
            item = doc[i]
            text = item.get_textpage().get_text_bounded()
            if (
                not text.strip()
                and item.render(scale=min(0.1, 300 / max(item.get_size())))
                .to_pil()
                .convert("L")
                .getextrema()[0]
                > 245
            ):
                blank.append(i + 1)
            if any(t in text for t in ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "###")):
                errors.append(i + 1)
            item.close()
        return {
            "pages": len(doc),
            "checked": min(100, len(doc)),
            "blank": blank,
            "errors": errors,
        }


def grid(root, row, sheet, start, col):
    from openpyxl import load_workbook

    from assistant.documents.office.excel import display

    book = load_workbook(files.path(root, row), read_only=True)
    try:
        if not (0 <= sheet < len(book.worksheets) and 0 <= start < 1048576 and 0 <= col < 16384):
            raise AssistantError("工作表范围错误")
        ws = book.worksheets[sheet]
        rows = ws.iter_rows(
            min_row=start + 1,
            max_row=min(start + 50, ws.max_row or 1048576),
            min_col=col + 1,
            max_col=min(col + 20, ws.max_column or 16384),
            values_only=True,
        )
        return {
            "names": [w.title for w in book.worksheets],
            "rows": [[str(display(v))[:500] if v is not None else "" for v in r] for r in rows],
            "height": ws.max_row or 0,
            "width": ws.max_column or 0,
        }
    finally:
        book.close()
