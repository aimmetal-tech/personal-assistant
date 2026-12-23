from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from assistant import AssistantError

PREFIX = "word"
KIND = "docx"
ACTIONS = {
    "read": "读取段落、样式与表格",
    "create": "创建 Word",
    "edit": "定向修改 Word，另存版本",
    "template": "用模板生成新文档",
    "validate": "检查结构与表格宽度",
}


def open_file(path):
    doc = Document(path)
    if path is None:
        style = doc.styles["Normal"]
        style.font.name = "Source Han Sans SC"
        style.font.size = Pt(11)
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "思源黑体")
    return doc


def inspect(doc, action, params):
    if action == "validate":
        width = (
            doc.sections[-1].page_width
            - doc.sections[-1].left_margin
            - doc.sections[-1].right_margin
        )
        return {
            "paragraphs": len(doc.paragraphs),
            "tables": len(doc.tables),
            "wide_tables": [
                i
                for i, t in enumerate(doc.tables)
                if sum(c.width or 0 for c in t.columns) > width + 20000
            ][:20],
        }
    start = int(params.get("start", 0))
    limit = max(1, min(30, int(params.get("limit", 12))))
    if "table" in params:
        return [
            [c.text for c in r.cells]
            for r in doc.tables[params["table"]].rows[start : start + limit]
        ]
    return {
        "paragraphs": [
            [i, p.style.name, p.text]
            for i, p in enumerate(doc.paragraphs[start : start + limit], start)
        ],
        "tables": [[len(t.rows), len(t.columns)] for t in doc.tables[:30]],
    }


def apply(doc, action, params, image):
    if not params.get("blocks"):
        raise AssistantError("请提供 blocks")
    for block in params["blocks"]:
        kind = block["type"]
        if kind == "table":
            rows = block["rows"]
            if not rows or not rows[0] or any(len(r) != len(rows[0]) for r in rows):
                raise AssistantError("表格各行列数应相同")
            table = doc.add_table(rows=len(rows), cols=len(rows[0]))
            if "Table Grid" in doc.styles:
                table.style = "Table Grid"
            for r, values in zip(table.rows, rows, strict=True):
                for cell, value in zip(r.cells, values, strict=True):
                    cell.text = str(value)
        elif kind == "cell":
            index, row, col = block["table"], block["row"], block["col"]
            if min(index, row, col) < 0 or index >= len(doc.tables):
                raise AssistantError("表格索引越界")
            table = doc.tables[index]
            if row >= len(table.rows) or col >= len(table.columns):
                raise AssistantError("行列越界")
            table.cell(row, col).text = block["text"]
        elif kind == "image":
            doc.add_picture(image(block["id"]), width=Cm(block.get("width", 12)))
        elif kind == "break":
            doc.add_page_break()
        elif kind in ("paragraph", "heading", "replace"):
            if kind == "replace":
                if block["index"] < 0:
                    raise AssistantError("段落索引越界")
                p = doc.paragraphs[block["index"]]
                if "text" in block:
                    p.text = block["text"]
            elif kind == "heading":
                p = doc.add_heading(block["text"], block.get("level", 1))
            else:
                p = doc.add_paragraph(block["text"])
            if "style" in block:
                p.style = block["style"]
            for run in p.runs:
                if "bold" in block:
                    run.bold = block["bold"]
                if "size" in block:
                    run.font.size = Pt(block["size"])
                if "font" in block:
                    run.font.name = block["font"]
                    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), block["font"])
        else:
            raise AssistantError("未知 Word 元素")
