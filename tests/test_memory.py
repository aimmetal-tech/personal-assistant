import sqlite3

import numpy as np
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from assistant import memory
from assistant.context import compose
from assistant.graph import valid_history
from assistant.memory import Fact, Memory
from assistant.retrieval import Score, candidates, eligible, rank, terms


@pytest.mark.parametrize(
    "text",
    [
        "我平时早上 9 点复习。",
        "把我的默认复习时间改成下午 3 点。",
        "这次改到晚上八点，以后固定在上午十点。",
        "查一下今天的日程，顺便记住我不吃辣。",
        "把刚才的日程时长改为90分钟。忘掉我的复习时间。",
        "请忘掉我的早餐偏好。",
    ],
)
def test_long_term_and_mixed_requests_still_use_extractor(text):
    assert not memory.task_only(text)


async def test_task_only_turns_keep_source_checks(embeddings):
    store = Memory(":memory:", embeddings)
    for source, text in enumerate(
        [
            "请帮我看看今天的待办。",
            "把刚才的日程时长改为 90 分钟，其他不变。",
            "本次改为19:30",
            "把这条日程改成一个半小时",
        ]
    ):
        assert await store.observe(None, str(source), text, None) == ([], "")
        with pytest.raises(ValueError, match="同一消息 ID"):
            await store.observe(None, str(source), "查一下明天的日程", None)
    assert not store.active()
    store.close()


async def test_invalid_quote_corrected_once(embeddings):

    class Quoter:
        def __init__(self, fix):
            self.fix = fix
            self.stages = []

        async def ask(self, stage, *args):
            self.stages.append(stage)
            value = change("早上").model_dump()
            if stage == "extract" or not self.fix:
                value["evidence"] = "未出现的引用"
            return AIMessage(
                "",
                tool_calls=[
                    {
                        "id": "q",
                        "name": "record_facts",
                        "args": {"facts": [value], "clarify": ""},
                        "type": "tool_call",
                    }
                ],
            )

    store = Memory(":memory:", embeddings)
    invalid = Quoter(False)
    with pytest.raises(memory.UngroundedFact):
        await store.observe(invalid, "a", "早上", np.zeros(2))
    assert invalid.stages == ["extract", "repair"] and not store.active()
    fixed = Quoter(True)
    await store.observe(fixed, "b", "早上", np.zeros(2))
    assert fixed.stages == ["extract", "repair"] and len(store.active()) == 1
    store.close()


def change(value):
    return Fact(
        action="add" if value else "forget",
        key="学习时间",
        scope="通用",
        value=value,
        evidence=value or "忘掉",
        labels=["学习"],
    )


async def test_one_off_followup_instruction_does_not_become_a_preference(embeddings):
    quote = "没有默认时间先问我，不要从已有日程推断。"
    rule = change("用户要求在缺少时间时先询问用户").model_copy(
        update={"key": "时间确认方式", "evidence": quote}
    )
    store = Memory(":memory:", embeddings)
    request = "请安排下周二的天文课。" + quote
    assert await store.apply("a", request, [rule]) == []
    assert not store.active() and store.processed("a", request)
    mixed = "我通常早上学习。只在这周五改到晚上，" + quote
    await store.apply("b", mixed, [change("早上"), rule])
    assert await store.apply("mixed", "我习惯早上开会，明天访谈" + quote, [rule]) == []
    assert [r["value"] for r in store.active().values()] == ["早上"]
    assert store.db.execute("SELECT COUNT(*) FROM lexical").fetchone()[0] == 1
    with pytest.raises(memory.UngroundedFact):
        await store.apply("c", "请安排明天的天文课。", [rule])
    assert not store.processed("c", "请安排明天的天文课。")
    store.close()


@pytest.mark.parametrize("lead", ["记住这条规则：新建访谈时，", "请记住以下规则：\n", "从明天起，"])
async def test_explicit_followup_rule_and_later_forgetting_are_preserved(embeddings, lead):
    quote = "若缺地点请先询问我。"
    rule = change("新建访谈时，若缺地点先询问用户").model_copy(
        update={"key": "访谈地点确认", "evidence": quote}
    )
    store = Memory(":memory:", embeddings)
    await store.apply("a", lead + quote + "明天的访谈先留空。", [rule])
    assert len(store.active()) == 1
    assert await store.apply("echo", "这次按原规则，" + quote, [rule]) == []
    await store.apply(
        "b", "这次请忘掉这条规则：" + quote, [rule.model_copy(update={"action": "forget"})]
    )
    assert not store.active() and store.revoked_sources() == {"a", "echo", "b"}
    store.close()


