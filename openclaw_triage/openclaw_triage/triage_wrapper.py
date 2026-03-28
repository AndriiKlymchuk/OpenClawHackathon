from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .chroma_store import ChromaStore
from .config import RuntimeConfig
from .database import complete_triage, connect, get_next_pending_issue
from .embeddings import embed_single_text
from .text import build_embedding_text


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _format_neighbors(matches: list[dict[str, Any]], *, max_distance: float, top_k: int) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for match in matches:
        distance = match.get("distance")
        if distance is None or float(distance) > max_distance:
            continue
        metadata = match.get("metadata") or {}
        kept.append(
            {
                "id": match.get("id"),
                "distance": float(distance),
                "type": metadata.get("type"),
                "number": metadata.get("number"),
                "title": metadata.get("title"),
                "html_url": metadata.get("html_url"),
                "state_reason": metadata.get("state_reason"),
                "merged": metadata.get("merged"),
                "document_excerpt": (match.get("document") or "").replace("\n", " ")[:500],
            }
        )
        if len(kept) >= top_k:
            break
    return kept


def fetch_next_issue(config: RuntimeConfig) -> dict[str, Any]:
    with connect(config.sqlite_path) as conn:
        pending = get_next_pending_issue(conn, config.repo_owner, config.repo_name)
    if not pending:
        return {"status": "empty", "repo": config.repo_slug}

    issue = pending["raw_issue"]
    base = {
        "status": "ok",
        "repo": config.repo_slug,
        "issue": issue,
        "queue": {
            "created_at": pending.get("created_at"),
            "updated_at": pending.get("updated_at"),
        },
    }

    if issue.get("state") == "closed":
        base["context_status"] = "issue_already_closed"
        base["neighbors"] = []
        base["suggested_status"] = "skipped_no_context"
        return base

    if not config.openai_api_key:
        raise SystemExit("Wrapper retrieval requires OPENAI_API_KEY or OPENCLAW_TRIAGE_OPENAI_API_KEY")

    embedding_text = build_embedding_text(issue)
    query_embedding = embed_single_text(config.openai_api_key, config.embedding_model, embedding_text)
    chroma = ChromaStore(db_dir=config.chroma_dir, collection_name=config.chroma_collection)
    matches = chroma.query(embedding=query_embedding, n_results=config.retrieval_fetch_k)
    neighbors = _format_neighbors(
        matches,
        max_distance=config.retrieval_max_distance,
        top_k=config.retrieval_top_k,
    )
    base["neighbors"] = neighbors
    base["retrieval"] = {
        "top_k": config.retrieval_top_k,
        "fetch_k": config.retrieval_fetch_k,
        "max_distance": config.retrieval_max_distance,
    }
    if neighbors:
        base["context_status"] = "context_found"
        base["suggested_status"] = "triaged_commented"
    else:
        base["context_status"] = "no_relevant_context"
        base["suggested_status"] = "skipped_no_context"
    return base


def mark_complete(
    config: RuntimeConfig,
    *,
    issue_number: int,
    status: str,
    note: str | None = None,
    comment_url: str | None = None,
) -> dict[str, Any]:
    with connect(config.sqlite_path) as conn:
        updated = complete_triage(
            conn,
            config.repo_owner,
            config.repo_name,
            issue_number,
            status=status,
            triage_note=note,
            triage_comment_url=comment_url,
            triaged_at=utc_now_iso(),
        )
    return {
        "ok": updated,
        "repo": config.repo_slug,
        "issue_number": issue_number,
        "status": status,
        "note": note,
        "comment_url": comment_url,
    }
