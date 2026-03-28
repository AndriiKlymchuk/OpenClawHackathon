from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

from dotenv import dotenv_values


COLLECTOR_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = COLLECTOR_ROOT.parent

DATA_DIR = COLLECTOR_ROOT / "data"
SCRAPED_DIR = DATA_DIR / "01_scraped"
FILTERED_DIR = DATA_DIR / "02_filtered"
COMPACTED_DIR = DATA_DIR / "03_compacted"
PREPARED_EMBEDDINGS_DIR = DATA_DIR / "03_prepared_embeddings"
EMBEDDED_DIR = DATA_DIR / "04_embedded"
DEFAULT_CHROMA_DIR = EMBEDDED_DIR / "chroma"

STATE_DIR = COLLECTOR_ROOT / "state"
DEFAULT_PIPELINE_STATE_FILE = STATE_DIR / "pipeline_progress.json"
DEFAULT_PIPELINE_LOG_DIR = STATE_DIR / "pipeline_logs"

COLLECTOR_ENV_FILE = COLLECTOR_ROOT / ".env"
REPO_ENV_FILE = REPO_ROOT / ".env"

DEFAULT_REPO = "openclaw/openclaw"
DEFAULT_COLLECTION = "prepared_retrieval_v1"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"


def load_dotenv(*paths: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for path in paths:
        if not path.exists():
            continue
        for key, value in dotenv_values(path).items():
            if not key or value is None or key in values:
                continue
            values[key] = value
    return values


def env_value(
    names: str | Iterable[str],
    env_values: dict[str, str],
    default: str | None = None,
) -> str | None:
    if isinstance(names, str):
        names = [names]
    for name in names:
        direct = os.environ.get(name)
        if direct:
            return direct
        from_file = env_values.get(name)
        if from_file:
            return from_file
    return default


def split_repo_slug(repo_slug: str) -> tuple[str, str]:
    if "/" not in repo_slug:
        raise SystemExit(f"Repository must look like owner/repo, got: {repo_slug!r}")
    owner, repo = repo_slug.split("/", 1)
    owner = owner.strip()
    repo = repo.strip()
    if not owner or not repo:
        raise SystemExit(f"Repository must look like owner/repo, got: {repo_slug!r}")
    return owner, repo


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    tmp.replace(path)