@pytest.mark.parametrize(
    "text",
    [
        "明天访谈暂不定地点。若缺地点请先询问我，这条规则请记住。",
        "所有访谈若缺地点请先询问我。明天访谈暂不定地点。",
        "明天访谈先留空。所有访谈若缺地点请先询问我。",
        "从下周一起，若缺地点请先询问我。",
    ],
)
def test_explicit_instruction_survives_other_dated_tasks(text):
    rule = change("若缺地点请先询问我")
    assert not memory.temporary_clarification(text, rule)


async def test_restated_preference_keeps_source_and_is_forgotten(embeddings):
    store = Memory(":memory:", embeddings)
    original = "我平时早上学习"
    exception = "我平时早上学习，这次临时改到晚上八点。"
    await store.apply("a", original, [change("早上")])

    class Restatement:
        async def ask(self, stage, messages, *args):
            fact = change("早上").model_dump()
            return AIMessage(
                "",
                tool_calls=[
                    {"name": "record_facts", "id": "r", "args": {"facts": [fact], "clarify": ""}}
                ],
            )

    assert await store.observe(Restatement(), "b", exception, np.ones(2)) == ([], "")
    assert [r["source"] for r in store.active().values()] == ["a"]
    await store.apply("c", "忘掉学习时间", [change("")])
    history = [HumanMessage(original, id="a"), HumanMessage(exception, id="b")]
    assert not valid_history(history, {}, store.revoked_sources())
    store.close()


async def test_replays_and_duplicate_values_do_not_require_model_calls(embeddings):
    store = Memory(":memory:", embeddings)
    await store.apply("first", "早上", [change("早上")])

    async def fail(_):
        pytest.fail("重复值不应重新请求嵌入")

    embeddings.embed = fail
    assert await store.observe(None, "first", "早上", None) == ([], "")
    assert not await store.apply("again", "还是早上", [change("早上")])
    await store.apply("forget", "忘掉我早上学习的习惯", [change("")])
    history = [HumanMessage("忘掉我早上学习的习惯", id="forget"), AIMessage("已忘掉")]
    assert store.revoked_sources() == {"first", "again", "forget"}
    assert not valid_history(history, {}, store.revoked_sources())
    store.close()


async def test_source_ids_are_traced_but_not_sent_to_models(embeddings):
    store = Memory(":memory:", embeddings)
    await store.apply("private-id", "早上", [change("早上")])

    class Noop:
        async def ask(self, stage, messages, tools, choice):
            assert "private-id" not in messages[-1].text
            assert "学习时间" in messages[-1].text
            assert "title" not in tools[0]["input_schema"]
            return AIMessage(
                "",
                tool_calls=[
                    {"id": "x", "name": "record_facts", "args": {"facts": [], "clarify": ""}}
                ],
            )

    await store.observe(Noop(), "new", "学习内容", np.ones(2))
    entry = store.describe(next(iter(store.active().values())))
    ctx = await compose(None, [HumanMessage("学习")], [entry], "", 0, "", 0)
    assert ctx.selected == [1]
    assert "private-id" not in ctx.messages[0].text and "学习时间" in ctx.messages[0].text
    store.close()


async def test_revert_replay_forget_and_relearn(tmp_path, embeddings):
    store = Memory(tmp_path / "memory.sqlite", embeddings)
    for source, value in [
        ("t1", "早上"),
        ("t2", "晚上"),
        ("t3", "早上"),
        ("t2", "晚上"),
        ("t4", "早上"),
    ]:
        await store.apply(source, value, [change(value)])
    assert [r[0] for r in store.db.execute("SELECT value FROM facts ORDER BY id")] == [
        "早上",
        "晚上",
        "早上",
    ]
    assert [r["value"] for r in store.active().values()] == ["早上"]
    with pytest.raises(ValueError, match="依据"):
        await store.apply("t5", "没说过", [change("下午")])
    await store.apply("t6", "忘掉", [change("")])
    assert store.revoked_sources() == {"t1", "t2", "t3", "t4", "t6"}
    assert not store.active()
    assert not store.db.execute("SELECT * FROM lexical").fetchall()
    await store.apply("t1", "早上", [change("早上")])
    assert not store.active()
    await store.apply("t7", "早上", [change("早上")])
    assert len(store.active()) == 1
    store.close()


