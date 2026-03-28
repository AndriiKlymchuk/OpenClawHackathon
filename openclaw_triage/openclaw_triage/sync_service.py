from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .chroma_store import ChromaStore
from .config import RuntimeConfig
from .database import (
    connect,
    get_checkpoint,
    get_indexed_snapshot,
    has_pending_issue,
    set_checkpoint,
    upsert_indexed_snapshot,
    upsert_triage_issue,
)
from .embeddings import embed_single_text
from .github_client import GitHubClient
from .text import (
    build_embedding_text,
    build_issue_snapshot,
    build_pr_snapshot,
    content_hash,
    has_comment_from_author,
)


SYNC_PROGRESS_LOG_EVERY = 25


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def isoformat_z(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_github_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _log(message: str) -> None:
    print(f"[sync {isoformat_z(utc_now())}] {message}", flush=True)


def _bootstrap_checkpoint(config: RuntimeConfig) -> datetime:
    return utc_now() - timedelta(hours=config.bootstrap_lookback_hours)


def _document_id(config: RuntimeConfig, item_type: str, number: int) -> str:
    return f"{config.repo_slug}:{item_type}:{number}"


def _metadata_for_index(config: RuntimeConfig, item: dict[str, Any], content_digest: str) -> dict[str, Any]:
    return {
        "repo": config.repo_slug,
        "type": item["type"],
        "number": int(item["number"]),
        "title": item.get("title") or "",
        "html_url": item.get("html_url") or "",
        "state_reason": item.get("state_reason") or "",
        "merged": bool(item.get("merged")) if item["type"] == "pr" else False,
        "closed_at": item.get("closed_at") or "",
        "content_hash": content_digest,
        "source": "live_sync_v1",
    }


def _maybe_index_item(
    config: RuntimeConfig,
    *,
    chroma: ChromaStore,
    conn,
    item: dict[str, Any],
    indexed_at: str,
) -> bool:
    digest = content_hash(item)
    existing = get_indexed_snapshot(conn, config.repo_owner, config.repo_name, item["type"], int(item["number"]))
    if existing and existing.get("content_hash") == digest:
        return False

    if not config.openai_api_key:
        raise SystemExit("Indexing requires OPENAI_API_KEY or OPENCLAW_TRIAGE_OPENAI_API_KEY")

    document = build_embedding_text(item)
    embedding = embed_single_text(config.openai_api_key, config.embedding_model, document)
    document_id = _document_id(config, item["type"], int(item["number"]))
    chroma.upsert(
        document_id=document_id,
        document=document,
        metadata=_metadata_for_index(config, item, digest),
        embedding=embedding,
    )
    upsert_indexed_snapshot(
        conn,
        config.repo_owner,
        config.repo_name,
        item["type"],
        int(item["number"]),
        document_id=document_id,
        content_hash=digest,
        html_url=str(item.get("html_url") or ""),
        title=str(item.get("title") or ""),
        state=item.get("state"),
        state_reason=item.get("state_reason"),
        merged=bool(item.get("merged")),
        closed_at=item.get("closed_at"),
        indexed_at=indexed_at,
        raw_item=item,
    )
    return True


def sync_once(config: RuntimeConfig) -> dict[str, Any]:
    gh = GitHubClient(
        owner=config.repo_owner,
        repo=config.repo_name,
        token=config.github_token,
        timeout_seconds=config.http_timeout_seconds,
        user_agent=config.user_agent,
    )
    chroma = ChromaStore(db_dir=config.chroma_dir, collection_name=config.chroma_collection)

    cycle_started_at = utc_now()
    stats: dict[str, Any] = {
        "repo": config.repo_slug,
        "cycle_started_at": isoformat_z(cycle_started_at),
        "listed_items": 0,
        "queued_new_issues": 0,
        "refreshed_pending_issues": 0,
        "indexed_items": 0,
        "skipped_already_indexed": 0,
    }

    with connect(config.sqlite_path) as conn:
        checkpoint_raw = get_checkpoint(conn, config.repo_owner, config.repo_name)
        checkpoint = parse_github_timestamp(checkpoint_raw) if checkpoint_raw else _bootstrap_checkpoint(config)
        overlap_start = checkpoint - timedelta(seconds=config.overlap_seconds)
        stats["checkpoint_before"] = isoformat_z(checkpoint)
        stats["query_since"] = isoformat_z(overlap_start)
        _log(
            f"Starting sync for {config.repo_slug}: checkpoint={stats['checkpoint_before']} "
            f"query_since={stats['query_since']}"
        )

        for summary in gh.list_repo_items_updated_since(isoformat_z(overlap_start)):
            stats["listed_items"] += 1
            if stats["listed_items"] == 1 or stats["listed_items"] % SYNC_PROGRESS_LOG_EVERY == 0:
                _log(f"Fetched {stats['listed_items']} updated repo items so far")
            number = int(summary["number"])
            created_at = parse_github_timestamp(summary.get("created_at"))
            is_new_issue = created_at is not None and created_at > checkpoint and "pull_request" not in summary

            if "pull_request" in summary:
                if summary.get("state") != "closed":
                    continue
                pull = gh.get_pull(number)
                closed_marker = parse_github_timestamp(pull.get("merged_at")) or parse_github_timestamp(pull.get("closed_at"))
                if not closed_marker or closed_marker <= checkpoint:
                    continue
                issue_like = gh.get_issue(number)
                comments = gh.list_issue_comments(number)
                reviews = gh.list_pull_reviews(number)
                item = build_pr_snapshot(issue_like, pull, comments, reviews)
                if _maybe_index_item(config, chroma=chroma, conn=conn, item=item, indexed_at=isoformat_z(cycle_started_at)):
                    stats["indexed_items"] += 1
                    _log(f"Indexed PR #{number}; indexed_total={stats['indexed_items']}")
                else:
                    stats["skipped_already_indexed"] += 1
                continue

            if is_new_issue:
                issue = gh.get_issue(number)
                comments = gh.list_issue_comments(number)
                item = build_issue_snapshot(issue, comments)
                if item.get("state") == "closed":
                    if _maybe_index_item(
                        config,
                        chroma=chroma,
                        conn=conn,
                        item=item,
                        indexed_at=isoformat_z(cycle_started_at),
                    ):
                        stats["indexed_items"] += 1
                        _log(f"Indexed newly-closed issue #{number}; indexed_total={stats['indexed_items']}")
                    else:
                        stats["skipped_already_indexed"] += 1
                else:
                    upsert_triage_issue(
                        conn,
                        config.repo_owner,
                        config.repo_name,
                        item,
                        openclaw_comment_present=has_comment_from_author(item.get("comments") or [], config.openclaw_comment_author),
                        seen_at=isoformat_z(cycle_started_at),
                    )
                    stats["queued_new_issues"] += 1
                    _log(f"Queued new issue #{number}; queued_total={stats['queued_new_issues']}")
                continue

            if summary.get("state") == "closed":
                issue = gh.get_issue(number)
                comments = gh.list_issue_comments(number)
                item = build_issue_snapshot(issue, comments)
                if _maybe_index_item(config, chroma=chroma, conn=conn, item=item, indexed_at=isoformat_z(cycle_started_at)):
                    stats["indexed_items"] += 1
                    _log(f"Indexed closed issue #{number}; indexed_total={stats['indexed_items']}")
                else:
                    stats["skipped_already_indexed"] += 1
                continue

            if has_pending_issue(conn, config.repo_owner, config.repo_name, number):
                issue = gh.get_issue(number)
                comments = gh.list_issue_comments(number)
                item = build_issue_snapshot(issue, comments)
                upsert_triage_issue(
                    conn,
                    config.repo_owner,
                    config.repo_name,
                    item,
                    openclaw_comment_present=has_comment_from_author(item.get("comments") or [], config.openclaw_comment_author),
                    seen_at=isoformat_z(cycle_started_at),
                )
                stats["refreshed_pending_issues"] += 1
                _log(f"Refreshed pending issue #{number}; refreshed_total={stats['refreshed_pending_issues']}")

        checkpoint_after = isoformat_z(cycle_started_at)
        set_checkpoint(
            conn,
            config.repo_owner,
            config.repo_name,
            checkpoint_after,
            updated_at_utc=checkpoint_after,
        )
        stats["checkpoint_after"] = checkpoint_after
    _log(
        "Sync complete: "
        f"listed={stats['listed_items']} queued={stats['queued_new_issues']} "
        f"refreshed={stats['refreshed_pending_issues']} indexed={stats['indexed_items']} "
        f"skipped_indexed={stats['skipped_already_indexed']}"
    )
    return stats


def sync_forever(config: RuntimeConfig) -> None:
    while True:
        result = sync_once(config)
        print(json.dumps(result, indent=2, ensure_ascii=True))
        time.sleep(config.poll_interval_seconds)
