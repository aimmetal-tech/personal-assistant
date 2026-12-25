import re
from datetime import date, datetime, time
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter, range_boundaries

from assistant import AssistantError

PREFIX = "excel"
KIND = "xlsx"
ACTIONS = {
    "read": "分页读取工作表与公式",
    "analyze": "按区域汇总数值和分组",
    "create": "新建工作簿",
    "template": "套用表格模板",
    "edit": "修改单元格、格式、公式",
    "chart": "添加原生图表",
    "validate": "检查公式引用与错误值",
}


def open_file(path):
    if path is None:
        return Workbook()
    with ZipFile(path) as z:
        for name in z.namelist():
            if name.startswith("xl/drawings/drawing") and re.search(
                rb"<(?:\w+:)?(?:sp|grpSp|cxnSp)\b", z.read(name)
            ):
                raise AssistantError("工作簿包含可能丢失的绘图对象，请先移除复杂形状")
    if hasattr(path, "seek"):
        path.seek(0)
    return load_workbook(path, rich_text=True)


def bounds(area):
    a, b, c, d = range_boundaries(area)
    if (
        None in (a, b, c, d)
        or not (1 <= a <= c <= 16384 and 1 <= b <= d <= 1048576)
        or (c - a + 1) * (d - b + 1) > 50000
    ):
        raise AssistantError("请指定最多 50000 个单元格的矩形范围")
    return a, b, c, d


def sheet(book, params):
    return book[params["sheet"]] if params.get("sheet") else book.active


def display(value):
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if value is None or isinstance(value, (str, float, int)):
        return value
    return str(value)


def inspect(book, action, params):
    if action == "validate":
        errors = []
        formulas = 0
        for ws in book:
            for cell in ws._cells.values():
                if cell.data_type == "f":
                    formulas += 1
                if cell.data_type == "e" or (cell.data_type == "f" and "#REF!" in str(cell.value)):
                    errors.append(ws.title + "!" + cell.coordinate)
        return {
            "errors": errors[:30],
            "formulas": formulas,
            "sheets": book.sheetnames,
            "charts": sum(len(w._charts) for w in book),
        }
    ws = sheet(book, params)
    area = params.get("range", "A1:J20")
    a, b, c, d = bounds(area)
    rows = ws.iter_rows(min_row=b, max_row=d, min_col=a, max_col=c, values_only=True)
    if action == "analyze":
        group = params.get("group")
        column = params.get("column", c - a)
        result = {}
        for row in rows:
            key = str(row[group]) if group is not None else "全部"
            value = row[column]
            if type(value) not in (float, int):
                continue
            stats = result.setdefault(key, {"count": 0, "sum": 0})
            stats["sum"] += value
            stats["count"] += 1
            stats["mean"] = stats["sum"] / stats["count"]
        return result
    return {
        "sheets": book.sheetnames,
        "sheet": ws.title,
        "range": area,
        "rows": [[display(x) for x in r] for r in rows],
    }


def apply(book, action, params, image):
    if action == "chart":
        ws = sheet(book, params)
        a, b, c, d = bounds(params["range"])
        if c == a or d == b:
            raise AssistantError("图表须含标题行和类别列")
        chart = {"line": LineChart, "bar": BarChart}[params.get("type", "bar")]()
        chart.title = params["title"]
        chart.add_data(
            Reference(ws, min_row=b, max_row=d, min_col=a + 1, max_col=c), titles_from_data=True
        )
        chart.set_categories(Reference(ws, min_col=a, min_row=b + 1, max_row=d))
        anchor = params.get("anchor", "H2")
        bounds(anchor)
        ws.add_chart(chart, anchor)
        return
    if not params.get("sheets"):
        raise AssistantError("请指定工作表")
    for n, spec in enumerate(params["sheets"]):
        name = spec["name"]
        if action == "create" and n == 0:
            ws = book.active
            ws.title = name
        elif name in book.sheetnames:
            if spec.get("new") or action == "create":
                raise AssistantError("工作表名称已存在")
            ws = book[name]
        else:
            if action != "create" and not spec.get("new"):
                raise AssistantError("工作表不存在，请核对名称")
            ws = book.create_sheet(name)
        for row in spec.get("rows", []):
            if not isinstance(row, list) or not row or len(row) > 16384:
                raise AssistantError("表格行格式无效")
            ws.append(row)
            for cell in ws[ws.max_row]:
                if cell.data_type == "f":
                    cell.data_type = "s"
        for coord, entry in spec.get("cells", {}).items():
            bounds(coord)
            cell = ws[coord]
            if "formula" in entry:
                formula = entry["formula"]
                if not formula.startswith("=") or re.search(
                    r"[|\[\]]|(?:WEBSERVICE|HYPERLINK|RTD|DDE|IMAGE|CALL|REGISTER\.ID)\s*\(",
                    formula,
                    re.IGNORECASE,
                ):
                    raise AssistantError("仅支持工作簿内部公式")
                cell.value = formula
            elif "value" in entry:
                cell.value = entry["value"]
                if cell.data_type == "f":
                    cell.data_type = "s"
            if "format" in entry:
                cell.number_format = entry["format"]
        if spec.get("header", action == "create"):
            for cell in ws[1]:
                cell.fill = PatternFill("solid", fgColor="334987")
                cell.font = Font(bold=True, color="FFFFFF")
            ws.freeze_panes = "A2"
            for i in range(1, min(100, ws.max_column) + 1):
                ws.column_dimensions[get_column_letter(i)].width = 18
        for key, width in spec.get("widths", {}).items():
            ws.column_dimensions[key].width = width
        if "highlight" in spec:
            rule = spec["highlight"]
            bounds(rule["range"])
            ws.conditional_formatting.add(
                rule["range"],
                CellIsRule(
                    operator="greaterThan",
                    formula=[str(float(rule["above"]))],
                    fill=PatternFill("solid", fgColor="BBE7D7"),
                ),
            )