def test_selective_forgetting():
    history = [
        HumanMessage("喜欢早起", id="a"),
        AIMessage("好的"),
        HumanMessage("复习", id="b"),
        AIMessage("上午9时"),
        HumanMessage("另一个项目", id="c"),
    ]
    assert valid_history(history, {"b": ["a"]}, {"a"}) == [history[2], history[4]]
    assert valid_history(history, {"b": ["a"]}, {"unrelated"}) == history


def test_borderline_match_requires_both_signals_on_supported_model():
    model = "qwen3.7-text-embedding-flash"
    exact = Score(1, 0.48, 1, 1)
    assert eligible(exact, model)
    assert not eligible(exact, "qwen3-embedding:0.6b")
    assert not eligible(exact, "other")
    assert not eligible(Score(1, 0.48, 1, 0), model)
    assert not eligible(Score(1, 0.48, 0.7, 1), model)
    assert not eligible(Score(1, 0.44, 1, 1), model)
    assert eligible(Score(1, 0.50, 0, 0), model)


def test_rank_only_reorders_vector_candidates():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE lexical USING fts5(tokens)")
    docs = ["英语练习", "算法", "复习算法"]
    db.executemany(
        "INSERT INTO lexical(rowid,tokens) VALUES (?,?)",
        [(i, terms(s)) for i, s in enumerate(docs)],
    )
    pool = candidates(
        db,
        "复习算法",
        np.array([1, 0]),
        [0, 1, 2],
        np.array([[1, 0], [0.8, 0.6], [0, 1]]),
        {0: set(), 1: {"算法"}, 2: {"算法"}},
        limit=2,
    )
    assert [x.row_id for x in rank(pool, "vector")] == [0, 1]
    assert [x.row_id for x in rank(pool, "hybrid")] == [1, 0]
    db.close()


async def test_budget_preserves_tool_pairs_and_only_summarizes_on_overflow():
    class Spy:
        calls = 0

        async def ask(self, stage, messages):
            assert stage == "summary"
            from assistant.context import estimate

            assert sum(estimate(m.text) for m in messages) <= 1200
            self.calls += 1
            return AIMessage("只修改下午的日程，不改标题。")

    spy = Spy()
    small = [HumanMessage("hi"), AIMessage("ok"), HumanMessage("Schedule it")]
    small_ctx = await compose(spy, small, [{"id": 1, "value": "09:00"}], "", 0, "", 0, budget=500)
    assert small_ctx.selected == [1] and not small_ctx.summarized
    tool = AIMessage(
        "", tool_calls=[{"name": "calendar_list", "args": {}, "id": "a", "type": "tool_call"}]
    )
    current = [HumanMessage("把它改成90分钟"), tool, ToolMessage("事件编号42", tool_call_id="a")]
    ctx = await compose(spy, current, [], "", 0, "", 0, budget=1200)
    assert not spy.calls and ctx.messages[1:] == current
    history = [HumanMessage("要求不改标题"), AIMessage("资料" * 1500), *current]
    ctx = await compose(spy, history, [], "", 0, "", 0, budget=1200)
    assert ctx.summarized and spy.calls > 1 and ctx.messages[1:] == current
    first_count = spy.calls
    assert "不改标题" in ctx.messages[0].text
    ctx2 = await compose(spy, history, [], "", 0, ctx.summary, ctx.through, budget=1200)
    assert not ctx2.summarized and spy.calls == first_count
    with pytest.raises(ValueError, match="完整历史"):
        await compose(spy, history, [], "", 0, "", 0, budget=1200, full=True, compress=False)


def test_history_drops_indirect_answers_only_until_it_has_been_cleaned():
    before = [HumanMessage("其他项目", id="a"), AIMessage("已完成")]
    later = HumanMessage("再说一遍", id="c")
    history = [*before, HumanMessage("几点", id="b"), AIMessage("九点"), later, AIMessage("九点")]
    clean = valid_history(history, {"b": ["revoked"]}, {"revoked"})
    assert clean == [*before, history[2], later]
    after = clean + [HumanMessage("新的请求", id="d"), AIMessage("已完成")]
    assert valid_history(after, {"b": ["revoked"]}, {"revoked"}) == after
