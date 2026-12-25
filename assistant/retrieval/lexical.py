"""Pure-Python Chinese lexical segmentation, identifier extraction, safe FTS5 MATCH, and chunking."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

# Compact high-frequency Chinese vocabulary for bidirectional maximum matching.
# Per-account labels and proper nouns are always merged dynamically at call time.
COMMON_WORDS: frozenset[str] = frozenset(
    {
        # Time & calendar
        "今天",
        "明天",
        "后天",
        "昨天",
        "前天",
        "今晚",
        "明早",
        "今早",
        "早上",
        "上午",
        "中午",
        "下午",
        "傍晚",
        "晚上",
        "夜间",
        "凌晨",
        "半夜",
        "清晨",
        "早晨",
        "午休",
        "晚间",
        "平时",
        "通常",
        "一般",
        "每天",
        "每周",
        "每月",
        "每年",
        "工作日",
        "周末",
        "周一",
        "周二",
        "周三",
        "周四",
        "周五",
        "周六",
        "周日",
        "星期",
        "下周",
        "上周",
        "本周",
        "下月",
        "上月",
        "本月",
        "今年",
        "明年",
        "去年",
        "一月",
        "二月",
        "三月",
        "四月",
        "五月",
        "六月",
        "七月",
        "八月",
        "九月",
        "十月",
        "十一月",
        "十二月",
        "一点",
        "两点",
        "三点",
        "四点",
        "五点",
        "六点",
        "七点",
        "八点",
        "九点",
        "十点",
        "十一点",
        "十二点",
        "半小时",
        "小时",
        "分钟",
        "时间",
        "时长",
        "日期",
        "时刻",
        "截止",
        "期限",
        "有效期",
        "准时",
        "改期",
        "推迟",
        "提前",
        # Assistant domain & actions
        "日程",
        "待办",
        "笔记",
        "提醒",
        "备忘",
        "计划",
        "安排",
        "任务",
        "事项",
        "清单",
        "偏好",
        "习惯",
        "默认",
        "规则",
        "要求",
        "约束",
        "目标",
        "背景",
        "资料",
        "信息",
        "记忆",
        "遗忘",
        "忘掉",
        "忘记",
        "删除",
        "清除",
        "移除",
        "撤销",
        "取消",
        "保留",
        "新建",
        "创建",
        "添加",
        "修改",
        "更新",
        "调整",
        "查询",
        "查找",
        "搜索",
        "检索",
        "查看",
        "读取",
        "列出",
        "完成",
        "未完成",
        "尚未",
        "进度",
        "状态",
        "结果",
        "原因",
        "依据",
        "来源",
        "建议",
        "结论",
        "线索",
        "归纳",
        "日报",
        "资讯",
        "新闻",
        "文章",
        "订阅",
        "摘要",
        "汇总",
        "推送",
        "关注",
        "领域",
        "兴趣",
        "爱好",
        "题材",
        "方向",
        "对话",
        "聊天",
        "日常",
        "闲聊",
        "普通",
        "历史",
        "消息",
        "记录",
        "附件",
        "文件",
        "图片",
        "文档",
        "表格",
        "幻灯片",
        "预览",
        "版本",
        "引用",
        "助理",
        "设置",
        "配置",
        "模型",
        "服务商",
        "密钥",
        "验证",
        "测试",
        "连接",
        "重试",
        "恢复",
        "重置",
        # Study, CS, courses & knowledge
        "学习",
        "复习",
        "预习",
        "刷题",
        "做题",
        "错题",
        "复盘",
        "总结",
        "练习",
        "训练",
        "准备",
        "考试",
        "面试",
        "答辩",
        "课程",
        "课表",
        "作业",
        "实验",
        "论文",
        "报告",
        "教材",
        "讲义",
        "大纲",
        "章节",
        "难点",
        "重点",
        "考点",
        "算法",
        "动态规划",
        "动规",
        "数据结构",
        "状态转移",
        "背包",
        "图论",
        "最短路",
        "二叉树",
        "红黑树",
        "链表",
        "数组",
        "哈希",
        "排序",
        "二分",
        "贪心",
        "回溯",
        "递归",
        "分治",
        "前缀和",
        "滑动窗口",
        "双指针",
        "计算机",
        "操作系统",
        "数据库",
        "网络",
        "编译器",
        "分布式",
        "微服务",
        "并发",
        "多线程",
        "异步",
        "内存",
        "索引",
        "机器学习",
        "深度学习",
        "人工智能",
        "大模型",
        "向量",
        "嵌入",
        "重排",
        "混合检索",
        "词法",
        "语义",
        "分词",
        "前端",
        "后端",
        "全栈",
        "架构",
        "设计",
        "开发",
        "调试",
        "部署",
        "运维",
        "安全",
        "隐私",
        "加密",
        "容器",
        "数学",
        "微积分",
        "线性代数",
        "概率论",
        "离散数学",
        "统计",
        "物理",
        "化学",
        "生物",
        "天文",
        "地理",
        "文学",
        "英语",
        "法语",
        "日语",
        "德语",
        "语文",
        "阅读",
        "写作",
        "听力",
        "口语",
        "翻译",
        "单词",
        "语法",
        "四级",
        "六级",
        "雅思",
        "托福",
        # Projects, hobbies & daily life
        "项目",
        "方案",
        "需求",
        "评审",
        "会议",
        "访谈",
        "汇报",
        "沟通",
        "协作",
        "排期",
        "里程碑",
        "上线",
        "发布",
        "音乐",
        "练琴",
        "古琴",
        "钢琴",
        "吉他",
        "小提琴",
        "陶笛",
        "排练",
        "彩排",
        "独奏",
        "四重奏",
        "演出",
        "音乐会",
        "陶艺",
        "拉坯",
        "修坯",
        "上釉",
        "烧窑",
        "木雕",
        "摄影",
        "绘画",
        "画画",
        "书法",
        "朗诵",
        "电影",
        "看展",
        "海报",
        "折页",
        "打样",
        "纸张",
        "棉纸",
        "竹纸",
        "影展",
        "画展",
        "布展",
        "布置",
        "展架",
        "颜色",
        "勘景",
        "集合点",
        "骑行",
        "徒步",
        "跑步",
        "游泳",
        "健身",
        "瑜伽",
        "散步",
        "热身",
        "登山",
        "旅行",
        "出差",
        "通勤",
        "领物",
        "储物柜",
        "曲奇",
        "蛋糕",
        "烘焙",
        "试做",
        "包装",
        "代号",
        "咖啡",
        "饮品",
        "早餐",
        "午餐",
        "晚餐",
        "饮食",
        "忌口",
        "不吃辣",
        "口述史",
        "老照片",
        "归档",
        "档案盒",
        "编号",
        "话剧",
        "舞剧",
        "道具箱",
        "标识",
        "贴纸",
        "说明",
        # Places & common compounds (avoiding classic 2-gram false positives)
        "南京市",
        "南京",
        "北京市",
        "北京",
        "上海市",
        "上海",
        "深圳市",
        "深圳",
        "杭州市",
        "杭州",
        "长江大桥",
        "长江",
        "大桥",
        "市长",
        "公园",
        "学校",
        "医院",
        "图书馆",
        "博物馆",
        "实验室",
        "办公室",
        "会议室",
        "排练室",
        # Common verbs / adjectives / conjunctions
        "开始",
        "结束",
        "继续",
        "暂停",
        "停止",
        "进行",
        "执行",
        "处理",
        "解决",
        "分析",
        "对比",
        "比较",
        "选择",
        "推荐",
        "需要",
        "必须",
        "应该",
        "可以",
        "能够",
        "已经",
        "正在",
        "最近",
        "近期",
        "之后",
        "之前",
        "以后",
        "以前",
        "当前",
        "现在",
        "相关",
        "相同",
        "不同",
        "重要",
        "主要",
        "具体",
        "详细",
        "简单",
        "复杂",
        "完整",
        "精确",
        "准确",
        "有效",
        "失效",
        "问题",
        "情况",
        "方式",
        "方法",
        "办法",
        "策略",
        "思路",
        "步骤",
        "细节",
        "内容",
        "正文",
        "标题",
        "主题",
        "话题",
        "对象",
    }
)

# Standalone single Chinese characters that carry almost no lexical search signal.
STOP_CHARS: frozenset[str] = frozenset(
    "的了在是我你他她它们这那个和与或也都就把被给让向从到为以对于中上下不没很太吗呢吧啊呀哦嗯请帮想要会能可有无着过地得"
)

_MAX_DICT_LEN = max(len(w) for w in COMMON_WORDS)

# Patterns for extraction
_QUOTED_RE = re.compile(r"[「《“\"]([^」》”\"\n]{1,60})[」》”\"]")
_TIME_RE = re.compile(r"(?<![0-9])([01]?\d|2[0-3]):([0-5]\d)(?![0-9])")
# Course/entity codes: ASCII alphanumeric with both letter and digit (e.g. CS4417, Q731, v0.0.6)
_ALNUM_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]+[0-9][A-Za-z0-9._-]*|[0-9]+[A-Za-z][A-Za-z0-9._-]*)(?![A-Za-z0-9])"
)
# CJK term + alphanumeric discriminator suffix (e.g. 微积分A, 物理B, 算法1)
_CJK_SUFFIX_RE = re.compile(r"([一-鿿]{2,8})([A-Za-z](?![A-Za-z])|[0-9]{1,2}(?![0-9]))")
# General token spans: CJK runs, times, hyphenated/dotted alnum words
_SPAN_RE = re.compile(
    r"[0-2]?\d:[0-5]\d|[一-鿿]+[A-Za-z0-9]?(?![A-Za-z0-9])|[一-鿿]+|[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*"
)


def _clean_lexicon(lexicon: Iterable[str] | None) -> tuple[frozenset[str], int]:
    if not lexicon:
        return frozenset(), 0
    cleaned = frozenset(
        item.strip().lower()
        for item in lexicon
        if isinstance(item, str) and 1 < len(item.strip()) <= 32
    )
    if not cleaned:
        return frozenset(), 0
    return cleaned, max(len(w) for w in cleaned)


def _mm_forward(run: str, vocab: set[str] | frozenset[str], max_len: int) -> list[str]:
    out: list[str] = []
    i = 0
    n = len(run)
    while i < n:
        matched = None
        end = min(n, i + max_len)
        for j in range(end, i + 1, -1):
            piece = run[i:j]
            if piece in vocab:
                matched = piece
                break
        if matched is not None:
            out.append(matched)
            i += len(matched)
        else:
            out.append(run[i])
            i += 1
    return out


def _mm_backward(run: str, vocab: set[str] | frozenset[str], max_len: int) -> list[str]:
    out: list[str] = []
    j = len(run)
    while j > 0:
        matched = None
        start = max(0, j - max_len)
        for i in range(start, j - 1):
            piece = run[i:j]
            if piece in vocab:
                matched = piece
                break
        if matched is not None:
            out.append(matched)
            j -= len(matched)
        else:
            out.append(run[j - 1])
            j -= 1
    out.reverse()
    return out


def _group_unknowns(pieces: list[str], account_lex: frozenset[str]) -> list[str]:
    """Group adjacent unknown 1-char CJK pieces into clean non-overlapping spans (no sliding pseudo-words)."""
    result: list[str] = []
    buf: list[str] = []

    def flush():
        if not buf:
            return
        span = "".join(buf)
        buf.clear()
        if len(span) == 1:
            if span not in STOP_CHARS:
                result.append(span)
            return
        if len(span) <= 4:
            result.append(span)
            if len(span) == 4:
                result.append(span[:2])
                result.append(span[2:])
            return
        # Non-overlapping 2-char chunks for long unknown spans
        for i in range(0, len(span), 2):
            chunk = span[i : i + 2]
            if len(chunk) == 2 or chunk not in STOP_CHARS:
                result.append(chunk)

    for p in pieces:
        if len(p) == 1 and "\u4e00" <= p <= "\u9fff":
            if p in STOP_CHARS:
                flush()
            else:
                buf.append(p)
        else:
            flush()
            result.append(p)
    flush()
    return result


def segment_cjk(
    run: str, account_lex: frozenset[str] = frozenset(), max_acct: int = 0
) -> list[str]:
    """Bidirectional maximum matching on a CJK run, prioritizing account-isolated lexicon."""
    if not run:
        return []
    if len(run) == 1:
        return [] if run in STOP_CHARS else [run]
    vocab = COMMON_WORDS | account_lex if account_lex else COMMON_WORDS
    max_len = max(_MAX_DICT_LEN, max_acct)
    fwd = _mm_forward(run, vocab, max_len)
    bwd = _mm_backward(run, vocab, max_len)

    def score(tokens: list[str]) -> tuple[int, int, int]:
        # Fewer tokens is better, more account lexicon hits is better, fewer singletons is better.
        acct_hits = sum(1 for t in tokens if t in account_lex) if account_lex else 0
        singles = sum(1 for t in tokens if len(t) == 1)
        return (len(tokens), -acct_hits, singles)

    chosen = fwd if score(fwd) <= score(bwd) else bwd
    return _group_unknowns(chosen, account_lex)


def extract_quoted(text: str) -> list[str]:
    return [m.group(1).strip().lower() for m in _QUOTED_RE.finditer(text) if m.group(1).strip()]


def exact_identifiers(text: str, lexicon: Iterable[str] | None = None) -> set[str]:
    """Extract high-specificity codes, course IDs, suffixed names, and quoted proper nouns."""
    if not text:
        return set()
    ids: set[str] = set()
    for m in _ALNUM_CODE_RE.finditer(text):
        token = m.group(0).lower()
        # Exclude plain date/time fragments like 2026-09 (pure digits + punctuation already won't match)
        if any(c.isalpha() for c in token) and any(c.isdigit() for c in token):
            ids.add(token)
    for m in _CJK_SUFFIX_RE.finditer(text):
        ids.add((m.group(1) + m.group(2)).lower())
    for q in extract_quoted(text):
        if len(q) >= 2:
            ids.add(q)
    if lexicon:
        lowered = text.lower()
        for item in lexicon:
            term = item.strip().lower()
            if len(term) >= 2 and term in lowered:
                ids.add(term)
    return ids


def tokenize(text: str, lexicon: Iterable[str] | None = None) -> list[str]:
    """Tokenize Chinese + English + codes + times into clean lexical tokens for FTS5."""
    if not text:
        return []
    acct_lex, max_acct = _clean_lexicon(lexicon)
    quoted = extract_quoted(text)

    tokens: list[str] = []
    lowered = text.lower()

    # Preserve normalized time tokens (e.g. 9:00 and 09:00 both emit t0900).
    for m in _TIME_RE.finditer(lowered):
        hh = int(m.group(1))
        mm = int(m.group(2))
        tokens.append(f"t{hh:02d}{mm:02d}")

    # Preserve CJK + discriminator suffix compounds (e.g. 微积分a) so 微积分A != 微积分B.
    for m in _CJK_SUFFIX_RE.finditer(text):
        compound = (m.group(1) + m.group(2)).lower()
        tokens.append(compound)

    # Emit exact quoted terms and account-lexicon matches found verbatim.
    for q in quoted:
        if len(q) >= 2 and " " not in q:
            tokens.append(q)
    if acct_lex:
        for term in acct_lex:
            if term in lowered and " " not in term:
                tokens.append(term)

    for m in _SPAN_RE.finditer(lowered):
        span = m.group(0)
        if ":" in span:
            continue
        if "\u4e00" <= span[0] <= "\u9fff":
            # Split off optional trailing single ASCII letter/digit
            if not ("\u4e00" <= span[-1] <= "\u9fff"):
                cjk_part = span[:-1]
                suffix = span[-1]
                tokens.append(cjk_part + suffix)
                tokens.extend(segment_cjk(cjk_part, acct_lex, max_acct))
                if acct_lex:
                    for sub in segment_cjk(cjk_part):
                        if sub not in tokens:
                            tokens.append(sub)
                tokens.append(suffix)
            else:
                seg = segment_cjk(span, acct_lex, max_acct)
                tokens.extend(seg)
                if acct_lex:
                    base_seg = segment_cjk(span)
                    for sub in base_seg:
                        if sub not in seg:
                            tokens.append(sub)
        else:
            tokens.append(span)
            if any(sep in span for sep in (".", "_", "-")):
                for part in re.split(r"[._-]+", span):
                    if part and part != span:
                        tokens.append(part)

    # Filter out empty/whitespace-only tokens
    return [t for t in tokens if t and not t.isspace()]


def index_text(text: str, lexicon: Iterable[str] | None = None) -> str:
    """Format tokenized text for storage in an FTS5 column."""
    return " ".join(tokenize(text, lexicon=lexicon))


def fts_match(
    query: str,
    lexicon: Iterable[str] | None = None,
    *,
    limit: int = 64,
    operator: str = "OR",
) -> str:
    """Build a safe FTS5 MATCH expression immune to syntax errors and reserved operators."""
    if not query or not query.strip():
        return ""
    tokens = list(dict.fromkeys(tokenize(query, lexicon=lexicon)))[:limit]
    if not tokens:
        return ""
    op = " AND " if operator.upper() == "AND" else " OR "
    quoted = []
    for tok in tokens:
        # Remove control chars and escape quotes for FTS5 literal phrase tokens.
        clean = "".join(ch for ch in tok if ch.isprintable() and ch not in "\r\n\t")
        if not clean:
            continue
        escaped = clean.replace('"', '""')
        quoted.append(f'"{escaped}"')
    return op.join(quoted)


@dataclass(frozen=True)
class Chunk:
    index: int
    start: int
    end: int
    text: str


def chunk_text(text: str, *, size: int = 600, overlap: int = 80) -> list[Chunk]:
    """Split long text into ~size-char chunks with ~overlap-char overlap on natural boundaries."""
    if not text:
        return [Chunk(0, 0, 0, "")]
    if len(text) <= size:
        return [Chunk(0, 0, len(text), text)]
    chunks: list[Chunk] = []
    n = len(text)
    start = 0
    idx = 0
    step_min = max(1, size - overlap)
    while start < n:
        target = min(n, start + size)
        end = target
        if target < n:
            # Prefer breaking on paragraph or sentence boundaries near target.
            window_start = max(start + step_min // 2, target - 120)
            best = -1
            for sep in ("\n\n", "\n", "。", "！", "？", ". ", "；", "; "):
                pos = text.rfind(sep, window_start, target)
                if pos != -1:
                    best = max(best, pos + len(sep))
            if best > start:
                end = best
        chunks.append(Chunk(idx, start, end, text[start:end]))
        idx += 1
        if end >= n:
            break
        next_start = max(start + 1, end - overlap)
        start = next_start
    return chunks
