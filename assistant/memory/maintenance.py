"""Run one authorized pass under the caller's account lock."""

from assistant.memory.backfill import backfill_account
from assistant.memory.forgetting import resume_forget_tasks
from assistant.memory.visibility import pending_forget_count
from assistant.models.chat import Usage, chat_model
from assistant.models.embeddings import embedding_client
from assistant.models.rerank import rerank_client
from assistant.network.outbound import chat_http


async def advance_account(root, saved, load, *, expected_dim=None, can_verify=True):
    """False stops subsequent work under this snapshot, even if some batches succeeded."""
    async with embedding_client(settings=saved) as emb:
        result = await backfill_account(
            root, emb, expected_dim=expected_dim, should_pause=lambda: load() != saved
        )
        if result["paused"] or load() != saved:
            return False
        if pending_forget_count(root) > 0 and saved.get("LLM_API_KEY") and can_verify:
            async with chat_http(saved) as http, rerank_client(settings=saved) as rr:
                usage = Usage(chat_model(settings=saved, http=http))
                await resume_forget_tasks(root, client=emb, usage=usage, reranker=rr)
    return True
