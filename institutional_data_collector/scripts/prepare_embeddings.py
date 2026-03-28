#!/usr/bin/env python3
"""
prepare_embeddings.py

Deterministic embedding-prep pipeline for closed GitHub issues and pull requests.

Design:
- no LLM/API usage
- preserves GitHub URL so downstream agents can inspect the full thread
- builds retrieval-friendly embedding text from title, body, metadata,
  and a small set of high-signal discussion excerpts
- can include both with-discussion and no-discussion filtered records

Examples:
    python institutional_data_collector/scripts/prepare_embeddings.py --sample 10 --dry-run
    python institutional_data_collector/scripts/prepare_embeddings.py --issue-numbers 3201,7649 --pr-numbers 7480,9344
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collector_common import FILTERED_DIR, PREPARED_EMBEDDINGS_DIR

DEFAULT_INPUT_DIR = FILTERED_DIR
DEFAULT_OUTPUT_DIR = PREPARED_EMBEDDINGS_DIR
MAINTAINER_ASSOCS = {"MEMBER", "OWNER"}
WHITESPACE_RE = re.compile(r"\s+")
ISSUE_REF_RE = re.compile(r"(?<![A-Za-z0-9_])#(\d+)\b")
AUTOMATION_MARKERS = (
    "<!-- greptile_comment -->",
    "<h2>Greptile Overview</h2>",
    "<h3>Greptile Summary</h3>",
    "Copilot reviewed",
    "**[swarm-",
    "*Automated fix by",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", default=str(DEFAULT_INPUT_DIR))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--issues-only", action="store_true")
    parser.add_argument("--prs-only", action="store_true")
    parser.add_argument("--sample", type=int)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--issue-numbers")
    parser.add_argument("--pr-numbers")
    parser.add_argument("--numbers")
    parser.add_argument("--label", action="append", default=[])
    parser.add_argument("--state-reason")
    parser.add_argument("--min-comments", type=int)
    parser.add_argument("--max-comments", type=int)
    parser.add_argument("--maintainer-comment", choices=["yes", "no"])
    parser.add_argument("--merged", choices=["yes", "no"])
    parser.add_argument("--max-items", type=int)
    parser.add_argument("--max-body-chars", type=int, default=4000)
    parser.add_argument("--max-comment-chars", type=int, default=1200)
    parser.add_argument("--max-review-chars", type=int, default=1000)
    parser.add_argument("--include-no-discussion", choices=["yes", "no"], default="yes")
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--progress-every", type=int, default=500)
    return parser.parse_args()


def parse_number_csv(text: str | None) -> set[int]:
    if not text:
        return set()
    return {int(part.strip()) for part in text.split(",") if part.strip()}


def normalize_text(text: str | None) -> str:
    if not text:
        return ""
    return WHITESPACE_RE.sub(" ", text).strip()


def strip_automation_noise(text: str | None) -> str:
    text = text or ""
    for marker in AUTOMATION_MARKERS:
        idx = text.find(marker)
        if idx != -1:
            text = text[:idx]
    return text


def truncate_text(text: str, max_chars: int) -> str:
    text = normalize_text(strip_automation_noise(text))
    if len(text) <= max_chars:
        return text
    cutoff = max(0, max_chars - 3)
    return text[:cutoff].rstrip() + "..."


def has_maintainer_comment(item: dict[str, Any]) -> bool:
    return any((c.get("author_association") in MAINTAINER_ASSOCS) for c in (item.get("comments") or []))


def load_items(path: Path, item_type: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            obj = json.loads(line)
            obj["type"] = item_type
            items.append(obj)
    return items


def load_items_if_exists(path: Path, item_type: str, source_bucket: str) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    items = load_items(path, item_type)
    for obj in items:
        obj["source_bucket"] = source_bucket
    return items


def item_matches(
    item: dict[str, Any],
    args: argparse.Namespace,
    explicit_numbers: set[int],
    numbers_filter_active: bool,
) -> bool:
    if args.state_reason is not None and item.get("state_reason") != args.state_reason:
        return False
    if args.label:
        labels = set(item.get("labels") or [])
        if not all(label in labels for label in args.label):
            return False
    comments = item.get("comments") or []
    if args.min_comments is not None and len(comments) < args.min_comments:
        return False
    if args.max_comments is not None and len(comments) > args.max_comments:
        return False
    if args.maintainer_comment == "yes" and not has_maintainer_comment(item):
        return False
    if args.maintainer_comment == "no" and has_maintainer_comment(item):
        return False
    if item["type"] == "pr" and args.merged is not None:
        if bool(item.get("merged")) != (args.merged == "yes"):
            return False
    if numbers_filter_active and item["number"] not in explicit_numbers:
        return False
    return True


def select_items(args: argparse.Namespace) -> list[dict[str, Any]]:
    input_dir = Path(args.input_dir)
    include_no_discussion = args.include_no_discussion == "yes"
    issues: list[dict[str, Any]] = []
    prs: list[dict[str, Any]] = []
    if not args.prs_only:
        issues.extend(load_items_if_exists(input_dir / "issues.jsonl", "issue", "with_discussion"))
        if include_no_discussion:
            issues.extend(load_items_if_exists(input_dir / "issues_no_discussion.jsonl", "issue", "no_discussion"))
    if not args.issues_only:
        prs.extend(load_items_if_exists(input_dir / "prs.jsonl", "pr", "with_discussion"))
        if include_no_discussion:
            prs.extend(load_items_if_exists(input_dir / "prs_no_discussion.jsonl", "pr", "no_discussion"))
    both_numbers = parse_number_csv(args.numbers)
    issue_numbers = both_numbers | parse_number_csv(args.issue_numbers)
    pr_numbers = both_numbers | parse_number_csv(args.pr_numbers)
    issue_numbers_active = bool(both_numbers or args.issue_numbers)
    pr_numbers_active = bool(both_numbers or args.pr_numbers)

    out: list[dict[str, Any]] = []
    for item in issues:
        if pr_numbers_active and not issue_numbers_active:
            continue
        if item_matches(item, args, issue_numbers, issue_numbers_active):
            out.append(item)
    for item in prs:
        if issue_numbers_active and not pr_numbers_active:
            continue
        if item_matches(item, args, pr_numbers, pr_numbers_active):
            out.append(item)
    out.sort(key=lambda x: (x["type"], x["number"]))
    if args.sample is not None and len(out) > args.sample:
        rng = random.Random(args.seed)
        out = rng.sample(out, args.sample)
        out.sort(key=lambda x: (x["type"], x["number"]))
    if args.max_items is not None:
        out = out[: args.max_items]
    return out


def ensure_output_dir(output_dir: Path, reset: bool) -> tuple[Path, Path]:
    if reset and output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    issues_out = output_dir / "issues.jsonl"
    prs_out = output_dir / "prs.jsonl"
    for path in (issues_out, prs_out):
        if path.exists():
            path.unlink()
    return issues_out, prs_out


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=True) + "\n")


def print_selection(items: list[dict[str, Any]]) -> None:
    print(f"Selected {len(items)} items")
    for item in items[:50]:
        print(
            f"{item['type']:>5} #{item['number']:<6} comments={len(item.get('comments') or []):<3} "
            f"reviews={len(item.get('reviews') or []):<3} state_reason={item.get('state_reason')!s:<12} "
            f"merged={item.get('merged')!s:<5} {(item.get('title') or '')[:100]}"
        )


def pick_maintainer_comments(item: dict[str, Any]) -> list[dict[str, Any]]:
    comments = item.get("comments") or []
    maintainer_comments = [c for c in comments if c.get("author_association") in MAINTAINER_ASSOCS]
    picked: list[dict[str, Any]] = []
    if maintainer_comments:
        picked.append(maintainer_comments[0])
        if len(maintainer_comments) > 1 and maintainer_comments[-1] is not maintainer_comments[0]:
            picked.append(maintainer_comments[-1])
    return picked


def pick_reviews(item: dict[str, Any]) -> list[dict[str, Any]]:
    reviews = [r for r in (item.get("reviews") or []) if normalize_text(strip_automation_noise(r.get("body")))]
    if not reviews:
        return []
    picked = [reviews[0]]
    if len(reviews) > 1 and reviews[-1] is not reviews[0]:
        picked.append(reviews[-1])
    return picked


def pick_non_maintainer_comments(item: dict[str, Any]) -> list[dict[str, Any]]:
    comments = [
        c
        for c in (item.get("comments") or [])
        if c.get("author_association") not in MAINTAINER_ASSOCS
        and normalize_text(strip_automation_noise(c.get("body")))
    ]
    if not comments:
        return []
    picked = [comments[0]]
    if len(comments) > 1 and comments[-1] is not comments[0]:
        picked.append(comments[-1])
    return picked


def extract_issue_refs(item: dict[str, Any]) -> list[int]:
    seen: set[int] = set()
    refs: list[int] = []
    texts = [item.get("title"), item.get("body")]
    for comment in item.get("comments") or []:
        if comment.get("author_association") in MAINTAINER_ASSOCS:
            texts.append(comment.get("body"))
    for text in texts:
        for match in ISSUE_REF_RE.finditer(text or ""):
            ref = int(match.group(1))
            if ref != item["number"] and ref not in seen:
                seen.add(ref)
                refs.append(ref)
            if len(refs) >= 5:
                return refs
    return refs


def build_embedding_text(item: dict[str, Any], args: argparse.Namespace) -> str:
    lines: list[str] = []
    title = normalize_text(item.get("title"))
    body = truncate_text(item.get("body") or "", args.max_body_chars)
    labels = ", ".join(item.get("labels") or [])
    state = item.get("state")
    state_reason = item.get("state_reason")
    merged = item.get("merged")

    lines.append(f"{item['type'].capitalize()} title: {title}")
    if body:
        lines.append(f"Description: {body}")
    meta_bits = [f"State: {state}"]
    if state_reason:
        meta_bits.append(f"state_reason={state_reason}")
    if item["type"] == "pr":
        meta_bits.append(f"merged={bool(merged)}")
    if labels:
        meta_bits.append(f"labels={labels}")
    lines.append("Metadata: " + "; ".join(meta_bits))

    refs = extract_issue_refs(item)
    if refs:
        lines.append("Referenced issues/PRs: " + ", ".join(f"#{ref}" for ref in refs))

    maintainer_comments = pick_maintainer_comments(item)
    for idx, comment in enumerate(maintainer_comments, start=1):
        body_text = truncate_text(comment.get("body") or "", args.max_comment_chars)
        if body_text:
            created_at = comment.get("created_at") or "unknown-date"
            lines.append(f"Maintainer comment {idx} ({created_at}): {body_text}")

    non_maintainer_comments = []
    if not maintainer_comments:
        non_maintainer_comments = pick_non_maintainer_comments(item)
        for idx, comment in enumerate(non_maintainer_comments, start=1):
            body_text = truncate_text(comment.get("body") or "", args.max_comment_chars)
            if body_text:
                created_at = comment.get("created_at") or "unknown-date"
                lines.append(f"Discussion comment {idx} ({created_at}): {body_text}")

    picked_reviews = pick_reviews(item)
    for idx, review in enumerate(picked_reviews, start=1):
        body_text = truncate_text(review.get("body") or "", args.max_review_chars)
        if body_text:
            state_text = review.get("state") or "COMMENTED"
            submitted_at = review.get("submitted_at") or "unknown-date"
            lines.append(f"Review {idx} ({state_text}, {submitted_at}): {body_text}")

    if not maintainer_comments and not non_maintainer_comments and not picked_reviews:
        comment_count = len(item.get("comments") or [])
        review_count = len(item.get("reviews") or [])
        if comment_count or review_count:
            lines.append(
                f"Discussion summary: {comment_count} surviving comments and {review_count} surviving reviews are present in the source thread."
            )

    return "\n".join(lines)


def build_record(item: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    maintainer_comments = pick_maintainer_comments(item)
    review_count = len(item.get("reviews") or [])
    return {
        "number": item["number"],
        "type": item["type"],
        "html_url": item.get("html_url"),
        "title": item.get("title"),
        "labels": item.get("labels") or [],
        "state_reason": item.get("state_reason"),
        "merged": item.get("merged"),
        "source_bucket": item.get("source_bucket", "with_discussion"),
        "comment_count": len(item.get("comments") or []),
        "review_count": review_count,
        "has_maintainer_comment": bool(maintainer_comments),
        "referenced_numbers": extract_issue_refs(item),
        "embedding_text": build_embedding_text(item, args),
        "prepared_at": datetime.now(timezone.utc).isoformat(),
        "preparation_version": "deterministic_v1",
    }


def main() -> int:
    args = parse_args()
    if args.issues_only and args.prs_only:
        raise SystemExit("Cannot use --issues-only and --prs-only together")

    items = select_items(args)
    if not items:
        print("No matching items selected.")
        return 0
    print_selection(items)
    if args.dry_run:
        return 0

    issues_out, prs_out = ensure_output_dir(Path(args.output_dir), args.reset)
    issue_count = 0
    pr_count = 0
    for index, item in enumerate(items, start=1):
        record = build_record(item, args)
        if item["type"] == "issue":
            append_jsonl(issues_out, record)
            issue_count += 1
        else:
            append_jsonl(prs_out, record)
            pr_count += 1
        if args.progress_every > 0 and (index % args.progress_every == 0 or index == len(items)):
            print(f"Prepared {index}/{len(items)} items")

    print(f"Wrote {issue_count} issues to {issues_out}")
    print(f"Wrote {pr_count} PRs to {prs_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
