from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
DEFAULT_SQLITE_PATH = ROOT / "state" / "live_triage.sqlite3"
DEFAULT_CHROMA_DIR = REPO_ROOT / "institutional_data_collector" / "data" / "04_embedded" / "chroma"
DEFAULT_CHROMA_COLLECTION = "prepared_retrieval_v1"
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


def _env(name: str, env_values: dict[str, str], default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    value = env_values.get(name)
    if value:
        return value
    return default


def _split_repo(repo_slug: str) -> tuple[str, str]:
    if "/" not in repo_slug:
        raise SystemExit(f"Repository must look like owner/repo, got: {repo_slug!r}")
    owner, repo = repo_slug.split("/", 1)
    owner = owner.strip()
    repo = repo.strip()
    if not owner or not repo:
        raise SystemExit(f"Repository must look like owner/repo, got: {repo_slug!r}")
    return owner, repo


@dataclass(frozen=True)
class RuntimeConfig:
    repo_owner: str
    repo_name: str
    github_token: str
    sqlite_path: Path
    chroma_dir: Path
    chroma_collection: str
    embedding_model: str
    openai_api_key: str | None
    openclaw_comment_author: str | None
    retrieval_top_k: int
    retrieval_fetch_k: int
    retrieval_max_distance: float
    bootstrap_lookback_hours: int
    overlap_seconds: int
    poll_interval_seconds: int
    http_timeout_seconds: int
    user_agent: str

    @property
    def repo_slug(self) -> str:
        return f"{self.repo_owner}/{self.repo_name}"


def load_runtime_config(
    overrides: dict[str, Any] | None = None,
    *,
    require_openai: bool = False,
) -> RuntimeConfig:
    overrides = overrides or {}
    env_values = load_dotenv(ROOT / ".env", REPO_ROOT / ".env")

    repo_slug = str(
        overrides.get("repo")
        or _env("OPENCLAW_TRIAGE_REPO", env_values)
        or _env("GITHUB_REPOSITORY", env_values)
        or ""
    ).strip()
    if not repo_slug:
        raise SystemExit("Missing repository. Set --repo or OPENCLAW_TRIAGE_REPO=owner/repo")
    repo_owner, repo_name = _split_repo(repo_slug)

    github_token = str(
        overrides.get("github_token")
        or _env("OPENCLAW_TRIAGE_GITHUB_TOKEN", env_values)
        or _env("GITHUB_TOKEN", env_values)
        or ""
    ).strip()
    if not github_token:
        raise SystemExit("Missing GitHub token. Set OPENCLAW_TRIAGE_GITHUB_TOKEN or GITHUB_TOKEN")

    openai_api_key = str(
        overrides.get("openai_api_key")
        or _env("OPENCLAW_TRIAGE_OPENAI_API_KEY", env_values)
        or _env("OPENAI_API_KEY", env_values)
        or ""
    ).strip() or None
    if require_openai and not openai_api_key:
        raise SystemExit("Missing OpenAI API key. Set OPENCLAW_TRIAGE_OPENAI_API_KEY or OPENAI_API_KEY")

    sqlite_path = Path(
        str(overrides.get("sqlite_path") or _env("OPENCLAW_TRIAGE_SQLITE_PATH", env_values) or DEFAULT_SQLITE_PATH)
    ).expanduser()
    chroma_dir = Path(
        str(overrides.get("chroma_dir") or _env("OPENCLAW_TRIAGE_CHROMA_DIR", env_values) or DEFAULT_CHROMA_DIR)
    ).expanduser()
    chroma_collection = str(
        overrides.get("chroma_collection")
        or _env("OPENCLAW_TRIAGE_CHROMA_COLLECTION", env_values)
        or DEFAULT_CHROMA_COLLECTION
    )
    embedding_model = str(
        overrides.get("embedding_model")
        or _env("OPENCLAW_TRIAGE_EMBEDDING_MODEL", env_values)
        or DEFAULT_EMBEDDING_MODEL
    )
    comment_author = (
        str(
            overrides.get("openclaw_comment_author")
            or _env("OPENCLAW_TRIAGE_COMMENT_AUTHOR", env_values)
            or ""
        ).strip()
        or None
    )

    return RuntimeConfig(
        repo_owner=repo_owner,
        repo_name=repo_name,
        github_token=github_token,
        sqlite_path=sqlite_path,
        chroma_dir=chroma_dir,
        chroma_collection=chroma_collection,
        embedding_model=embedding_model,
        openai_api_key=openai_api_key,
        openclaw_comment_author=comment_author,
        retrieval_top_k=int(
            overrides.get("retrieval_top_k")
            or _env("OPENCLAW_TRIAGE_TOP_K", env_values, "5")
            or 5
        ),
        retrieval_fetch_k=int(
            overrides.get("retrieval_fetch_k")
            or _env("OPENCLAW_TRIAGE_FETCH_K", env_values, "8")
            or 8
        ),
        retrieval_max_distance=float(
            overrides.get("retrieval_max_distance")
            or _env("OPENCLAW_TRIAGE_MAX_DISTANCE", env_values, "0.62")
            or 0.62
        ),
        bootstrap_lookback_hours=int(
            overrides.get("bootstrap_lookback_hours")
            or _env("OPENCLAW_TRIAGE_BOOTSTRAP_LOOKBACK_HOURS", env_values, "24")
            or 24
        ),
        overlap_seconds=int(
            overrides.get("overlap_seconds")
            or _env("OPENCLAW_TRIAGE_OVERLAP_SECONDS", env_values, "90")
            or 90
        ),
        poll_interval_seconds=int(
            overrides.get("poll_interval_seconds")
            or _env("OPENCLAW_TRIAGE_POLL_INTERVAL_SECONDS", env_values, "300")
            or 300
        ),
        http_timeout_seconds=int(
            overrides.get("http_timeout_seconds")
            or _env("OPENCLAW_TRIAGE_HTTP_TIMEOUT_SECONDS", env_values, "45")
            or 45
        ),
        user_agent=str(
            overrides.get("user_agent")
            or _env("OPENCLAW_TRIAGE_USER_AGENT", env_values)
            or "openclaw-hackathon-live-triage/1.0"
        ),
    )
