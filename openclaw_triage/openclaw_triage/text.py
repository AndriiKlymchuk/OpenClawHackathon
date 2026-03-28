from __future__ import annotations

import hashlib
import json
import re
from typing import Any


MAINTAINER_ASSOCIATIONS = {"MEMBER", "OWNER", "COLLABORATOR"}
WHITESPACE_RE = re.compile(r"\s+")


def normalize_text(text: str | None) -> str:
    if not text:
        return ""
    return WHITESPACE_RE.sub(" ", text).strip()


def truncate_text(text: str | None, *, max_chars: int) -> str:
    normalized = normalize_text(text)
    if len(normalized) <= max_chars:
        return normalized
    return normalized[: max(0, max_chars - 3)].rstrip() + "..."


def _login(user: dict[str, Any] | None) -> str | None:
    if not user:
        return None
    login = user.get("login")
    return str(login) if login else None


def strip_issue_comment(comment: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": comment.get("id"),
        "author": _login(comment.get("user")),
        "author_association": comment.get("author_association"),
        "created_at": comment.get("created_at"),
        "body": normalize_text(comment.get("body")),
    }


def strip_pull_review(review: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": review.get("id"),
        "author": _login(review.get("user")),
        "state": review.get("state"),
        "submitted_at": review.get("submitted_at"),
        "body": normalize_text(review.get("body")),
    }


def _label_names(item: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for label in item.get("labels") or []:
        name = label.get("name") if isinstance(label, dict) else str(label)
        if name:
            labels.append(str(name))
    return labels


def build_issue_snapshot(issue: dict[str, Any], comments: list[dict[str, Any]]) -> dict[str, Any]:
    stripped_comments = [strip_issue_comment(comment) for comment in comments]
    return {
        "number": issue["number"],
        "type": "issue",
        "title": normalize_text(issue.get("title")),
        "body": normalize_text(issue.get("body")),
        "state": issue.get("state"),
        "state_reason": issue.get("state_reason"),
        "author": _login(issue.get("user")),
        "author_association": issue.get("author_association"),
        "closed_by": _login(issue.get("closed_by")),
        "labels": _label_names(issue),
        "created_at": issue.get("created_at"),
        "updated_at": issue.get("updated_at"),
        "closed_at": issue.get("closed_at"),
        "comment_count": int(issue.get("comments") or 0),
        "html_url": issue.get("html_url"),
        "comments": stripped_comments,
    }


def build_pr_snapshot(
    issue_like: dict[str, Any],
    pull: dict[str, Any],
    comments: list[dict[str, Any]],
    reviews: list[dict[str, Any]],
) -> dict[str, Any]:
    stripped_comments = [strip_issue_comment(comment) for comment in comments]
    stripped_reviews = [
        strip_pull_review(review)
        for review in reviews
        if normalize_text(review.get("body")) or review.get("state") in {"CHANGES_REQUESTED", "DISMISSED"}
    ]
    merged = bool(pull.get("merged_at"))
    return {
        "number": pull["number"],
        "type": "pr",
        "title": normalize_text(pull.get("title") or issue_like.get("title")),
        "body": normalize_text(pull.get("body") or issue_like.get("body")),
        "state": "closed" if pull.get("state") == "closed" or merged else pull.get("state"),
        "state_reason": issue_like.get("state_reason"),
        "merged": merged,
        "author": _login(pull.get("user")) or _login(issue_like.get("user")),
        "author_association": issue_like.get("author_association"),
        "closed_by": _login(pull.get("merged_by")),
        "labels": _label_names(issue_like),
        "created_at": pull.get("created_at") or issue_like.get("created_at"),
        "updated_at": pull.get("updated_at") or issue_like.get("updated_at"),
        "closed_at": pull.get("closed_at"),
        "merged_at": pull.get("merged_at"),
        "html_url": pull.get("html_url") or issue_like.get("html_url"),
        "comment_count": int(issue_like.get("comments") or 0),
        "comments": stripped_comments,
        "reviews": stripped_reviews,
    }


def has_comment_from_author(comments: list[dict[str, Any]], author_login: str | None) -> bool:
    if not author_login:
        return False
    wanted = author_login.casefold()
    for comment in comments:
        author = str(comment.get("author") or "").casefold()
        if author == wanted:
            return True
    return False


def _pick_maintainer_comments(item: dict[str, Any]) -> list[dict[str, Any]]:
    comments = [comment for comment in (item.get("comments") or []) if comment.get("author_association") in MAINTAINER_ASSOCIATIONS]
    if not comments:
        return []
    picked = [comments[0]]
    if len(comments) > 1 and comments[-1] is not comments[0]:
        picked.append(comments[-1])
    return picked


def _pick_non_maintainer_comments(item: dict[str, Any]) -> list[dict[str, Any]]:
    comments = [
        comment
        for comment in (item.get("comments") or [])
        if comment.get("author_association") not in MAINTAINER_ASSOCIATIONS and normalize_text(comment.get("body"))
    ]
    if not comments:
        return []
    picked = [comments[0]]
    if len(comments) > 1 and comments[-1] is not comments[0]:
        picked.append(comments[-1])
    return picked


def _pick_reviews(item: dict[str, Any]) -> list[dict[str, Any]]:
    reviews = [review for review in (item.get("reviews") or []) if normalize_text(review.get("body"))]
    if not reviews:
        return []
    picked = [reviews[0]]
    if len(reviews) > 1 and reviews[-1] is not reviews[0]:
        picked.append(reviews[-1])
    return picked


def build_embedding_text(item: dict[str, Any]) -> str:
    lines: list[str] = []
    item_type = str(item["type"]).capitalize()
    title = normalize_text(item.get("title"))
    body = truncate_text(item.get("body"), max_chars=4000)
    labels = ", ".join(item.get("labels") or [])

    lines.append(f"{item_type} title: {title}")
    if body:
        lines.append(f"Description: {body}")

    meta = [f"State: {item.get('state') or 'unknown'}"]
    if item.get("state_reason"):
        meta.append(f"state_reason={item['state_reason']}")
    if item.get("type") == "pr":
        meta.append(f"merged={bool(item.get('merged'))}")
    if labels:
        meta.append(f"labels={labels}")
    lines.append("Metadata: " + "; ".join(meta))

    maintainer_comments = _pick_maintainer_comments(item)
    for index, comment in enumerate(maintainer_comments, start=1):
        body_text = truncate_text(comment.get("body"), max_chars=1200)
        if body_text:
            lines.append(f"Maintainer comment {index} ({comment.get('created_at') or 'unknown-date'}): {body_text}")

    if not maintainer_comments:
        for index, comment in enumerate(_pick_non_maintainer_comments(item), start=1):
            body_text = truncate_text(comment.get("body"), max_chars=900)
            if body_text:
                lines.append(f"Discussion comment {index} ({comment.get('created_at') or 'unknown-date'}): {body_text}")

    for index, review in enumerate(_pick_reviews(item), start=1):
        body_text = truncate_text(review.get("body"), max_chars=1000)
        if body_text:
            lines.append(f"Review {index} ({review.get('state') or 'COMMENTED'}, {review.get('submitted_at') or 'unknown-date'}): {body_text}")

    if len(lines) == 3:
        lines.append(
            f"Discussion summary: {len(item.get('comments') or [])} comments and {len(item.get('reviews') or [])} reviews are present in the source thread."
        )
    return "\n".join(lines)


def content_hash(item: dict[str, Any]) -> str:
    payload = json.dumps(item, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

