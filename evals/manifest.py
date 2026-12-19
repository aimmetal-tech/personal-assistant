"""Record enough provenance to distinguish clean results from development runs."""

import hashlib
import json
import subprocess
from pathlib import Path


def provenance():
    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    return {
        "commit": git("rev-parse", "HEAD"),
        "dirty": bool(
            git("status", "--porcelain", "--", "assistant", "evals", "pyproject.toml", "uv.lock")
        ),
        "lock_sha256": hashlib.sha256(Path("uv.lock").read_bytes()).hexdigest(),
    }


def write_manifest(out: Path, metadata: dict):
    info = {**metadata, **provenance()}
    (out / "manifest.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
