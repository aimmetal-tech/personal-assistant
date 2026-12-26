"""CLI checkpoint persistence and task replay across transactions."""

from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.serde.types import ERROR

from assistant.checkpoints.saver import CheckpointSaver


async def test_cli_checkpoint_history_and_pending_write_order(tmp_path):
    saver = CheckpointSaver(tmp_path)
    config = {"configurable": {"thread_id": "main", "checkpoint_ns": ""}}
    first = await saver.aput(config, empty_checkpoint(), {"stage": "first"}, {})
    second = await saver.aput(first, empty_checkpoint(), {"stage": "second"}, {})
    await saver.aput_writes(second, [("answer", "ok")], "b", "2")
    await saver.aput_writes(second, [("answer", "duplicate")], "b", "2")
    await saver.aput_writes(second, [(ERROR, "old")], "a", "1")
    await saver.aput_writes(second, [(ERROR, "replaced")], "a", "1")
    fresh = CheckpointSaver(tmp_path)
    entry = await fresh.aget_tuple(config)
    assert entry.config == second
    assert entry.parent_config == first
    assert entry.pending_writes == [("a", ERROR, "replaced"), ("b", "answer", "ok")]
    assert [e.config async for e in fresh.alist(config, before=second)] == [first]
    assert [e.config async for e in fresh.alist(config, filter={"stage": "first"}, limit=1)] == [
        first
    ]
    assert await CheckpointSaver(tmp_path / "other").aget_tuple(config) is None
    nested = await fresh.aput(
        {"configurable": {"thread_id": "main", "checkpoint_ns": "sub"}}, empty_checkpoint(), {}, {}
    )
    assert (await fresh.aget_tuple(nested)).config == nested
    assert (await fresh.aget_tuple(config)).config == second
    thread = {"configurable": {"thread_id": "main"}}
    assert (await fresh.aget_tuple(thread)).config == second
    assert [e.config async for e in fresh.alist(thread)] == [nested, second, first]
    await fresh.adelete_thread("main")
    assert await fresh.aget_tuple(config) is None
    assert await fresh.aget_tuple(nested) is None
