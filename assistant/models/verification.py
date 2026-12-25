import hashlib
import json

from assistant.models.settings import is_qianwen_embedding_config, service


def signature(saved):
    return hashlib.sha256(
        b"vision-v1:" + json.dumps(service("LLM", saved=saved), sort_keys=True).encode()
    ).hexdigest()


def embedding_signature(saved):
    cfg = service("EMBEDDING", saved=saved)
    canonical = {
        "url": cfg.get("EMBEDDING_BASE_URL", "").strip().rstrip("/"),
        "key": cfg.get("EMBEDDING_API_KEY", "").strip(),
        "model": cfg.get("EMBEDDING_MODEL", "").strip(),
    }
    return hashlib.sha256(b"embed-v1:" + json.dumps(canonical, sort_keys=True).encode()).hexdigest()


def embedding_ready(saved):
    state = saved.get("WEB_PROFILE", {})
    return (
        is_qianwen_embedding_config(saved)
        and bool(state.get("embedding_confirmed"))
        and state.get("embedding_tested") == embedding_signature(saved)
    )


def vision_ready(saved):
    return saved.get("WEB_PROFILE", {}).get("tested") == signature(saved)
