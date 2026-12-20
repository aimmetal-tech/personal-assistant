"""Resolve optional Web recommendations against live, independent sources."""

import json
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from difflib import SequenceMatcher

import numpy as np

from assistant.evidence import keywords, snapshot
from assistant.memory import task_only
from assistant.timeline import reader

WHY = re.compile(
    r"(?:你)?(?:为什么(?:会)?(?:这么|这样|如此)?(?:建议|推荐|说|判断)?|为什么给出这[条个]建议|(?:有|根据)什么依据|(?:你|这条建议|这个建议|上次建议|它)?的?(?:依据|来源|理由)(?:是什么|有哪些|呢)?|根据什么|怎么知道的?|从哪里?知道的?)[呢吗？?。]*"
)
WRITE = re.compile(
    "创建|添加|新增|保存|记录|记住|忘掉|忘记|完成待办|改成|改到|修改|帮我安排|安排一下"
)
STUDY = re.compile(
    "^(?:我|你|觉得|请|建议|帮我|推荐|最近|接下来|下一步|应该|优先|该|今天|明天|可以|先|要|能|再|现在|适合)*复习(?:什么|哪些|哪部分|哪一块|啥)[呢吗？?。]*$"
)


@dataclass
class Support:
    signature: str
    conclusion: str
    inferred: bool
    sources: list
    quotes: list

    def labels(self):
        return list(dict.fromkeys(src.label for src in self.sources))

    def prompt(self):
        return {
            "线索" if self.inferred else "归纳": self.conclusion,
            "依据": [[s.label, q] for s, q in zip(self.sources, self.quotes, strict=True)],
        }


def business_matches(query, titles):
    """Resolve names using source titles, including completed records."""
    spans = defaultdict(lambda: defaultdict(set))
    query = query.casefold()
    for origin, title in titles.items():
        kind = origin.split(":", 1)[0]
        for _, start, length in SequenceMatcher(
            None, title.casefold(), query, autojunk=False
        ).get_matching_blocks():
            end = start + length
            if length >= 2 and keywords(query[start:end]):
                spans[kind][start, end].add(origin)

    resolved = defaultdict(set)
    matching_kinds = set(spans)
    for mentions in spans.values():
        for (start, end), origins in mentions.items():
            # A contained span can match a shared prefix or a generic task name.
            if len(origins) == 1 and not any(
                left <= start and end <= right and (left, right) != (start, end)
                for left, right in mentions
            ):
                resolved[start, end].update(origins)

    strengths = {
        (start, end): (end - start, len({origin.split(":", 1)[0] for origin in origins}))
        for (start, end), origins in resolved.items()
    }
    strongest = max(strengths.values(), default=(0, 0))
    targets = [span for span, strength in strengths.items() if strength == strongest]
    anchors = set().union(*(resolved[span] for span in targets))
    # Shorter titles can still refer to the same object if they match its name
    # in the question. A disjoint match may be the requested field, not a name.
    preferred = {
        origin
        for (start, end), origins in resolved.items()
        if any(start < right and left < end for left, right in targets)
        for origin in origins
    }
    competing = {
        origin for origin in titles if origin.split(":", 1)[0] in matching_kinds
    } - preferred
    return anchors, competing


def select(timeline, query, vector, model, trace, *, now=None):
    """Only the optional derived store can fail independently of normal chat."""
    path = timeline.root / "dreams.sqlite"
    trace["explaining"] = False
    if task_only(query) or WRITE.search(query) or re.search("查[看找询]|列出|显示|读一下", query):
        trace["dreams"] = "skipped"
        return []
    previous = timeline.last_advice() if WHY.fullmatch(query.strip()) else set()
    trace["explaining"] = bool(previous)
    if not path.exists():
        trace["dreams"] = "offline"
        return []
    now = time.time() if now is None else now
    try:
        with closing(reader(path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT * FROM insights WHERE model=? AND (until IS NULL OR until>?)
                                 ORDER BY rowid DESC""",
                (model, now),
            ).fetchall()
            last = db.execute("SELECT status FROM runs ORDER BY started DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        trace["dreams"] = "unavailable"
        return []
    trace["dreams"] = last[0] if last else "empty"
    selected = []
    if not rows:
        return []
    titles = {}
    sources = snapshot(timeline.root, now, titles=titles)
    anchors, competing = business_matches(query, titles) if not previous else (set(), set())
    words = keywords(query)
    for row in rows:
        signature = row["signature"]
        if previous and signature not in previous:
            continue
        try:
            refs = json.loads(row["refs"])
            values = np.frombuffer(row["embedding"], dtype=np.float32)
            if values.shape != vector.shape or not np.isfinite(values).all():
                trace["dreams"] = "incompatible"
                continue
            if not all(
                k in sources and sources[k].revision == rev and q in sources[k].text
                for k, (rev, q) in refs.items()
            ):
                continue
            items = [sources[k] for k in refs]
            quotes = [q for _, q in refs.values()]
        except (ValueError, TypeError, AttributeError):
            trace["dreams"] = "invalid"
            continue
        origins = {item.origin for item in items}
        if (anchors or competing) and (not origins & anchors or origins & competing):
            continue
        matches = words.intersection(keywords(row["conclusion"]).union(*(s.words() for s in items)))
        semantic = float(vector @ values)
        study = STUDY.fullmatch(query) and any(
            re.search("错题|复盘|复习|学习", s.text) for s in items
        )
        if not previous and not study and (not matches or semantic < 0.45):
            continue
        support = Support(signature, row["conclusion"], bool(row["inferred"]), items, quotes)
        selected.append((semantic + min(len(matches), 3) * 0.1, support))
    return [s for _, s in sorted(selected, key=lambda pair: pair[0], reverse=True)[:2]]
