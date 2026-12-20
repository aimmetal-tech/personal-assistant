from contextlib import closing
from datetime import datetime

from langchain_core.messages import AIMessage

from assistant.evidence import BEIJING, connected, snapshot
from assistant.mcp_server import connect
from assistant.memory import Fact, Memory
from assistant.timeline import Timeline

DAY = "2026-12-20"
NOW = datetime(2026, 12, 20, 9, tzinfo=BEIJING).timestamp()


def message(tl, source, text):
    state = tl.begin(source, text, DAY)
    tl.finish(
        {**state, "source": source, "messages": [AIMessage("不作为证据")], "dependencies": {}}
    )


def populate(root):
    with closing(Timeline(root)) as tl:
        message(tl, "web:1", "我近期在准备动态规划面试")
        with tl.db:
            tl.db.execute("CREATE TABLE IF NOT EXISTS checkpoints(thread_id TEXT,secret TEXT)")
            tl.db.execute("INSERT INTO checkpoints VALUES('main','终端私密输入')")
    with closing(connect(root / "tools.sqlite")) as db, db:
        db.execute(
            "insert into events(title,day,start,minutes) values('算法复习',?,'10:00',60)", (DAY,)
        )
        db.execute("insert into todos(title,event_id) values('动态规划复盘',1)")
        db.execute("insert into notes(title,body) values('动态规划错题','背包的状态转移')")


def test_sources_and_expiration(tmp_path):
    populate(tmp_path)
    with closing(Timeline(tmp_path)) as tl:
        message(tl, "web:2", "明天我要做课程设计")
    src = snapshot(tmp_path, NOW)
    assert set(src) == {"web:1", "web:2", "events:1", "todos:1", "notes:1:0"}
    assert "终端私密" not in str(src) and "不作为证据" not in str(src)
    assert connected(src["events:1"], src["todos:1"])
    assert connected(src["notes:1:0"], src["todos:1"])
    assert not connected(src["notes:1:0"], src["events:1"])
    assert "events:1" not in snapshot(tmp_path, NOW + 7200)
    assert "web:2" in snapshot(tmp_path, NOW + 86400)
    assert "web:2" not in snapshot(tmp_path, NOW + 2 * 86400)
    with closing(connect(tmp_path / "tools.sqlite")) as db, db:
        db.execute("update events set minutes=90")
        db.execute("update todos set done=1")
        db.execute("insert into notes(title,body) values('安排','明天去学校')")
    changed = snapshot(tmp_path, NOW)
    assert "todos:1" not in changed
    assert "notes:2:0" not in changed
    assert changed["events:1"].revision != src["events:1"].revision


async def test_forget_boundary_survives_rebuild(tmp_path, embeddings):
    pref = Fact(
        action="add",
        key="练琴时间",
        scope="通用",
        value="七点练琴",
        evidence="七点练琴",
        labels=["练琴"],
    )
    with closing(connect(tmp_path / "tools.sqlite")) as db, db:
        db.execute("insert into notes(title,body) values('我的安排','七点练琴')")
    with closing(Timeline(tmp_path)) as tl:
        message(tl, "web:1", "七点练琴")
        message(tl, "web:2", "练琴备忘")
    with closing(Memory(tmp_path / "memory.sqlite", embeddings)) as mem:
        await mem.apply("web:1", "七点练琴", [pref])
        await mem.apply("echo", "七点练琴", [pref])
        assert set(snapshot(tmp_path, NOW)) == {"fact:1", "web:2", "notes:1:0"}
        change = pref.model_copy(update={"value": "八点练琴", "evidence": "八点"})
        await mem.apply("terminal", "八点", [change])
        assert "fact:1" not in snapshot(tmp_path, NOW)
        await mem.apply(
            "remove",
            "忘掉",
            [pref.model_copy(update={"action": "forget", "value": "", "evidence": "忘掉"})],
        )
        assert snapshot(tmp_path, NOW) == {}
        await mem.apply("again", "八点", [change])
        assert set(snapshot(tmp_path, NOW)) == {"fact:3"}
    with closing(connect(tmp_path / "tools.sqlite")) as db:
        assert db.execute("select body from notes").fetchone()[0] == "七点练琴"


async def test_unlabelled_forget_and_independent_topics(tmp_path, embeddings):
    with closing(connect(tmp_path / "tools.sqlite")) as db, db:
        db.execute("insert into notes(title,body) values('饮料','每次早餐都喝咖啡')")
        db.execute("insert into todos(title) values('英语课'),('数学课')")
    with closing(Timeline(tmp_path)) as tl:
        message(tl, "web:1", "下周一面试")
    with closing(Memory(tmp_path / "memory.sqlite", embeddings)) as mem:
        pref = Fact(
            action="add", key="饮品", scope="通用", value="咖啡", evidence="咖啡", labels=[]
        )
        await mem.apply("original", "咖啡", [pref])
        await mem.apply(
            "forget",
            "忘掉",
            [pref.model_copy(update={"action": "forget", "evidence": "忘掉", "value": ""})],
        )
    src = snapshot(tmp_path, NOW)
    assert "notes:1:0" not in src
    assert not connected(src["todos:1"], src["todos:2"])
    assert "web:1" in src and "web:1" not in snapshot(tmp_path, NOW + 2 * 86400)
