import unicodedata
from itertools import combinations

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

from assistant import AssistantError

PREFIX = "ppt"
KIND = "pptx"
ACTIONS = {
    "read": "读取页面与形状编号",
    "create": "创建幻灯片",
    "edit": "按页、元素编辑并另存",
    "template": "复用指定模板与母版",
    "validate": "检查页面重叠、越界、文本容量",
}


def open_file(path):
    deck = Presentation(path)
    if path is None:
        deck.slide_width = Inches(13.333)
        deck.slide_height = Inches(7.5)
    return deck


def inspect(deck, action, params):
    if action == "read":
        start = int(params.get("start", 0))
        return {
            "layouts": [l.name for l in deck.slide_layouts],
            "pages": len(deck.slides),
            "slides": [
                [
                    i,
                    [
                        [j, s.text if s.has_text_frame else s.name]
                        for j, s in enumerate(slide.shapes)
                    ],
                ]
                for i, slide in enumerate(deck.slides)
                if start <= i < start + min(10, int(params.get("limit", 3)))
            ],
        }
    warnings = []
    for n, slide in enumerate(deck.slides):
        boxes = []
        for i, s in enumerate(slide.shapes):
            if None in (s.left, s.top, s.width, s.height):
                continue
            a, b, c, d = s.left, s.top, s.left + s.width, s.top + s.height
            if min(a, b) < 0 or c > deck.slide_width + 100 or d > deck.slide_height + 100:
                warnings.append([n, i, "越界"])
            if s.has_text_frame and s.text:
                boxes.append((i, a, b, c, d))
                height = 0
                for p in s.text_frame.paragraphs:
                    size = p.font.size or Pt(18)
                    units = sum(
                        1 if unicodedata.east_asian_width(t) in "WF" else 0.55 for t in p.text
                    )
                    height += max(1, int(units * size / max(1, s.width)) + 1) * size * 1.15
                if height > s.height:
                    warnings.append([n, i, "文字可能溢出"])
            elif s.shape_type == 13:
                boxes.append((i, a, b, c, d))
        for left, right in combinations(boxes, 2):
            if min(left[3], right[3]) > max(left[1], right[1]) and min(left[4], right[4]) > max(
                left[2], right[2]
            ):
                warnings.append([n, left[0], right[0], "疑似重叠"])
        if len(warnings) >= 25:
            break
    return {"pages": len(deck.slides), "warnings": warnings[:25]}


def apply(deck, action, params, image):
    if not params.get("slides"):
        raise AssistantError("请提供 slides")
    w, h = deck.slide_width, deck.slide_height
    for item in params["slides"]:
        if "index" in item:
            if item["index"] < 0:
                raise AssistantError("幻灯片索引越界")
            slide = deck.slides[item["index"]]
        else:
            layout = item.get(
                "layout",
                next(
                    (
                        i
                        for i, l in enumerate(deck.slide_layouts)
                        if len(l.placeholders) == 0 or l.name == "Blank"
                    ),
                    len(deck.slide_layouts) - 1,
                ),
            )
            slide = deck.slides.add_slide(deck.slide_layouts[layout])
        if "title" in item:
            title = next((s for s in slide.shapes if s.name == "Kuakua Title"), slide.shapes.title)
            if title is None:
                title = slide.shapes.add_textbox(
                    int(0.06 * w), int(0.07 * h), int(0.88 * w), int(0.14 * h)
                )
                title.name = "Kuakua Title"
            title.text = item["title"]
            p = title.text_frame.paragraphs[0]
            p.font.size = Pt(30)
            p.font.bold = True
            p.font.color.rgb = RGBColor.from_string("293D74")
        if "body" in item:
            width = int(w * (0.49 if "image" in item else 0.86))
            shape = slide.shapes.add_textbox(int(0.06 * w), int(0.26 * h), width, int(0.64 * h))
            shape.text_frame.word_wrap = True
            shape.text = item["body"]
            for p in shape.text_frame.paragraphs:
                p.font.name = "Source Han Sans SC"
                p.font.size = Pt(19)
                p.space_after = Pt(10)
                p.font.color.rgb = RGBColor.from_string("384052")
        if "image" in item:
            pic = slide.shapes.add_picture(
                image(item["image"]), int(0.58 * w), int(0.26 * h), width=int(0.35 * w)
            )
            if pic.height > 0.62 * h:
                pic.width = int(pic.width * 0.62 * h / pic.height)
                pic.height = int(0.62 * h)
        for e in item.get("elements", []):
            if e["shape"] < 0:
                raise AssistantError("形状索引越界")
            shape = slide.shapes[e["shape"]]
            if "text" in e:
                if not shape.has_text_frame:
                    raise AssistantError("所选形状不是文本")
                shape.text = e["text"]
            for field in ("left", "top", "width", "height"):
                if field in e:
                    setattr(shape, field, Inches(e[field]))
            if "size" in e:
                for p in shape.text_frame.paragraphs:
                    p.font.size = Pt(e["size"])
